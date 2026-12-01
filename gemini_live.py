"""PIPELINE=gemini-live: Gemini Live as the ears and the brain, caller audio in, reply text out.
(The default pipeline is pipeline.py: Fish Audio STT, a Gemini text model, Fish Audio TTS.)

Live models answer in audio only, so the session asks for audio plus a transcript of it, uses the
transcript as the reply text for Fish Audio, and throws the audio away. This one connection replaces
a separate speech-to-text service, end-of-turn detection and a text model, and it starts writing
the reply about 300-500 ms after the caller stops talking.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import AsyncIterator

from google import genai
from google.genai import types

from config import Config


@dataclass
class Event:
    kind: str  # "caller" | "reply" | "interrupted" | "generation_complete" | "turn_complete" | "end_call" | "transfer"
    text: str = ""


def now_line(cfg: Config) -> str:
    """Today's date and time for the prompt, so the agent can answer 'what day is it'."""
    if not cfg.timezone:
        return ""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return f"Today is {datetime.now(ZoneInfo(cfg.timezone)):%A %d %B %Y, %H:%M} ({cfg.timezone}).\n"


def system_text(cfg: Config) -> str:
    """The instructions both pipelines give the model that writes the replies."""
    return (
        f"{cfg.system_prompt}\n\n"
        f"Speak {cfg.language}. Switch language only when the caller speaks a full sentence in "
        "another language, and then answer in that language.\n"
        "This is a phone line with background noise. Ignore stray sounds and isolated words that "
        "do not fit the conversation; never change language because of them. If you cannot make "
        "out what the caller said, ask them to repeat it.\n"
        f"{cfg.guardrails}\n"
        + now_line(cfg)
        + (f"Facts you may use: {cfg.knowledge}\n" if cfg.knowledge else "")
        + f"The call has started and you have already greeted the caller with: \"{cfg.greeting}\". "
        "Do not greet them again.\n"
        "When the conversation is finished or the caller says goodbye, say one short goodbye and "
        "then call end_call. Never call end_call before the goodbye, or while the caller still "
        "has a question."
        + ("\nIf the caller asks for a person, a human or an agent, say in one short sentence "
           "that you are connecting them, then call transfer_to_human. Do not call it otherwise."
           if cfg.transfer_number else ""))


def declarations(cfg: Config) -> list[types.FunctionDeclaration]:
    out = [types.FunctionDeclaration(
        name="end_call",
        description="Hang up the phone call. Call it right after you have said goodbye.")]
    if cfg.transfer_number:
        out.append(types.FunctionDeclaration(
            name="transfer_to_human",
            description="Connect the caller to a human. Call it right after you said you are connecting them."))
    return out


def live_config(cfg: Config) -> types.LiveConnectConfig:
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        tools=[types.Tool(function_declarations=declarations(cfg))],
        system_instruction=system_text(cfg),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                silence_duration_ms=cfg.silence_ms,
                prefix_padding_ms=40,
            )),
        context_window_compression=types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow()),
    )


class LiveSession:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.client = genai.Client(api_key=cfg.gemini_api_key, http_options={"api_version": "v1beta"})
        self._cm = None
        self.session = None

    async def connect(self) -> None:
        self._cm = self.client.aio.live.connect(model=self.cfg.live_model, config=live_config(self.cfg))
        self.session = await self._cm.__aenter__()

    async def send_audio(self, pcm16k: bytes) -> None:
        await self.session.send_realtime_input(
            audio=types.Blob(data=pcm16k, mime_type="audio/pcm;rate=16000"))

    async def send_text(self, text: str) -> None:
        """Give the model an instruction as if from the system, e.g. after the caller went quiet."""
        await self.session.send_realtime_input(text=text)

    async def events(self) -> AsyncIterator[Event]:
        # receive() stops at the end of each model turn, so loop over turns for the whole call.
        while True:
            async for msg in self.session.receive():
                if msg.tool_call:
                    calls = msg.tool_call.function_calls or []
                    await self.session.send_tool_response(function_responses=[
                        types.FunctionResponse(id=c.id, name=c.name, response={"result": "ok"})
                        for c in calls])
                    if any(c.name == "end_call" for c in calls):
                        yield Event("end_call")
                    if any(c.name == "transfer_to_human" for c in calls):
                        yield Event("transfer")
                sc = msg.server_content
                if sc is None:
                    continue
                if sc.input_transcription and sc.input_transcription.text:
                    yield Event("caller", sc.input_transcription.text)
                if sc.output_transcription and sc.output_transcription.text:
                    yield Event("reply", sc.output_transcription.text)
                if sc.interrupted:
                    yield Event("interrupted")
                # The reply text is complete here. turn_complete comes later: Gemini holds it
                # until its own (discarded) audio would have finished playing.
                if sc.generation_complete:
                    yield Event("generation_complete")
                if sc.turn_complete:
                    yield Event("turn_complete")

    async def close(self) -> None:
        if self._cm is not None:
            cm, self._cm = self._cm, None
            await cm.__aexit__(None, None, None)
