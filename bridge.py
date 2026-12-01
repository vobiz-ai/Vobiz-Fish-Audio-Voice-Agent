"""One phone call: Vobiz media stream -> a pipeline that hears and writes -> Fish Audio (speaks).

    caller --PSTN-- Vobiz --mu-law--> Call --PCM 16k--> pipeline (PIPELINE=fish: Fish Audio STT +
                                                         a Gemini text model; gemini-live: Gemini Live)
                          <--playAudio-- Call <--mu-law-- Fish Audio TTS <--reply text--

Turn model
  * The pipeline detects the end of the caller's turn and streams the reply text. Each word goes
    to Fish Audio as it arrives, on a TTS socket that was opened before the turn began. The Fish
    Audio request is closed on `generation_complete`, not `turn_complete` (Gemini Live holds
    `turn_complete` until its own discarded audio would have finished playing).
  * Barge-in is decided here, from the caller's audio: ~300 ms of speech above the line's noise
    floor while the agent is playing. Gemini's `interrupted` flag is not used to stop playback:
    on real calls it fired on line noise, and at a low sensitivity it never fired at all.
    On barge-in the bridge drops the reply (and any text Gemini is still writing for it), sends
    `clearAudio`, and holds the next reply until `clearedAudio` arrives.
  * A reply Gemini starts while the agent is still playing and the caller has not really spoken
    (noise transcribed as "a") is dropped.
  * Per turn the log shows latency, how the reply text arrived, and any playback gap.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time
from contextlib import suppress

from fastapi import WebSocket, WebSocketDisconnect

from audio import Reslicer, SpeechDetector, Upsampler, loudness
from config import Config, sorry_text
from gemini_live import LiveSession
from fish_tts import TTSStream, WarmTTS
from pipeline import FishPipeline

log = logging.getLogger("call")


def word_count(chunks: list[str]) -> int:
    return len("".join(chunks).split())


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def post_outcome(cfg: Config, payload: dict) -> None:
    """Deliver the post-call outcome. Signed with HMAC-SHA256 in `X-Signature` when a secret is set."""
    import requests

    body = json.dumps(payload, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json"}
    if cfg.outcome_webhook_secret:
        headers["X-Signature"] = sign(cfg.outcome_webhook_secret, body)
    try:
        r = requests.post(cfg.outcome_webhook_url, data=body, headers=headers, timeout=10)
        log.info("[%s] outcome webhook: HTTP %s", payload.get("call_id"), r.status_code)
    except Exception as e:
        log.warning("[%s] outcome webhook failed: %s", payload.get("call_id"), e)


def transfer_xml(cfg: Config) -> str:
    """Answer XML for the transferred caller: dial the human, showing a number the account owns."""
    from html import escape
    caller = f' callerId="{escape(cfg.from_number)}"' if cfg.from_number else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
            f"  <Dial{caller}><Number>{escape(cfg.transfer_number)}</Number></Dial>\n</Response>\n")


def request_transfer(cfg: Config, call_id: str, secret_path: str) -> tuple[bool, str]:
    """Ask Vobiz to move the caller's leg to /transfer, which returns the <Dial> XML.
    POST /Account/{auth_id}/Call/{call_uuid}/ with aleg_url (Vobiz docs: transfer a call)."""
    import requests

    url = f"https://api.vobiz.ai/api/v1/Account/{cfg.vobiz_auth_id}/Call/{call_id}/"
    try:
        r = requests.post(url, timeout=15, headers={
            "X-Auth-ID": cfg.vobiz_auth_id, "X-Auth-Token": cfg.vobiz_auth_token,
            "Content-Type": "application/json"},
            json={"legs": "aleg", "aleg_url": f"https://{cfg.public_hostname}/transfer/{secret_path}",
                  "aleg_method": "POST"})
    except Exception as e:
        return False, str(e)
    return r.ok, f"HTTP {r.status_code} {r.text[:200]}"


def make_session(cfg: Config):
    """The object that hears the caller and writes replies, chosen by PIPELINE."""
    return FishPipeline(cfg) if cfg.pipeline == "fish" else LiveSession(cfg)


class Call:
    def __init__(self, ws: WebSocket, cfg: Config, tts: WarmTTS, live=None):
        self.ws, self.cfg, self.tts = ws, cfg, tts
        self.live = live or make_session(cfg)
        self.told_speaking = False  # what the pipeline was last told about the agent talking
        self.stream_id: str | None = None
        self.call_id: str | None = None
        self.up = Upsampler()
        self.vad = SpeechDetector(needed=max(1, cfg.barge_in_ms // 20))
        self.live_ready = False
        self.closed = False
        self.tasks: set[asyncio.Task] = set()
        self._send_lock = asyncio.Lock()
        # playback state
        self.reply: TTSStream | None = None  # the TTS request still receiving text
        self.pumps: set[asyncio.Task] = set()  # TTS requests still producing audio
        self.speaking = False  # audio sent to Vobiz and not yet played or cleared
        self.gemini_idle = True  # Gemini finished its last turn
        self.dropping = False  # ignore Gemini text until its current turn ends
        self.gate = asyncio.Event()  # cleared while a clearAudio is outstanding
        self.gate.set()
        # bookkeeping for the log
        self.turn = 0
        self.last_voice = 0.0
        self.t_text = 0.0
        self.caller_words: list[str] = []
        self.reply_words: list[str] = []
        self.text_times: list[float] = []
        self.barge_ins = 0
        self.take_ms = 0.0
        self.t_played = time.monotonic()  # when the agent last finished speaking
        self.silence_step = 0  # 0 none, 1 asked 'are you there?', 2 said goodbye
        self.transcript: list[dict] = []
        self.t_start = time.monotonic()
        self.ended_by = "caller"
        self.transferring = False  # the agent is handing the caller to a human once its words played
        self.ending = False  # the agent said goodbye and called end_call: hang up once it is played

    def outcome(self) -> dict:
        return {"call_id": self.call_id, "duration_s": round(time.monotonic() - self.t_start),
                "turns": len(self.transcript), "barge_ins": self.barge_ins,
                "ended_by": self.ended_by, "transcript": self.transcript}

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    def _playing(self) -> bool:
        return self.speaking or bool(self.pumps)

    # ---- Vobiz side ----------------------------------------------------------------------

    async def run(self) -> None:
        try:
            while True:
                data = json.loads(await self.ws.receive_text())
                event = data.get("event")
                if event == "start":
                    self._on_start(data["start"])  # IDs are nested under `start`
                elif event == "media":
                    await self._on_media(data["media"]["payload"])
                elif event == "playedStream":
                    if data.get("name") == f"turn-{self.turn}":
                        self.speaking = False
                        self.t_played = time.monotonic()
                        self._agent_speaking(False)
                elif event == "clearedAudio":
                    self.speaking = False
                    self.gate.set()
                    self._agent_speaking(False)
        except WebSocketDisconnect:
            pass  # Vobiz ends a call by closing the socket; there is no inbound `stop`
        finally:
            await self.close()

    def _on_start(self, start: dict) -> None:
        self.stream_id, self.call_id = start["streamId"], start.get("callId")
        log.info("[%s] stream started, mediaFormat=%s", self.call_id, start.get("mediaFormat"))
        self._spawn(self._greet())
        self._spawn(self._live_loop())
        self._spawn(self._silence_watch())
        self._spawn(self._time_cap())

    async def _on_media(self, payload: str) -> None:
        ulaw = base64.b64decode(payload)
        level = loudness(ulaw)
        if self.vad.feed(level):
            self.last_voice = time.monotonic()
        if self._playing() and self.vad.talking:
            self.vad.reset()
            await self._barge_in(f"caller talking (level {level}, floor {self.vad.floor})")
        if self.live_ready:
            with suppress(Exception):
                await self.live.send_audio(self.up.feed(ulaw))

    async def _send(self, obj: dict) -> None:
        async with self._send_lock:
            await self.ws.send_text(json.dumps(obj))

    def _agent_speaking(self, on: bool) -> None:
        """Fish STT treats a short 'mm-hm' while the agent talks as a backchannel, not a new turn."""
        if on != self.told_speaking and hasattr(self.live, "agent_speaking"):
            self.told_speaking = on
            self._spawn(self.live.agent_speaking(on))

    # ---- Gemini side ---------------------------------------------------------------------

    async def _live_loop(self) -> None:
        t0 = time.monotonic()
        try:
            await self.live.connect()
            self.live_ready = True
            log.info("[%s] %s connected in %d ms", self.call_id,
                     "Fish Audio STT" if self.cfg.pipeline == "fish" else "Gemini Live",
                     (time.monotonic() - t0) * 1000)
            async for ev in self.live.events():
                if ev.kind == "caller":
                    self.caller_words.append(ev.text)
                elif ev.kind == "reply":
                    await self._on_reply_text(ev.text)
                elif ev.kind == "end_call":
                    # A goodbye we dropped (Gemini answering noise) must not end the call.
                    if self.dropping or (self.reply is None and not self._playing()):
                        log.info("[%s] ignored end_call: its reply was not spoken", self.call_id)
                    else:
                        self.ending = True
                        self.ended_by = "agent"
                        self._spawn(self._hang_up())
                elif ev.kind == "transfer":
                    if (not self.cfg.transfer_number or self.dropping
                            or (self.reply is None and not self._playing())):
                        log.info("[%s] ignored transfer: its reply was not spoken", self.call_id)
                    else:
                        self.transferring = True
                        self._spawn(self._transfer())
                elif ev.kind == "retract":
                    # The pipeline spoke on an end-of-turn guess and the caller was not finished.
                    if self.reply is not None or self._playing():
                        await self._barge_in("caller was not finished; early reply withdrawn")
                elif ev.kind == "generation_complete":
                    await self._finish_reply()
                elif ev.kind == "interrupted":
                    # The old turn is over; whatever Gemini writes next is a new reply. If the
                    # caller is audibly still talking, Gemini cut in too early (the caller only
                    # paused): drop the half-written reply rather than speak a fragment of it.
                    # On a quiet line it was noise, so finish and play what was written.
                    self.gemini_idle, self.dropping = True, False
                    if self.reply is not None and time.monotonic() - self.last_voice < 0.4:
                        await self._barge_in("caller kept talking after Gemini answered")
                        self.dropping = False
                    else:
                        await self._finish_reply()
                elif ev.kind == "turn_complete":
                    self.gemini_idle, self.dropping = True, False
                    await self._finish_reply()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("[%s] %s session ended: %s", self.call_id, self.cfg.pipeline, e)
            if not self.closed and not self.ending:
                await self._fail_call()

    async def _fail_call(self) -> None:
        """Gemini is gone: tell the caller and hang up instead of leaving dead air."""
        self.live_ready = False
        self.ending, self.ended_by = True, "error"
        text = self.cfg.goodbye or sorry_text(self.cfg.language)
        with suppress(Exception):
            for task in list(self.pumps):
                task.cancel()
            self.pumps.clear()
            stream = await self.tts.take()
            self._start_pump(stream, self.turn + 1)
            self.turn += 1
            await stream.feed(text + " ")
            await stream.finish()
        self._spawn(self._hang_up())

    async def _on_reply_text(self, text: str) -> None:
        if self.dropping:
            return
        if self.reply is None:
            heard = "".join(self.caller_words).strip()
            if self._playing():
                # Gemini started a new turn over the agent. Real speech has already stopped the
                # agent through the detector, so this is Gemini answering noise: ignore the turn.
                log.info("[%s] dropped a reply to %r: the agent was still talking", self.call_id, heard)
                self.caller_words, self.dropping = [], True
                return
            self.gemini_idle = False
            self.turn += 1
            self.t_text = time.monotonic()
            self.caller_words = []
            if self.cfg.log_transcripts:
                log.info("[%s] caller: %s", self.call_id, heard)
            if heard:  # a prompted turn has no caller words: the caller is still silent
                self.transcript.append({"role": "caller", "text": heard})
                self.silence_step = 0
            if self.last_voice:
                log.info("[%s] turn %d: caller stopped -> first reply text %d ms", self.call_id,
                         self.turn, (self.t_text - self.last_voice) * 1000)
            t_take = time.monotonic()
            self.reply = await self.tts.take()
            self.take_ms = (time.monotonic() - t_take) * 1000
            self.reply_words, self.text_times = [], []
            self._start_pump(self.reply, self.turn)
        self.reply_words.append(text)
        self.text_times.append(time.monotonic())
        await self.reply.feed(text)

    async def _finish_reply(self) -> None:
        reply, self.reply = self.reply, None
        if reply is None:
            return
        spread = (self.text_times[-1] - self.t_text) * 1000 if self.text_times else 0
        said = "".join(self.reply_words).strip()
        if self.cfg.log_transcripts:
            log.info("[%s] agent: %s", self.call_id, said)
        self.transcript.append({"role": "agent", "text": said})
        log.info("[%s] turn %d: reply text arrived in %d chunks over %d ms", self.call_id,
                 self.turn, len(self.text_times), spread)
        with suppress(Exception):
            await reply.finish()

    # ---- speaking ------------------------------------------------------------------------

    async def _greet(self) -> None:
        self.turn += 1
        stream = await self.tts.take()
        self._start_pump(stream, self.turn)
        await stream.feed(self.cfg.greeting + " ")
        await stream.finish()

    def _start_pump(self, stream: TTSStream, turn: int) -> None:
        task = self._spawn(self._pump(stream, turn))
        self.pumps.add(task)
        task.add_done_callback(self.pumps.discard)

    async def _pump(self, stream: TTSStream, turn: int) -> None:
        """Relay Fish Audio audio to Vobiz as 20 ms playAudio frames, then mark the end of the turn.
        Vobiz plays frames back to back, so if audio arrives later than the playback position
        the caller hears silence: that gap is logged."""
        slicer = Reslicer()
        t_first, sent_s, gaps = 0.0, 0.0, []

        async def play(frame: bytes) -> None:
            nonlocal t_first, sent_s
            now = time.monotonic()
            if not t_first:
                await self.gate.wait()  # never play over a flush that is still in flight
                now = t_first = time.monotonic()
                if turn > 1 and self.last_voice:
                    log.info("[%s] turn %d: caller stopped -> first audio sent %d ms "
                             "(Fish Audio %d ms after first text)", self.call_id, turn,
                             (now - self.last_voice) * 1000, (now - self.t_text) * 1000)
                    if stream.t_first_text and stream.t_first_audio:
                        log.info("[%s] turn %d: TTS socket wait %d ms; first words sent -> Fish "
                                 "audio %d ms; Fish audio -> first frame %d ms", self.call_id, turn,
                                 self.take_ms, (stream.t_first_audio - stream.t_first_text) * 1000,
                                 (now - stream.t_first_audio) * 1000)
            else:
                behind = now - (t_first + sent_s)
                if behind > 0.06:
                    gaps.append(f"{behind * 1000:.0f} ms at {sent_s:.1f} s")
                    t_first += behind  # playback restarts from here
            self.speaking = True
            self._agent_speaking(True)
            sent_s += len(frame) / 8000
            await self._send({"event": "playAudio", "media": {
                "contentType": "audio/x-mulaw", "sampleRate": 8000,
                "payload": base64.b64encode(frame).decode()}})

        try:
            async for chunk in stream.audio():
                for frame in slicer.feed(chunk):
                    await play(frame)
            last = slicer.flush()
            if last:
                await play(last)
            await self._send({"event": "checkpoint", "streamId": self.stream_id, "name": f"turn-{turn}"})
            if gaps:
                log.warning("[%s] turn %d: playback gaps (audio arrived late): %s", self.call_id,
                            turn, ", ".join(gaps))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("[%s] turn %d playback failed: %s", self.call_id, turn, e)
        finally:
            await stream.close()

    async def _barge_in(self, why: str) -> None:
        reply, self.reply = self.reply, None
        for task in list(self.pumps):
            task.cancel()
        self.pumps.clear()  # cancelled pumps finish on the next loop pass; they are not playing
        if reply is not None:
            await reply.close()
        if hasattr(self.live, "cancel_reply"):
            self.live.cancel_reply()  # stop writing the reply the caller talked over
        if not self.gemini_idle:
            self.dropping = True  # the rest of this Gemini turn is the reply being cut off
        self.barge_ins += 1
        self.ending = False  # the caller is still talking: do not hang up on them
        self.transferring = False
        log.info("[%s] barge-in: %s", self.call_id, why)
        self.speaking = False
        self._agent_speaking(False)
        self.gate.clear()
        await self._send({"event": "clearAudio", "streamId": self.stream_id})
        self._spawn(self._release_gate())

    async def _silence_watch(self) -> None:
        """A caller who goes quiet gets one gentle 'are you still there?', then a goodbye and
        hang-up, instead of an open line with nobody on it."""
        limit = self.cfg.silence_prompt_s
        if limit <= 0:
            return
        while not self.closed:
            await asyncio.sleep(min(1.0, limit / 4))
            if (not self.live_ready or self.ending or self.reply is not None or self._playing()
                    or not self.gemini_idle):
                continue
            idle = time.monotonic() - max(self.last_voice, self.t_played)
            if idle < limit:
                continue
            self.silence_step += 1
            self.t_played = time.monotonic()  # restart the clock
            if self.silence_step == 1:
                log.info("[%s] caller silent for %d s: asking if they are there", self.call_id, idle)
                text = ("The caller has been silent. Gently ask, in one short sentence, whether "
                        "they are still there."
                        + (f' Say exactly: "{self.cfg.reprompt}"' if self.cfg.reprompt else ""))
            else:
                log.info("[%s] caller still silent: saying goodbye", self.call_id)
                text = ("The caller is not responding. Say one short polite goodbye, then call "
                        "end_call."
                        + (f' Say exactly: "{self.cfg.goodbye}"' if self.cfg.goodbye else ""))
            with suppress(Exception):
                await self.live.send_text(text)

    async def _transfer(self) -> None:
        """Hand the caller to a human after the 'connecting you' sentence has played. Vobiz then
        runs the <Dial> XML and closes this media socket; if the API call fails the agent says so."""
        deadline = time.monotonic() + 15
        await asyncio.sleep(0.3)
        while (self.reply is not None or self._playing()) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        if not self.transferring or self.closed:
            return
        if not self.call_id:
            ok, detail = False, "no call id in the start event"
        else:
            secret = self.cfg.stream_secret or "stream"
            ok, detail = await asyncio.to_thread(request_transfer, self.cfg, self.call_id, secret)
        if ok:
            self.ended_by = "transfer"
            log.info("[%s] transferred to a human (%s)", self.call_id, detail)
            return
        self.transferring = False
        log.error("[%s] transfer failed: %s", self.call_id, detail)
        with suppress(Exception):
            await self.live.send_text(
                "The transfer failed. Apologise in one short sentence, say you cannot connect them "
                "right now, and offer to have a person call them back.")

    async def _time_cap(self) -> None:
        """A public demo must not run for ever: at MAX_CALL_S the agent closes the call politely,
        and 20 s later the socket is closed whatever the model did."""
        limit = self.cfg.max_call_s
        if limit <= 0:
            return
        await asyncio.sleep(limit)
        if self.closed or self.ending:
            return
        log.info("[%s] call reached MAX_CALL_S=%d s: closing it", self.call_id, limit)
        self.ended_by = "time_limit"
        with suppress(Exception):
            await self.live.send_text(
                "The call time limit has been reached. Say one short polite goodbye, then call "
                "end_call." + (f' Say exactly: "{self.cfg.goodbye}"' if self.cfg.goodbye else ""))
        await asyncio.sleep(20)
        if not self.closed:
            self.ending = False
            with suppress(Exception):
                await self._send({"event": "stop", "streamId": self.stream_id})
            with suppress(Exception):
                await self.ws.close()

    async def _hang_up(self) -> None:
        """End the call after the goodbye has finished playing. Waits for the reply text to end
        and the audio to be played; a caller who talks over the goodbye cancels the hang-up."""
        deadline = time.monotonic() + 15
        await asyncio.sleep(0.3)
        while (self.reply is not None or self._playing()) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        if not self.ending or self.closed:
            return
        log.info("[%s] goodbye played: hanging up", self.call_id)
        with suppress(Exception):
            await self._send({"event": "stop", "streamId": self.stream_id})
        await asyncio.sleep(1.0)
        with suppress(Exception):
            await self.ws.close()  # if Vobiz kept the call open after `stop`, closing ends it

    async def _release_gate(self) -> None:
        try:
            await asyncio.wait_for(self.gate.wait(), self.cfg.clear_ack_timeout_s)
        except asyncio.TimeoutError:
            log.warning("[%s] no clearedAudio within %.1fs, resuming anyway", self.call_id,
                        self.cfg.clear_ack_timeout_s)
            self.gate.set()

    # ---- teardown ------------------------------------------------------------------------

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for task in list(self.tasks):
            task.cancel()
        for task in list(self.tasks):
            with suppress(asyncio.CancelledError, Exception):
                await task
        if self.reply is not None:
            await self.reply.close()
        with suppress(Exception):
            await self.live.close()
        if self.cfg.outcome_webhook_url:
            await asyncio.to_thread(post_outcome, self.cfg, self.outcome())
        log.info("[%s] call ended: %d barge-ins; line noise floor %d, speech threshold %d, peak %d",
                 self.call_id, self.barge_ins, self.vad.floor, self.vad.threshold, self.vad.peak)
