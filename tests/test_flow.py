"""The whole call loop against a fake Vobiz (Starlette test client), a fake Gemini Live session
and fake Fish Audio sockets, so it runs without the network or any key."""

import asyncio
import base64
import json

from starlette.testclient import TestClient

from app import create_app
from config import Config
from gemini_live import Event

SECRET = "s3cret"
LOUD = base64.b64encode(b"\x80" * 160).decode()
QUIET = base64.b64encode(b"\xff" * 160).decode()


class FakeLive:
    """Each caller frame releases the next scripted Gemini event."""

    SCRIPT = [Event("caller", "what are"), Event("caller", " your hours"),     # frames 1-2
              Event("reply", " We open"), Event("reply", " at nine."),          # 3-4
              Event("generation_complete"),                                    # 5
              # while that reply is still playing:
              Event("caller", " a"), Event("reply", " Sure."),  # 6-7: Gemini answers noise: drop
              Event("turn_complete")]                           # 8

    def __init__(self, cfg):
        self.q, self.frames = asyncio.Queue(), 0

    async def connect(self):
        pass

    async def send_audio(self, pcm):
        assert len(pcm) == 640  # 20 ms of 16 kHz PCM16
        if self.frames < len(self.SCRIPT):
            self.q.put_nowait(self.SCRIPT[self.frames])
        self.frames += 1

    async def events(self):
        while True:
            yield await self.q.get()

    async def close(self):
        pass


class FakeStream:
    texts: list[list[str]] = []

    def __init__(self):
        self.sent, self.done = [], asyncio.Event()
        FakeStream.texts.append(self.sent)

    async def feed(self, text):
        self.sent.append(text)

    async def finish(self):
        self.done.set()

    async def audio(self):
        await self.done.wait()
        yield b"\x7f" * 400  # 2 full frames + an 80-byte tail

    async def close(self):
        self.done.set()


class FakeWarm:
    def prime(self):
        pass

    async def take(self):
        return FakeStream()

    async def close(self):
        pass


def media(ws, payload):
    ws.send_text(json.dumps({"event": "media", "media": {"payload": payload}}))


def recv_until(ws, pred, limit=50):
    got = []
    for _ in range(limit):
        m = json.loads(ws.receive_text())
        got.append(m)
        if pred(m):
            return got
    raise AssertionError(f"never matched; got {got}")


def test_greeting_reply_and_barge_in():
    FakeStream.texts = []
    cfg = Config("g", "k", public_hostname="h.example", stream_secret=SECRET, greeting="Hi there.")
    app = create_app(cfg, tts=FakeWarm(), live_factory=FakeLive)
    with TestClient(app) as client:
        with client.websocket_connect(f"/media/{SECRET}") as ws:
            ws.send_text(json.dumps({"event": "start", "start": {
                "streamId": "S1", "callId": "C1",
                "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000}}}))
            greet = recv_until(ws, lambda m: m.get("event") == "checkpoint")
            frames = [m for m in greet if m["event"] == "playAudio"]
            assert len(frames) == 3 and all("streamId" not in m for m in frames)
            assert greet[-1]["name"] == "turn-1"

            ws.send_text(json.dumps({"event": "playedStream", "name": "turn-1"}))

            for _ in range(5):  # caller words, the reply text, generation_complete
                media(ws, QUIET)
            reply = recv_until(ws, lambda m: m.get("event") == "checkpoint")
            assert reply[-1]["name"] == "turn-2"
            assert len([m for m in reply if m["event"] == "playAudio"]) == 3

            # No playedStream for turn-2, so the agent is still "talking". Noise, a reply to the
            # noise and a short loud burst (a cough) must not stop it...
            for _ in range(40):
                media(ws, QUIET)
            for _ in range(5):
                media(ws, LOUD)
            for _ in range(10):
                media(ws, QUIET)
            # ...but 300 ms of speech does.
            for _ in range(16):
                media(ws, LOUD)
            clear = recv_until(ws, lambda m: m.get("event") == "clearAudio")
            assert clear == [{"event": "clearAudio", "streamId": "S1"}]  # nothing played before it
            ws.send_text(json.dumps({"event": "clearedAudio", "streamId": "S1"}))

    assert FakeStream.texts[0] == ["Hi there. "]
    assert FakeStream.texts[1] == [" We open", " at nine."]
    assert len(FakeStream.texts) == 2  # the reply to the noise never reached Fish Audio


def test_wrong_secret_is_refused_before_accept():
    cfg = Config("g", "k", public_hostname="h.example", stream_secret=SECRET)
    app = create_app(cfg, tts=FakeWarm(), live_factory=FakeLive)
    with TestClient(app) as client:
        try:
            with client.websocket_connect("/media/wrong"):
                raise AssertionError("socket was accepted")
        except Exception as e:
            assert "1008" in repr(e) or "WebSocketDisconnect" in type(e).__name__


def test_answer_xml():
    cfg = Config("g", "k", public_hostname="h.example", stream_secret=SECRET)
    with TestClient(create_app(cfg, tts=FakeWarm(), live_factory=FakeLive)) as client:
        body = client.post("/answer").text
    assert 'keepCallAlive="true"' in body and 'audioTrack="inbound"' in body
    assert f"wss://h.example/media/{SECRET}" in body


class GoodbyeLive(FakeLive):
    """The caller says goodbye; Gemini says it and then calls end_call."""

    SCRIPT = [Event("caller", "bye"), Event("reply", " Goodbye."), Event("end_call"),
              Event("generation_complete")]


def test_agent_hangs_up_after_the_goodbye_is_played():
    FakeStream.texts = []
    cfg = Config("g", "k", public_hostname="h.example", stream_secret=SECRET, greeting="Hi.")
    with TestClient(create_app(cfg, tts=FakeWarm(), live_factory=GoodbyeLive)) as client:
        with client.websocket_connect(f"/media/{SECRET}") as ws:
            ws.send_text(json.dumps({"event": "start", "start": {"streamId": "S1", "callId": "C1"}}))
            recv_until(ws, lambda m: m.get("event") == "checkpoint")  # greeting
            ws.send_text(json.dumps({"event": "playedStream", "name": "turn-1"}))
            for _ in range(4):
                media(ws, QUIET)
            recv_until(ws, lambda m: m.get("event") == "checkpoint")  # the goodbye
            # Not hung up yet: the goodbye has not been played.
            ws.send_text(json.dumps({"event": "playedStream", "name": "turn-2"}))
            stop = recv_until(ws, lambda m: m.get("event") == "stop")
            assert stop[-1]["streamId"] == "S1"


class NoiseGoodbyeLive(FakeLive):
    """Gemini answers noise with a goodbye while the greeting is still playing."""

    SCRIPT = [Event("reply", " Goodbye."), Event("end_call"), Event("generation_complete")]


def test_end_call_for_a_dropped_reply_does_not_hang_up():
    cfg = Config("g", "k", public_hostname="h.example", stream_secret=SECRET, greeting="Hi.")
    with TestClient(create_app(cfg, tts=FakeWarm(), live_factory=NoiseGoodbyeLive)) as client:
        with client.websocket_connect(f"/media/{SECRET}") as ws:
            ws.send_text(json.dumps({"event": "start", "start": {"streamId": "S1", "callId": "C1"}}))
            recv_until(ws, lambda m: m.get("event") == "checkpoint")  # greeting; not yet played
            for _ in range(3):
                media(ws, QUIET)
            import time
            time.sleep(0.8)
            ws.send_text(json.dumps({"event": "playedStream", "name": "turn-1"}))
            time.sleep(0.8)
            ws.send_text(json.dumps({"event": "media", "media": {"payload": QUIET}}))  # still open


class QuietLive(FakeLive):
    SCRIPT: list = []
    prompts: list[str] = []

    async def send_text(self, text):
        QuietLive.prompts.append(text)


def test_silent_caller_is_asked_once_then_told_goodbye():
    QuietLive.prompts = []
    cfg = Config("g", "k", public_hostname="h.example", stream_secret=SECRET, greeting="Hi.",
                 silence_prompt_s=0.4)
    with TestClient(create_app(cfg, tts=FakeWarm(), live_factory=QuietLive)) as client:
        with client.websocket_connect(f"/media/{SECRET}") as ws:
            ws.send_text(json.dumps({"event": "start", "start": {"streamId": "S1", "callId": "C1"}}))
            recv_until(ws, lambda m: m.get("event") == "checkpoint")
            ws.send_text(json.dumps({"event": "playedStream", "name": "turn-1"}))
            import time
            time.sleep(1.6)
    assert len(QuietLive.prompts) >= 2
    assert "still there" in QuietLive.prompts[0] and "end_call" in QuietLive.prompts[1]


# ---- signatures, time cap, failure fallback ------------------------------------------------

def _sig(token, url, nonce):
    import base64 as b64, hashlib, hmac
    return b64.b64encode(hmac.new(token.encode(), f"{url}.{nonce}".encode(), hashlib.sha256).digest()).decode()


def test_answer_and_hangup_check_the_vobiz_signature():
    cfg = Config("g", "k", public_hostname="h.example", stream_secret=SECRET, vobiz_auth_token="tok")
    with TestClient(create_app(cfg, tts=FakeWarm(), live_factory=FakeLive)) as client:
        assert client.post("/answer").status_code == 403
        assert client.post("/answer", headers={"X-Vobiz-Signature-V3": "bad",
                                               "X-Vobiz-Signature-V3-Nonce": "123"}).status_code == 403
        good = {"X-Vobiz-Signature-V3": _sig("tok", "https://h.example/answer", "123"),
                "X-Vobiz-Signature-V3-Nonce": "123"}
        assert client.post("/answer?x=1", headers=good).status_code == 200
        assert client.post("/hangup", content=b"CallUUID=C1").status_code == 204  # logged, not acted on


def test_signature_check_is_off_without_a_token():
    cfg = Config("g", "k", public_hostname="h.example", stream_secret=SECRET)
    with TestClient(create_app(cfg, tts=FakeWarm(), live_factory=FakeLive)) as client:
        assert client.post("/answer").status_code == 200


class CapLive(FakeLive):
    SCRIPT: list = []
    prompts: list[str] = []

    async def send_text(self, text):
        CapLive.prompts.append(text)


def test_call_is_closed_politely_at_max_call_s():
    CapLive.prompts = []
    cfg = Config("g", "k", public_hostname="h.example", stream_secret=SECRET, greeting="Hi.",
                 max_call_s=0.3, silence_prompt_s=0, goodbye="Time is up.")
    with TestClient(create_app(cfg, tts=FakeWarm(), live_factory=CapLive)) as client:
        with client.websocket_connect(f"/media/{SECRET}") as ws:
            ws.send_text(json.dumps({"event": "start", "start": {"streamId": "S1", "callId": "C1"}}))
            recv_until(ws, lambda m: m.get("event") == "checkpoint")
            import time
            time.sleep(0.8)
    assert CapLive.prompts and "time limit" in CapLive.prompts[0] and "Time is up." in CapLive.prompts[0]


class BrokenLive(FakeLive):
    async def connect(self):
        raise RuntimeError("gemini down")


def test_gemini_failure_is_spoken_and_hangs_up():
    FakeStream.texts = []
    cfg = Config("g", "k", public_hostname="h.example", stream_secret=SECRET, greeting="Hi.",
                 silence_prompt_s=0, max_call_s=0)
    with TestClient(create_app(cfg, tts=FakeWarm(), live_factory=BrokenLive)) as client:
        with client.websocket_connect(f"/media/{SECRET}") as ws:
            ws.send_text(json.dumps({"event": "start", "start": {"streamId": "S1", "callId": "C1"}}))
            got = recv_until(ws, lambda m: m.get("event") == "checkpoint" and m["name"] == "turn-2")
            ws.send_text(json.dumps({"event": "playedStream", "name": "turn-1"}))
            ws.send_text(json.dumps({"event": "playedStream", "name": "turn-2"}))
            stop = recv_until(ws, lambda m: m.get("event") == "stop")
            assert stop[-1]["streamId"] == "S1"
    assert any("Sorry" in "".join(t) for t in FakeStream.texts)


# ---- human transfer -------------------------------------------------------------------------

class TransferLive(FakeLive):
    SCRIPT = [Event("caller", "a person please"), Event("reply", " Connecting you now."),
              Event("transfer"), Event("generation_complete")]
    prompts: list[str] = []

    async def send_text(self, text):
        TransferLive.prompts.append(text)


def _transfer_cfg():
    return Config("g", "k", public_hostname="h.example", stream_secret=SECRET, greeting="Hi.",
                  silence_prompt_s=0, max_call_s=0, transfer_number="+919876543210",
                  from_number="+917965860851", vobiz_auth_id="MA_1", vobiz_auth_token="tok")


def _run_transfer(monkeypatch, result):
    import bridge, time
    calls = []
    monkeypatch.setattr(bridge, "request_transfer",
                        lambda cfg, call_id, secret: calls.append((call_id, secret)) or result)
    TransferLive.prompts = []
    with TestClient(create_app(_transfer_cfg(), tts=FakeWarm(), live_factory=TransferLive)) as client:
        with client.websocket_connect(f"/media/{SECRET}") as ws:
            ws.send_text(json.dumps({"event": "start", "start": {"streamId": "S1", "callId": "C1"}}))
            recv_until(ws, lambda m: m.get("event") == "checkpoint")
            ws.send_text(json.dumps({"event": "playedStream", "name": "turn-1"}))
            for _ in range(4):
                media(ws, QUIET)
            recv_until(ws, lambda m: m.get("event") == "checkpoint")  # "Connecting you now."
            assert calls == []  # not before the sentence has played
            ws.send_text(json.dumps({"event": "playedStream", "name": "turn-2"}))
            time.sleep(1.0)
    return calls


def test_transfer_waits_for_the_sentence_then_asks_vobiz(monkeypatch):
    calls = _run_transfer(monkeypatch, (True, "HTTP 202"))
    assert calls == [("C1", SECRET)]
    assert TransferLive.prompts == []


def test_failed_transfer_is_explained_to_the_caller(monkeypatch):
    calls = _run_transfer(monkeypatch, (False, "HTTP 400"))
    assert calls == [("C1", SECRET)]
    assert TransferLive.prompts and "transfer failed" in TransferLive.prompts[0]


def test_transfer_route_returns_dial_xml_and_checks_the_secret():
    with TestClient(create_app(_transfer_cfg(), tts=FakeWarm(), live_factory=FakeLive)) as client:
        assert client.post(f"/transfer/{SECRET}").status_code == 403  # unsigned
        sig = {"X-Vobiz-Signature-V3": _sig("tok", f"https://h.example/transfer/{SECRET}", "9"),
               "X-Vobiz-Signature-V3-Nonce": "9"}
        body = client.post(f"/transfer/{SECRET}", headers=sig).text
        assert '<Dial callerId="+917965860851"><Number>+919876543210</Number></Dial>' in body
        assert client.post("/transfer/wrong", headers=sig).status_code == 403
    off = Config("g", "k", public_hostname="h.example", stream_secret=SECRET)
    with TestClient(create_app(off, tts=FakeWarm(), live_factory=FakeLive)) as client:
        assert client.post(f"/transfer/{SECRET}").status_code == 403  # no TRANSFER_NUMBER
