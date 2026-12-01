"""PIPELINE=fish: Fish STT turn events -> Gemini text model -> the events bridge.py reads.
Fake STT and LLM, so it runs without the network or any key."""

import asyncio

import pytest

import config as config_module
from config import Config
from fish_stt import SttEvent, config_message, parse
from pipeline import FishPipeline


class FakeSTT:
    def __init__(self):
        self.sent, self.context, self.speaking = [], [], []

    async def connect(self, greeting=""):
        pass

    async def send_audio(self, pcm):
        self.sent.append(pcm)

    async def agent_speaking(self, on):
        self.speaking.append(on)

    async def add_context(self, role, text):
        self.context.append((role, text))

    async def close(self):
        pass


class FakeLLM:
    """Answers every prompt with 'Reply to <prompt>.'; optional tool call and failing models."""

    def __init__(self, delay=0.0, call=None, failing=(), delays=None):
        self.prompts, self.models = [], []
        self.delay, self.call, self.failing = delay, call, set(failing)
        self.delays = delays or {}

    async def warm(self):
        pass

    async def reply(self, contents, system, model_name):
        self.models.append(model_name)
        if model_name in self.failing:
            raise RuntimeError("503 overloaded")
        prompt = contents[-1].parts[0].text
        self.prompts.append(prompt)
        await asyncio.sleep(self.delays.get(model_name, self.delay))
        yield "text", f"[{model_name}] " if self.delays else "Reply to "
        yield "text", f"{prompt}."
        if self.call:
            yield "call", self.call


def make(**kw):
    cfg = Config("fish-key", "gemini-key", llm_models=("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"), llm_parallel=1)
    return FishPipeline(cfg, stt=FakeSTT(), llm=FakeLLM(**kw))


async def drain(p, wait=0.05):
    await asyncio.sleep(wait)
    out = []
    while not p.out.empty():
        item = p.out.get_nowait()
        out.append(item if isinstance(item, Exception) else (item.kind, item.text))
    return out


def committed(text, turn=0, user_turn=True):
    return SttEvent("committed", text=text, turn=turn, user_turn=user_turn)


async def test_eager_guess_is_reused_when_the_commit_matches():
    p = make(delay=0.01)
    await p.on_stt(SttEvent("eager", text="what are your hours", turn=0))
    assert await drain(p) == []  # held until the turn is committed
    await p.on_stt(committed("what are your hours"))
    events = await drain(p)
    assert events == [("caller", "what are your hours"), ("reply", "Reply to "),
                      ("reply", "what are your hours."), ("generation_complete", ""), ("turn_complete", "")]
    assert p.llm.prompts == ["what are your hours"]  # written once, on the guess
    assert [c.role for c in p.history] == ["user", "model"]
    await asyncio.sleep(0)
    assert p.stt.context == [("assistant", "Reply to what are your hours.")]


async def test_a_different_commit_throws_the_guess_away():
    p = make(delay=0.01)
    await p.on_stt(SttEvent("eager", text="what are", turn=0))
    await p.on_stt(committed("what are your hours"))
    events = await drain(p)
    assert ("reply", "what are.") not in events
    assert ("reply", "what are your hours.") in events
    assert p.llm.prompts[-1] == "what are your hours"


async def test_turn_resumed_cancels_the_guess():
    p = make(delay=0.05)
    await p.on_stt(SttEvent("eager", text="I want to", turn=0))
    await p.on_stt(SttEvent("resumed", turn=0))
    assert await drain(p, 0.1) == []
    assert p.gen is None


async def test_backchannel_and_empty_turns_are_ignored():
    p = make()
    await p.on_stt(committed("mm-hm", user_turn=False))
    await p.on_stt(committed(""))
    assert await drain(p) == []


async def test_end_call_tool_becomes_an_event():
    p = make(call="end_call")
    await p.on_stt(committed("bye"))
    kinds = [k for k, _ in await drain(p)]
    assert kinds == ["caller", "reply", "reply", "end_call", "generation_complete", "turn_complete"]


async def test_barge_in_cancels_the_reply_and_closes_its_turn():
    p = make(delay=0.2)
    await p.on_stt(committed("tell me everything"))
    await asyncio.sleep(0.01)
    p.cancel_reply()
    events = await drain(p, 0.3)
    assert events == [("caller", "tell me everything"), ("turn_complete", "")]


async def test_fallback_model_answers_when_the_first_fails():
    p = make(failing={"gemini-3.5-flash-lite"})
    await p.on_stt(committed("hello"))
    events = await drain(p)
    assert ("reply", "hello.") in events
    assert p.llm.models == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]


async def test_instruction_from_the_bridge_is_answered_without_caller_words():
    p = make()
    await p.send_text("The caller has been silent.")
    kinds = [k for k, _ in await drain(p)]
    assert "caller" not in kinds and kinds[-1] == "turn_complete"


async def test_unrecoverable_stt_error_ends_the_session():
    p = make()
    with pytest.raises(RuntimeError):
        await p.on_stt(SttEvent("error", text="invalid_config: bad", user_turn=False))


def test_parse_maps_fish_messages():
    ev = parse({"type": "committed", "text": " hi ", "turn_index": 2, "reason": "eot", "language_code": "en"})
    assert (ev.kind, ev.text, ev.turn, ev.user_turn, ev.language) == ("committed", "hi", 2, True, "en")
    assert parse({"type": "committed", "text": "ok", "user_turn": False}).user_turn is False
    assert parse({"type": "eager_end_of_turn", "text": "so", "turn_index": 1}).kind == "eager"
    assert parse({"type": "turn_resumed", "turn_index": 1}).kind == "resumed"
    assert parse({"type": "progress"}) is None


def test_config_message():
    cfg = Config("k", "g")
    msg = config_message(cfg, 16000, "Hello there")
    assert msg["audio"] == {"format": "pcm_s16le", "sample_rate": 16000, "channels": 1}
    assert msg["turn_detection"] == {"mode": "auto", "eager": True}
    assert msg["results"]["tag_audio_events"] is False
    assert msg["context"]["history"] == [{"role": "assistant", "text": "Hello there"}]
    assert msg["context"]["terms"] == ["Vobiz", "Fish Audio"]
    vad = config_message(Config("k", "g", stt_turn_mode="vad", stt_silence_ms=500, stt_terms=()), 8000, "")
    assert vad["turn_detection"] == {"mode": "vad", "eager": False, "silence_timeout_ms": 500}
    assert "context" not in vad


def test_defaults_lead_with_fish_on_both_ends(monkeypatch):
    for k in ("PIPELINE", "FISH_MODEL", "FISH_SPEED", "FISH_VOICE_ID"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("FISH_API_KEY", "k")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("PUBLIC_HOSTNAME", "agent.example.com")
    cfg = config_module.load()
    assert (cfg.pipeline, cfg.stt_model, cfg.tts_model, cfg.tts_speed) == ("fish", "transcribe-stream-1", "s3-pro", 1.0)
    assert cfg.voice_id  # a pinned voice by default
    monkeypatch.setenv("PIPELINE", "nope")
    with pytest.raises(SystemExit):
        config_module.load()


def make_early(**kw):
    cfg = Config("fish-key", "gemini-key", stt_speak_on_eager=True, llm_models=("gemini-3.5-flash-lite",), llm_parallel=1)
    return FishPipeline(cfg, stt=FakeSTT(), llm=FakeLLM(**kw))


async def test_speak_on_eager_releases_at_the_guess_and_ignores_a_matching_commit():
    p = make_early()
    await p.on_stt(SttEvent("eager", text="what are your hours", turn=0))
    events = await drain(p)
    assert events[0] == ("caller", "what are your hours") and ("reply", "what are your hours.") in events
    await p.on_stt(committed("what are your hours"))
    assert await drain(p) == []  # nothing twice
    assert p.llm.prompts == ["what are your hours"]


async def test_speak_on_eager_withdraws_when_the_caller_resumes():
    p = make_early(delay=0.2)
    await p.on_stt(SttEvent("eager", text="I want to", turn=0))
    await asyncio.sleep(0.01)
    await p.on_stt(SttEvent("resumed", turn=0))
    events = await drain(p, 0.3)
    assert ("retract", "") in events and events[-1] == ("turn_complete", "")
    await p.on_stt(committed("I want to book a table", turn=0))
    events = await drain(p, 0.3)
    assert ("reply", "I want to book a table.") in events


async def test_slow_main_model_is_hedged_with_the_fallback():
    cfg = Config("fish-key", "gemini-key", llm_hedge_ms=50, llm_parallel=1,
                 llm_models=("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"))
    p = FishPipeline(cfg, stt=FakeSTT(), llm=FakeLLM(delays={"gemini-3.5-flash-lite": 1.0, "gemini-3.1-flash-lite": 0.0}))
    await p.on_stt(committed("hello"))
    events = await drain(p, 0.3)
    assert ("reply", "[gemini-3.1-flash-lite] ") in events
    assert not any(t.startswith("[gemini-3.5") for _, t in events)
    assert events[-1] == ("turn_complete", "")


async def test_fast_main_model_never_asks_the_fallback():
    cfg = Config("fish-key", "gemini-key", llm_hedge_ms=200, llm_parallel=1,
                 llm_models=("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"))
    p = FishPipeline(cfg, stt=FakeSTT(), llm=FakeLLM())
    await p.on_stt(committed("hello"))
    await drain(p)
    assert p.llm.models == ["gemini-3.5-flash-lite"]


async def test_parallel_models_race_and_the_fastest_wins():
    cfg = Config("fish-key", "gemini-key", llm_parallel=3)
    p = FishPipeline(cfg, stt=FakeSTT(), llm=FakeLLM(delays={
        "gemini-3.1-flash-lite": 0.2, "gemini-3.5-flash-lite": 0.0, "gemini-3.5-flash": 0.3}))
    await p.on_stt(committed("hello"))
    events = await drain(p, 0.4)
    replies = [t for k, t in events if k == "reply"]
    assert replies[0] == "[gemini-3.5-flash-lite] " and len(replies) == 2  # one model's reply only
    assert sorted(p.llm.models) == sorted(cfg.llm_models)  # all three were asked at once


def test_llm_models_list_from_env(monkeypatch):
    monkeypatch.setenv("FISH_API_KEY", "k"); monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("PUBLIC_HOSTNAME", "a.example.com")
    monkeypatch.setenv("LLM_MODELS", "gemini-3.6-flash, gemini-3.1-flash-lite")
    monkeypatch.setenv("LLM_PARALLEL", "1")
    cfg = config_module.load()
    assert cfg.llm_models == ("gemini-3.6-flash", "gemini-3.1-flash-lite") and cfg.llm_parallel == 1
