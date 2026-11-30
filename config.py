"""Everything read from the environment lives here, so tests can build a Config directly."""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_SYSTEM_PROMPT = (
    "You are a friendly phone assistant on a live call. Answer in one or two short spoken "
    "sentences. Never use markdown, lists, emojis or stage directions."
)


SORRY = {"hindi": "माफ़ कीजिए, कुछ गड़बड़ हो गई है। कृपया थोड़ी देर बाद फिर से कॉल कीजिए। धन्यवाद।"}
SORRY_DEFAULT = "Sorry, something went wrong on my side. Please call again in a moment. Goodbye."


def sorry_text(language: str) -> str:
    """What the caller hears when the agent's brain fails mid-call (spoken straight through Fish)."""
    return SORRY.get(language.strip().lower(), SORRY_DEFAULT)


def normalise_host(raw: str) -> str:
    """Accept `https://host/` but reject a path: it would be doubled into every URL we build."""
    host = raw.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
    if not host or "/" in host or " " in host:
        raise ValueError(f"PUBLIC_HOSTNAME must be a bare hostname, got {raw!r}")
    return host


@dataclass(frozen=True)
class Config:
    fish_api_key: str
    gemini_api_key: str
    public_hostname: str = "localhost"
    # Gemini Live hears the caller and writes the reply.
    live_model: str = "gemini-3.8-live"
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    greeting: str = "Hello, you're through to the Fish Audio voice agent on Vobiz. How can I help?"
    language: str = "English"  # spoken until the caller clearly speaks another language
    silence_ms: int = 200  # caller pause that ends the turn; raise to 300-500 if callers get cut off
    barge_in_ms: int = 300  # caller speech that stops the agent mid-reply; a cough is shorter
    # Fish Audio speaks the reply. Empty voice_id = the model's default voice.
    fish_url: str = "wss://api.fish.audio/v1/tts/live"
    tts_model: str = "drama-3"  # fastest Fish model to first audio (~0.18 s from Mumbai, 30 Nov 2026)
    # drama-3 picks a different voice for every reply when no voice is set, so one is pinned here
    # ("Girl hindi", English and Hindi). Any reference_id from fish.audio works.
    voice_id: str = "4d7609058bd34213b1378b29efbde1f1"
    tts_latency: str = "low"  # low | balanced | normal
    tts_min_chunk: int = 10  # Fish waits for this many characters before speaking (default 50)
    tts_flush_after: int = 12  # one flush after this many characters; 0 = never (see fish_tts.py)
    tts_speed: float = 1.2  # speaking rate sent to Fish as prosody.speed; 1.0 = the voice's own pace
    tts_sample_rate: int = 8000  # PCM rate requested from Fish; a multiple of 8000
    # Transport
    stream_secret: str = ""
    clear_ack_timeout_s: float = 0.5
    max_calls: int = 20
    # Conversation design
    guardrails: str = (
        "Only state facts you were given in this prompt or the caller told you. If you do not know, "
        "say so and offer to have a person follow up; never invent prices, times or policies. "
        "Repeat back any phone number, date or name the caller gives, and ask them to confirm it.")
    knowledge: str = ""  # facts the agent may use, e.g. opening hours
    silence_prompt_s: float = 10.0  # caller silent this long after the agent: ask once, then say goodbye
    reprompt: str = ""  # said once after the silence; empty = the model words it
    goodbye: str = ""  # said when the agent closes the call after silence or the time cap; empty = model
    timezone: str = ""  # IANA name; the prompt then carries today's date and time (containers run UTC)
    max_call_s: float = 900.0  # longest call; the agent then says goodbye and hangs up (0 = no cap)
    log_transcripts: bool = True  # caller and agent words in the log; false in production
    # Vobiz API credentials: with the token set, /answer and /hangup check Vobiz's signature
    transfer_number: str = ""  # E.164; when set the agent can hand the caller to this human
    from_number: str = ""  # a Vobiz number the account owns: caller ID shown on the transferred leg
    vobiz_auth_id: str = ""
    vobiz_auth_token: str = ""
    # Post-call outcome: JSON POSTed here when the call ends (empty = off)
    outcome_webhook_url: str = ""
    outcome_webhook_secret: str = ""
    bind_host: str = "127.0.0.1"
    http_port: int = 5050


def load() -> Config:
    def get(name: str, default: str = "") -> str:
        return (os.getenv(name) or default).strip()

    missing = [n for n in ("FISH_API_KEY", "GEMINI_API_KEY", "PUBLIC_HOSTNAME") if not get(n)]
    if missing:
        raise SystemExit(f"Set {', '.join(missing)} in .env (see .env.example).")
    try:
        host = normalise_host(get("PUBLIC_HOSTNAME"))
    except ValueError as e:
        raise SystemExit(str(e))
    secret = get("STREAM_SECRET")
    if secret and not (secret.isascii() and secret.isalnum()):
        raise SystemExit("STREAM_SECRET must be ASCII letters and digits (it is a URL path segment).")
    tn = get("TRANSFER_NUMBER")
    if tn and not (tn.startswith("+") and tn[1:].isdigit()):
        raise SystemExit("TRANSFER_NUMBER must be E.164, for example +919876543210.")
    if tn and not (get("VOBIZ_AUTH_ID") and get("VOBIZ_AUTH_TOKEN")):
        raise SystemExit("TRANSFER_NUMBER needs VOBIZ_AUTH_ID and VOBIZ_AUTH_TOKEN (the transfer is a Vobiz API call).")
    tz = get("TIMEZONE")
    if tz:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(tz)
        except Exception:
            raise SystemExit(f"TIMEZONE {tz!r} is not an IANA name such as Asia/Kolkata.")
    d = Config("", "")
    return Config(
        fish_api_key=get("FISH_API_KEY"),
        gemini_api_key=get("GEMINI_API_KEY"),
        public_hostname=host,
        live_model=get("LIVE_MODEL", d.live_model),
        system_prompt=get("SYSTEM_PROMPT", d.system_prompt),
        greeting=get("GREETING", d.greeting),
        language=get("LANGUAGE", d.language),
        silence_ms=int(get("SILENCE_MS", str(d.silence_ms))),
        barge_in_ms=int(get("BARGE_IN_MS", str(d.barge_in_ms))),
        fish_url=get("FISH_URL", d.fish_url),
        tts_model=get("FISH_MODEL", d.tts_model),
        voice_id=get("FISH_VOICE_ID", d.voice_id),
        tts_latency=get("FISH_LATENCY", d.tts_latency),
        tts_min_chunk=int(get("FISH_MIN_CHUNK", str(d.tts_min_chunk))),
        tts_flush_after=int(get("FISH_FLUSH_AFTER", str(d.tts_flush_after))),
        tts_sample_rate=int(get("FISH_SAMPLE_RATE", str(d.tts_sample_rate))),
        tts_speed=float(get("FISH_SPEED", str(d.tts_speed))),
        stream_secret=secret,
        clear_ack_timeout_s=float(get("CLEAR_ACK_TIMEOUT_S", str(d.clear_ack_timeout_s))),
        max_calls=int(get("MAX_CALLS", str(d.max_calls))),
        guardrails=get("GUARDRAILS", d.guardrails),
        knowledge=get("KNOWLEDGE", d.knowledge),
        silence_prompt_s=float(get("SILENCE_PROMPT_S", str(d.silence_prompt_s))),
        reprompt=get("REPROMPT"),
        goodbye=get("GOODBYE"),
        timezone=get("TIMEZONE"),
        max_call_s=float(get("MAX_CALL_S", str(d.max_call_s))),
        log_transcripts=get("LOG_TRANSCRIPTS", "true").lower() not in ("0", "false", "no", "off"),
        transfer_number=get("TRANSFER_NUMBER"),
        from_number=get("FROM_NUMBER"),
        vobiz_auth_id=get("VOBIZ_AUTH_ID"),
        vobiz_auth_token=get("VOBIZ_AUTH_TOKEN"),
        outcome_webhook_url=get("OUTCOME_WEBHOOK_URL"),
        outcome_webhook_secret=get("OUTCOME_WEBHOOK_SECRET"),
        bind_host=get("BIND_HOST", d.bind_host),
        http_port=int(get("PORT") or get("HTTP_PORT", str(d.http_port))),
    )
