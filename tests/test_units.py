import asyncio
import json

import pytest

from audio import ULAW_TO_PCM, Reslicer, SpeechDetector, Upsampler, loudness
from config import Config, normalise_host
import msgpack
from array import array

from fish_tts import TTSStream


def test_ulaw_table_matches_g711_reference_points():
    assert ULAW_TO_PCM[0xFF] == 0 and ULAW_TO_PCM[0x7F] == 0  # both mu-law zeros
    assert ULAW_TO_PCM[0x00] == -32124 and ULAW_TO_PCM[0x80] == 32124  # the extremes


def test_upsampler_doubles_the_rate_and_interpolates_across_frames():
    up = Upsampler()
    a = up.feed(bytes([0x80]))  # one loud sample
    b = up.feed(bytes([0xFF]))  # then silence
    assert len(a) == 4 and len(b) == 4  # 1 sample in -> 2 PCM16 samples out
    import array
    s = array.array("h", a + b)
    assert s.tolist() == [16062, 32124, 16062, 0]


def test_loudness_separates_silence_from_speech():
    assert loudness(b"\xff" * 160) == 0
    assert loudness(b"\x80" * 160) > 30000


def test_reslicer_emits_exact_20ms_frames_and_pads_the_tail():
    r = Reslicer()
    assert [len(f) for f in r.feed(b"\x01" * 330)] == [160, 160]
    tail = r.flush()
    assert len(tail) == 160 and tail.endswith(b"\xff")
    assert r.flush() is None


def test_normalise_host():
    assert normalise_host("https://abc.ngrok-free.app/") == "abc.ngrok-free.app"
    with pytest.raises(ValueError):
        normalise_host("https://abc.example.com/docs")


class _WS:
    def __init__(self):
        self.sent = []

    async def send(self, m):
        self.sent.append(msgpack.unpackb(m, raw=False))


async def test_tts_feed_sends_whole_words_only():
    s = TTSStream("wss://x", "k", "m", "v")
    s.ws = _WS()
    for piece in [" Hel", "lo the", "re, I am your assis", "tant."]:
        await s.feed(piece)
    await s.finish()
    assert s.ws.sent[0]["event"] == "start"
    assert s.ws.sent[0]["request"]["format"] == "pcm" and s.ws.sent[0]["request"]["sample_rate"] == 8000
    texts = [m["text"] for m in s.ws.sent if m["event"] == "text"]
    assert texts == ["Hello ", "there, I am your ", "assistant."]
    assert s.ws.sent[-1] == {"event": "stop"}


def test_pcm_to_ulaw_matches_the_decoder_and_handles_split_samples():
    from audio import PcmToUlaw, ULAW_TO_PCM
    pcm = array("h", [0, 1000, -1000, 8000, -8000, 32767, -32768]).tobytes()
    conv = PcmToUlaw(8000)
    out = conv.feed(pcm[:5]) + conv.feed(pcm[5:])  # a sample split across chunks
    assert len(out) == 7
    for want, b in zip(array("h", pcm), out):
        assert abs(ULAW_TO_PCM[b] - want) <= max(40, abs(want) // 16)


def test_pcm_to_ulaw_downsamples_by_averaging():
    from audio import PcmToUlaw, ULAW_TO_PCM
    out = PcmToUlaw(16000).feed(array("h", [1000, 1000, -1000, -1000]).tobytes())
    assert len(out) == 2 and ULAW_TO_PCM[out[0]] > 900 and ULAW_TO_PCM[out[1]] < -900


def test_speech_detector_needs_sustained_speech_above_the_noise_floor():
    d = SpeechDetector(needed=15, window=20)
    for _ in range(100):
        d.feed(120)  # a noisy line
    assert d.floor == 120 and d.threshold == 480
    for _ in range(6):
        d.feed(3000)  # a cough
    assert not d.talking
    for _ in range(14):
        d.feed(120)
    for _ in range(15):
        d.feed(2500)  # 300 ms of speech
    assert d.talking


async def test_tts_flushes_once_after_enough_text():
    s = TTSStream("wss://x", "k", "m", "v", flush_after=12)
    s.ws = _WS()
    for piece in ["Hello there ", "my friend, how ", "are you doing today "]:
        await s.feed(piece)
    events = [m["event"] for m in s.ws.sent]
    assert events.count("flush") == 1
    assert events.index("flush") > events.index("text")


async def test_tts_speed_is_sent_as_prosody_only_when_set():
    s = TTSStream("wss://x", "k", "m", "v", speed=1.2)
    s.ws = _WS()
    await s.feed("Hello there ")
    assert s.ws.sent[0]["request"]["prosody"] == {"speed": 1.2, "volume": 0}
    plain = TTSStream("wss://x", "k", "m", "v")
    plain.ws = _WS()
    await plain.feed("Hello there ")
    assert "prosody" not in plain.ws.sent[0]["request"]


def test_outcome_webhook_is_signed(monkeypatch):
    import hashlib, hmac
    import bridge
    sent = {}

    class R:
        status_code = 200

    import requests
    monkeypatch.setattr(requests, "post", lambda url, data, headers, timeout: sent.update(
        url=url, data=data, headers=headers) or R())
    cfg = Config("f", "g", outcome_webhook_url="https://x.example/hook", outcome_webhook_secret="s3")
    bridge.post_outcome(cfg, {"call_id": "C1", "transcript": [{"role": "caller", "text": "नमस्ते"}]})
    want = hmac.new(b"s3", sent["data"], hashlib.sha256).hexdigest()
    assert sent["headers"]["X-Signature"] == want
    assert "नमस्ते" in sent["data"].decode()


def test_watchdog_idle_clock_uses_the_last_message():
    from datetime import datetime, timezone
    import sip_watchdog
    now = datetime(2026, 11, 26, 8, 0, 40, tzinfo=timezone.utc)
    s = {"created_at": "2026-11-26T08:00:00Z",
         "items": [{"created_at": "2026-11-26T08:00:05Z"}, {"created_at": "2026-11-26T08:00:10Z"}]}
    assert sip_watchdog.idle_seconds(s, now) == 30
    assert sip_watchdog.idle_seconds({"created_at": "2026-11-26T08:00:00Z", "items": []}, now) == 40
