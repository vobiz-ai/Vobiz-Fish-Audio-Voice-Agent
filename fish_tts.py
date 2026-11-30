"""Fish Audio text-to-speech over WebSocket (MessagePack), with a socket opened ahead of time.

Opening a TTS socket costs a TCP + TLS handshake before any text can be sent. Paying that inside a
turn is a large avoidable delay, so the agent keeps one socket open and ready, and opens the next
one in the background as soon as it takes it.

Fish has no mu-law output (wav / pcm / mp3 / opus only), so we ask for raw PCM16 at 8 kHz and
convert to mu-law here (audio.PcmToUlaw). Fish's `start` message carries the voice and format, so
it is sent with the first text; an idle spare is just an open, authenticated connection.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import AsyncIterator

import msgpack
from websockets.asyncio.client import connect
from websockets.protocol import State

from audio import PcmToUlaw

log = logging.getLogger("tts")

MAX_IDLE_S = 20  # a spare older than this is replaced rather than trusted


class TTSError(RuntimeError):
    pass


class TTSStream:
    """One synthesis request on one socket: text in, mu-law 8 kHz audio out."""

    def __init__(self, url: str, api_key: str, model: str, voice_id: str,
                 sample_rate: int = 8000, latency: str = "balanced",
                 min_chunk_length: int = 10, flush_after: int = 0, speed: float = 1.0) -> None:
        self.url, self.api_key, self.model = url, api_key, model
        self.start: dict | None = {"event": "start", "request": {
            "text": "", "format": "pcm", "sample_rate": sample_rate, "latency": latency,
            "reference_id": voice_id or None, "normalize": True,
            # Fish holds streamed text until it has ~50 characters (default); 10 starts speaking
            # after the first few words: first audio ~900 ms -> ~510 ms in our benchmark.
            "min_chunk_length": min_chunk_length}}
        if speed != 1.0:
            # Speaking rate. drama-3 is the fastest model to its first audio but speaks slowly;
            # 1.2 brings a sentence from ~7.1 s to ~5.3 s with no extra start delay (30 Nov 2026).
            self.start["request"]["prosody"] = {"speed": speed, "volume": 0}
        self.convert = PcmToUlaw(sample_rate)
        self.ws = None
        self.opened_at = 0.0
        self._pending = ""
        # Fish only starts speaking once it has the end of the text, so a long reply waits for its
        # last word. One flush after `flush_after` characters starts the speech early; 0 = never.
        self.flush_after, self._sent_chars, self._flushed = flush_after, 0, False
        self.t_first_text = 0.0  # when the first words went to Fish
        self.t_first_audio = 0.0

    async def connect(self) -> "TTSStream":
        self.ws = await connect(
            self.url, open_timeout=10, max_size=None,
            additional_headers={"Authorization": f"Bearer {self.api_key}", "model": self.model})
        self.opened_at = time.monotonic()
        return self

    @property
    def usable(self) -> bool:
        return (self.ws is not None and self.ws.state is State.OPEN
                and time.monotonic() - self.opened_at < MAX_IDLE_S)

    async def _send(self, msg: dict) -> None:
        await self.ws.send(msgpack.packb(msg, use_bin_type=True))

    async def _begin(self) -> None:
        if self.start is not None:
            start, self.start = self.start, None
            await self._send(start)

    async def feed(self, text: str) -> None:
        """Send streamed text in whole words, each followed by a space. The docs do not say how
        Fish joins text events, so we never rely on it: a word split across two model chunks
        ("assis" + "tant") must not arrive as two words."""
        self._pending += text
        cut = max(self._pending.rfind(" "), self._pending.rfind("\n"))
        if cut <= 0:
            return
        words, self._pending = self._pending[:cut].strip(), self._pending[cut:]
        if words:
            await self._begin()
            self.t_first_text = self.t_first_text or time.monotonic()
            await self._send({"event": "text", "text": words + " "})
            self._sent_chars += len(words) + 1
            if self.flush_after and not self._flushed and self._sent_chars >= self.flush_after:
                self._flushed = True
                await self._send({"event": "flush"})

    async def finish(self) -> None:
        rest, self._pending = self._pending.strip(), ""
        await self._begin()
        if rest:
            self.t_first_text = self.t_first_text or time.monotonic()
            await self._send({"event": "text", "text": rest})
        await self._send({"event": "stop"})

    async def audio(self) -> AsyncIterator[bytes]:
        async for raw in self.ws:
            msg = msgpack.unpackb(raw, raw=False)
            kind = msg.get("event")
            if kind == "audio":
                self.t_first_audio = self.t_first_audio or time.monotonic()
                out = self.convert.feed(msg["audio"])
                if out:
                    yield out
            elif kind == "finish":
                if msg.get("reason") != "stop":
                    raise TTSError(f"Fish TTS finished with {msg.get('reason')!r}")
                return

    async def close(self) -> None:
        if self.ws is not None:
            await self.ws.close()


class WarmTTS:
    """Hands out ready TTS sockets and always keeps the next one opening in the background.
    A spare that has idled for a while is swapped for a fresh one before anyone needs it, so a
    turn never waits on a socket that the server may have dropped."""

    def __init__(self, *args, **kwargs) -> None:
        self.args, self.kwargs = args, kwargs
        self._next: asyncio.Task | None = None
        self._refresher: asyncio.Task | None = None

    def _open(self) -> asyncio.Task:
        return asyncio.create_task(TTSStream(*self.args, **self.kwargs).connect())

    def prime(self) -> None:
        if self._next is None or self._next.done() and self._next.exception() is not None:
            self._next = self._open()
        if self._refresher is None:
            self._refresher = asyncio.create_task(self._refresh())

    async def _refresh(self) -> None:
        while True:
            await asyncio.sleep(5)
            task = self._next
            if task is None or not task.done() or task.exception() is not None:
                continue
            stream = task.result()
            if time.monotonic() - stream.opened_at > MAX_IDLE_S - 6 or not stream.usable:
                self._next = self._open()
                await stream.close()

    async def take(self) -> TTSStream:
        self.prime()
        task, self._next = self._next, None
        try:
            stream = await task
        except Exception as e:
            log.warning("spare TTS socket failed (%s), opening a fresh one", e)
            stream = await TTSStream(*self.args, **self.kwargs).connect()
        if not stream.usable:
            await stream.close()
            stream = await TTSStream(*self.args, **self.kwargs).connect()
        self.prime()
        return stream

    async def close(self) -> None:
        if self._refresher is not None:
            self._refresher.cancel()
            self._refresher = None
        task, self._next = self._next, None
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            stream = await task
        except BaseException:
            return
        await stream.close()
