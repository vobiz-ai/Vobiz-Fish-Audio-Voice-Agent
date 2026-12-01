"""Fish Audio realtime speech-to-text (transcribe-stream-1): caller audio in, finished turns out.

Protocol (docs.fish.audio/api-reference/endpoint/websocket/asr-realtime): one WebSocket at
wss://api.fish.audio/v1/asr/realtime with `Authorization: Bearer <key>`. Every message is a
MessagePack map in a binary frame. The client sends one `config`, waits for `session_started`, then
streams `{"type": "audio", "data": <pcm_s16le bytes>}`. The server decides when the caller has
finished ("auto" turn detection judges meaning, not just silence) and sends exactly one `committed`
per turn. With `eager` on it also sends `eager_end_of_turn` about half a second earlier, which the
pipeline uses to start writing the reply; `turn_resumed` cancels that guess.

While the agent is talking the client says so with `agent_speaking`, so a short "mm-hm" from the
caller comes back as a backchannel instead of taking the turn.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import msgpack
import websockets

from config import Config

log = logging.getLogger("stt")


@dataclass
class SttEvent:
    kind: str  # "speech_start" | "eager" | "resumed" | "committed" | "error"
    text: str = ""
    turn: int = -1
    user_turn: bool = True
    language: str = ""
    reason: str = ""
    raw: dict = field(default_factory=dict)


def config_message(cfg: Config, sample_rate: int, greeting: str) -> dict:
    turn = {"mode": cfg.stt_turn_mode, "eager": cfg.stt_eager and cfg.stt_turn_mode == "auto"}
    if cfg.stt_silence_ms:
        turn["silence_timeout_ms"] = cfg.stt_silence_ms
    msg = {
        "type": "config",
        "protocol_version": 1,
        "audio": {"format": "pcm_s16le", "sample_rate": sample_rate, "channels": 1},
        "turn_detection": turn,
        # One speaker per call and no "[laughter]" tags in what the LLM reads.
        "results": {"drafts": False, "diarize": False, "tag_audio_events": False},
    }
    context = {}
    if greeting:
        context["history"] = [{"role": "assistant", "text": greeting[:2000]}]
    if cfg.stt_terms:
        context["terms"] = list(cfg.stt_terms)  # up to 100 terms of up to 32 characters
    if context:
        msg["context"] = context
    return msg


def parse(msg: dict) -> SttEvent | None:
    """Turn one server message into the event the pipeline acts on (None = nothing to do)."""
    kind = msg.get("type")
    if kind == "speech_start":
        return SttEvent("speech_start", turn=msg.get("turn_index", -1))
    if kind == "eager_end_of_turn":
        return SttEvent("eager", text=(msg.get("text") or "").strip(), turn=msg.get("turn_index", -1))
    if kind == "turn_resumed":
        return SttEvent("resumed", turn=msg.get("turn_index", -1))
    if kind == "committed":
        return SttEvent("committed", text=(msg.get("text") or "").strip(),
                        turn=msg.get("turn_index", -1),
                        # Answer by `user_turn`, not `reason`; a missing value means true.
                        user_turn=bool(msg.get("user_turn", True)),
                        language=msg.get("language_code") or msg.get("language") or "",
                        reason=msg.get("reason", ""), raw=msg)
    if kind == "error":
        return SttEvent("error", text=f"{msg.get('error_type')}: {msg.get('message')}",
                        user_turn=bool(msg.get("recoverable", False)), raw=msg)
    return None


class FishSTT:
    def __init__(self, cfg: Config, sample_rate: int = 16000) -> None:
        self.cfg, self.sample_rate = cfg, sample_rate
        self.ws = None
        self.session_id = ""
        self._lock = asyncio.Lock()

    async def connect(self, greeting: str = "") -> None:
        headers = {"Authorization": f"Bearer {self.cfg.fish_api_key}", "model": self.cfg.stt_model}
        self.ws = await websockets.connect(self.cfg.stt_url, additional_headers=headers,
                                           max_size=2 ** 22, open_timeout=10)
        await self._send(config_message(self.cfg, self.sample_rate, greeting))
        while True:  # the config must be answered before audio is useful
            msg = msgpack.unpackb(await asyncio.wait_for(self.ws.recv(), 10), raw=False)
            if msg.get("type") == "session_started":
                self.session_id = msg.get("session_id", "")
                return
            if msg.get("type") == "error":
                raise RuntimeError(f"Fish STT refused the session: {msg.get('error_type')}: {msg.get('message')}")

    async def _send(self, msg: dict) -> None:
        async with self._lock:
            await self.ws.send(msgpack.packb(msg, use_bin_type=True))

    async def send_audio(self, pcm: bytes) -> None:
        await self._send({"type": "audio", "data": pcm})

    async def agent_speaking(self, speaking: bool) -> None:
        if self.cfg.stt_turn_mode == "auto":
            await self._send({"type": "agent_speaking", "speaking": speaking})

    async def add_context(self, role: str, text: str) -> None:
        if text:
            await self._send({"type": "context_add", "items": [{"role": role, "text": text[:2000]}]})

    async def events(self):
        async for raw in self.ws:
            if isinstance(raw, str):
                continue
            ev = parse(msgpack.unpackb(raw, raw=False))
            if ev is not None:
                yield ev

    async def close(self) -> None:
        if self.ws is None:
            return
        ws, self.ws = self.ws, None
        try:
            await ws.send(msgpack.packb({"type": "audio_done"}, use_bin_type=True))
        except Exception:
            pass
        try:
            await ws.close()
        except Exception:
            pass
