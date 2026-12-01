"""PIPELINE=fish (the default): Fish Audio hears the caller, a Gemini text model writes the reply,
Fish Audio speaks it.

    caller audio --> Fish STT (transcribe-stream-1) --turn text--> Gemini text model --reply text-->
                     bridge.py --> Fish TTS (S3 Pro) --> caller

This class has the same surface as gemini_live.LiveSession (connect, send_audio, send_text,
events, close) and emits the same events, so bridge.py runs either pipeline unchanged.

Latency: Fish commits a turn about 1.1 s after the caller stops, but sends an eager end-of-turn
guess about 0.5 s earlier. The reply is started on the guess and held; when the commit arrives with
the same text it is released at once, with its first words usually already written. A
`turn_resumed` (the caller only paused) or a different committed text throws the guess away.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import suppress

from google import genai
from google.genai import types

from config import Config
from fish_stt import FishSTT, SttEvent
from gemini_live import Event, declarations, system_text

log = logging.getLogger("pipeline")


def user(text: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=text)])


def model(text: str) -> types.Content:
    return types.Content(role="model", parts=[types.Part(text=text)])


class LLM:
    """Streams a reply from a Gemini text model: ("text", words) and ("call", tool name) items."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        # No SDK retries: a failed or overloaded request goes to the fallback model at once.
        self.client = genai.Client(api_key=cfg.gemini_api_key, http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(attempts=1)))

    def thinking_for(self, model_name: str) -> types.ThinkingConfig | None:
        """`off` = the fastest setting: budget 0 (3.5 Flash-Lite refuses 0 and gets `minimal`)."""
        level = self.cfg.llm_thinking
        if level == "off":
            if "3.5-flash-lite" in model_name:
                return types.ThinkingConfig(thinking_level="minimal")
            return types.ThinkingConfig(thinking_budget=0)
        return types.ThinkingConfig(thinking_level=level)

    async def warm(self) -> None:
        """Open the HTTPS connection during the greeting, so the first reply does not pay for it."""
        await self.client.aio.models.get(model=self.cfg.llm_models[0])

    async def reply(self, contents: list[types.Content], system: str, model_name: str):
        config = types.GenerateContentConfig(
            system_instruction=system, max_output_tokens=self.cfg.max_reply_tokens,
            thinking_config=self.thinking_for(model_name),
            tools=[types.Tool(function_declarations=declarations(self.cfg))])
        stream = await self.client.aio.models.generate_content_stream(
            model=model_name, contents=contents, config=config)
        async for chunk in stream:
            for cand in (chunk.candidates or [])[:1]:
                for part in (cand.content.parts if cand.content else None) or []:
                    if part.thought:
                        continue
                    if part.text:
                        yield "text", part.text
                    if part.function_call and part.function_call.name:
                        yield "call", part.function_call.name


class Generation:
    """One reply being written. Held (buffered) while it answers an eager guess; released when the
    turn is committed with the same text."""

    def __init__(self, pipe: "FishPipeline", prompt: str, turn: int, released: bool) -> None:
        self.pipe, self.prompt, self.turn, self.released = pipe, prompt, turn, released
        self.buffer: list = []
        self.words: list[str] = []
        self.finished = False
        self.t0 = time.monotonic()
        self.t_first = 0.0
        self.spoken_early = False
        self.task = asyncio.create_task(self._run())

    def _emit(self, item) -> None:
        if self.released:
            self.pipe.out.put_nowait(item)
        else:
            self.buffer.append(item)

    def release(self) -> None:
        self.released = True
        for item in self.buffer:
            self.pipe.out.put_nowait(item)
        self.buffer.clear()
        if self.finished:
            self.pipe._remember(self)

    def cancel(self) -> None:
        self.task.cancel()

    async def _run(self) -> None:
        """Ask the first LLM_PARALLEL models at once and keep whichever starts writing first; start
        the next model in the list after LLM_HEDGE_MS of silence, or when one fails."""
        cfg = self.pipe.cfg
        contents = self.pipe.history + [user(self.prompt)]
        models = list(cfg.llm_models)
        q: asyncio.Queue = asyncio.Queue()
        tasks: dict[str, asyncio.Task] = {}

        async def stream(name: str) -> None:
            try:
                async for kind, value in self.pipe.llm.reply(contents, self.pipe.system, name):
                    await q.put((name, kind, value))
                await q.put((name, "done", None))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await q.put((name, "error", e))

        def start_next() -> bool:
            for name in models:
                if name not in tasks:
                    tasks[name] = asyncio.create_task(stream(name))
                    return True
            return False

        winner, failed, last_error = None, set(), None
        for _ in range(min(cfg.llm_parallel, len(models))):
            start_next()
        try:
            while True:
                waiting = winner is None and len(tasks) < len(models) and cfg.llm_hedge_ms > 0
                try:
                    name, kind, value = await asyncio.wait_for(
                        q.get(), cfg.llm_hedge_ms / 1000 if waiting else None)
                except asyncio.TimeoutError:
                    start_next()
                    log.info("LLM silent after %d ms: also asking %s", cfg.llm_hedge_ms, list(tasks)[-1])
                    continue
                if winner is not None and name != winner:
                    continue
                if kind in ("error", "done") and winner is None:
                    failed.add(name)
                    if kind == "error":
                        last_error = value
                        log.warning("LLM %s failed: %s", name, value)
                    start_next()
                    if failed >= set(tasks):
                        break  # every model asked has finished without writing
                    continue
                if kind == "error":  # the winner failed part-way: keep what was said
                    log.warning("LLM %s failed mid-reply: %s", name, value)
                    break
                if kind == "done":
                    break
                if winner is None:
                    winner, self.t_first = name, time.monotonic()
                    for other, task in tasks.items():
                        if other != name:
                            task.cancel()
                    log.info("LLM %s answered first, %d ms", name, (self.t_first - self.t0) * 1000)
                if kind == "text":
                    self.words.append(value)
                    self._emit(Event("reply", value))
                elif value == "end_call":
                    self._emit(Event("end_call"))
                elif value == "transfer_to_human":
                    self._emit(Event("transfer"))
        finally:
            for task in tasks.values():
                task.cancel()
        if winner is None and last_error is not None:
            self._emit(RuntimeError(f"no LLM could write a reply: {last_error}"))
            return
        self._emit(Event("generation_complete"))
        self._emit(Event("turn_complete"))
        self.finished = True
        if self.released:
            self.pipe._remember(self)


class FishPipeline:
    def __init__(self, cfg: Config, stt: FishSTT | None = None, llm: LLM | None = None) -> None:
        self.cfg = cfg
        self.stt = stt or FishSTT(cfg, 16000)
        self.llm = llm or LLM(cfg)
        self.system = system_text(cfg)
        self.out: asyncio.Queue = asyncio.Queue()
        self.history: list[types.Content] = []
        self.gen: Generation | None = None
        self.reader: asyncio.Task | None = None
        self.t_eager: dict[int, float] = {}

    # ---- the LiveSession surface bridge.py uses -------------------------------------------

    async def connect(self) -> None:
        await self.stt.connect(self.cfg.greeting)
        self.reader = asyncio.create_task(self._read())
        asyncio.create_task(self._warm())

    async def send_audio(self, pcm16k: bytes) -> None:
        await self.stt.send_audio(pcm16k)

    async def send_text(self, text: str) -> None:
        """An instruction from the bridge (caller went quiet, time limit, failed transfer)."""
        self._replace(Generation(self, f"(Instruction, not words the caller said: {text})", -1, True))

    async def agent_speaking(self, speaking: bool) -> None:
        with suppress(Exception):
            await self.stt.agent_speaking(speaking)

    def cancel_reply(self) -> None:
        """Barge-in: stop writing the reply the caller just talked over."""
        if self.gen is not None and not self.gen.finished:
            self.gen.cancel()
            if self.gen.released:
                self.out.put_nowait(Event("turn_complete"))
            self.gen = None

    async def events(self):
        while True:
            item = await self.out.get()
            if isinstance(item, Exception):
                raise item
            yield item

    async def close(self) -> None:
        if self.gen is not None:
            self.gen.cancel()
        if self.reader is not None:
            self.reader.cancel()
        await self.stt.close()

    # ---- internals -----------------------------------------------------------------------

    async def _warm(self) -> None:
        with suppress(Exception):
            await self.llm.warm()

    def _replace(self, gen: Generation | None) -> None:
        old, self.gen = self.gen, gen
        if old is not None and not old.finished:
            old.cancel()
            if old.released:  # the bridge was reading that reply: close its turn
                self.out.put_nowait(Event("turn_complete"))

    def _remember(self, gen: Generation) -> None:
        said = "".join(gen.words).strip()
        self.history += [user(gen.prompt), model(said or "(ended the call)")]
        self.history = self.history[-40:]
        if said:
            asyncio.create_task(self.stt.add_context("assistant", said))

    async def _read(self) -> None:
        try:
            async for ev in self.stt.events():
                await self.on_stt(ev)
            raise RuntimeError("Fish STT closed the session")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.out.put_nowait(e)

    async def on_stt(self, ev: SttEvent) -> None:
        g = self.gen
        if ev.kind == "eager":
            if ev.text:
                self.t_eager[ev.turn] = time.monotonic()
                early = self.cfg.stt_speak_on_eager
                if early:
                    self.out.put_nowait(Event("caller", ev.text))
                self._replace(Generation(self, ev.text, ev.turn, released=early))
                if early:
                    self.gen.spoken_early = True
        elif ev.kind == "resumed":
            if g is not None and g.turn == ev.turn:
                if getattr(g, "spoken_early", False):
                    log.info("turn %d: caller resumed after the eager guess; withdrawing the early reply", ev.turn)
                    self.out.put_nowait(Event("retract"))
                self._replace(None)
        elif ev.kind == "committed":
            held = g is not None and not g.released and g.turn == ev.turn
            if not ev.user_turn or not ev.text:
                if held:
                    self._replace(None)
                log.info("ignored turn %d (%s): %r", ev.turn, ev.raw.get("turn_kind") or ev.reason, ev.text)
                return
            early = self.t_eager.pop(ev.turn, 0.0)
            if g is not None and g.turn == ev.turn and getattr(g, "spoken_early", False):
                if g.prompt == ev.text:
                    log.info("turn %d: committed %d ms after the eager guess; already speaking", ev.turn,
                             (time.monotonic() - early) * 1000)
                    return
                log.info("turn %d: committed text differs from the early reply; withdrawing it", ev.turn)
                self.out.put_nowait(Event("retract"))
                self._replace(None)
                held = False
            self.out.put_nowait(Event("caller", ev.text))
            if held and g.prompt == ev.text:
                g.release()
                log.info("turn %d: committed %d ms after the eager guess; reply reused (%s)", ev.turn,
                         (time.monotonic() - early) * 1000,
                         f"first words {int((g.t_first - g.t0) * 1000)} ms after the guess" if g.t_first
                         else "still writing")
            else:
                if held:
                    log.info("turn %d: committed text differs from the eager guess; rewriting", ev.turn)
                self._replace(Generation(self, ev.text, ev.turn, released=True))
        elif ev.kind == "error":
            log.warning("Fish STT error: %s", ev.text)
            if not ev.user_turn:  # not recoverable
                raise RuntimeError(f"Fish STT: {ev.text}")
