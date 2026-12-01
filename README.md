# Vobiz × Fish Audio Voice Agent

A real-time phone agent on a [Vobiz](https://vobiz.ai) number, with **[Fish Audio](https://fish.audio)
on both ends of the voice layer**: Fish realtime speech-to-text hears the caller and decides when they
have finished, a Gemini text model writes the reply, and Fish S3 Pro speaks it. Callers can interrupt
at any time; background noise does not cut the agent off.

Docs page source: [docs/page.body.html](docs/page.body.html) (build the preview with `python docs/build_page.py`) ·
Architecture: [docs/architecture.svg](docs/architecture.svg)

| | |
|---|---|
| Telephony | Vobiz bidirectional `<Stream>`, 8 kHz mu-law |
| Hearing | Fish Audio realtime STT, `transcribe-stream-1`, smart turn detection |
| Reply | Gemini text models raced in parallel (`gemini-3.1-flash-lite`, `gemini-3.5-flash-lite`, `gemini-3.5-flash`) |
| Voice | Fish Audio TTS, `s3-pro`, a pinned voice (PCM 8 kHz, converted to mu-law) |
| Stack | Python 3.10+, FastAPI, WebSockets |

```
Caller -> Vobiz -> bridge (this app) -> Fish STT --turn text--> Gemini text model
                        ^                                            |
                        |<---------- Fish Audio TTS (S3 Pro) <-------+  words, as they arrive
```

`PIPELINE=gemini-live` switches to the earlier design, where Gemini Live hears the caller and writes
the reply and Fish only speaks.

## Features

- Fish STT's early end-of-turn guess starts the reply in the background; when the turn is committed
  with the same words the reply is already written. A `turn_resumed` or different text throws it away.
- Model racing: the first `LLM_PARALLEL` models in `LLM_MODELS` are asked at once and the first to
  start writing is used, so one slow Gemini model does not slow the call.
- While the agent talks the bridge tells Fish STT (`agent_speaking`), so a caller's "mm-hm" is a
  backchannel, not a new turn. `FISH_STT_TERMS` primes names such as "Vobiz".
- Reply streamed word by word to Fish Audio on a socket opened before the turn; one flush after 12
  characters so long replies start early.
- Barge-in from the caller's audio (adaptive noise floor, ~300 ms), `clearAudio` handshake; noise and
  half-answers are dropped, not spoken.
- Human transfer: with `TRANSFER_NUMBER` set, asking for a person makes the agent say so and Vobiz moves the call to that number.
- The agent ends the call itself: the model calls `end_call` after goodbye, the bridge hangs up once it played.
- Silence handling: asked once "are you there?", then goodbye and hang-up (`SILENCE_PROMPT_S`).
- Guardrails and facts in the prompt; a signed post-call outcome webhook (transcript, duration, who hung up).
- Per-turn latency logs; media socket secured by a secret in the URL path; Vobiz simulator for no-phone tests.

## Quick start

You need Python 3.10+, a [Fish Audio key](https://fish.audio/app/api-keys), a
[Gemini key](https://aistudio.google.com/apikey) and a Vobiz account with a number.

```bash
git clone https://github.com/vobiz-ai/Vobiz-Fish-Audio-Voice-Agent.git && cd Vobiz-Fish-Audio-Voice-Agent
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
cp .env.example .env    # set FISH_API_KEY, GEMINI_API_KEY, STREAM_SECRET (openssl rand -hex 16), PUBLIC_HOSTNAME
cloudflared tunnel --url http://127.0.0.1:5050   # development: put the host in PUBLIC_HOSTNAME
python app.py            # GET /health shows the models and settings in use
```

**Inbound:** `python link_number.py --number +91XXXXXXXXXX` creates the Voice Application and attaches the
number (`--detach` unlinks; rerun when `PUBLIC_HOSTNAME` changes). Or in the Vobiz console create a Voice Application with Answer URL
`https://PUBLIC_HOSTNAME/answer` and Hangup URL `/hangup` (both POST), attach your number, call it.
**Outbound:** set `VOBIZ_AUTH_ID`, `VOBIZ_AUTH_TOKEN`, `FROM_NUMBER`, then `python call.py --to +91XXXXXXXXXX`
(`--dry-run` prints the request). Calls are billed and ring a real phone.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `FISH_API_KEY`, `GEMINI_API_KEY` | required | Fish (STT and TTS) and Gemini (reply text) keys |
| `PUBLIC_HOSTNAME` | required | Public host Vobiz reaches, bare hostname |
| `STREAM_SECRET` | unset | Secret in the media socket path; **set before sharing the host** |
| `PIPELINE` | `fish` | `fish`: Fish STT + Gemini text + Fish TTS. `gemini-live`: Gemini Live + Fish TTS |
| `FISH_STT_MODEL`, `FISH_STT_TURN_MODE` | `transcribe-stream-1`, `auto` | Realtime STT model; `auto` judges meaning, `vad` ends on silence (`FISH_STT_SILENCE_MS`) |
| `FISH_STT_EAGER`, `FISH_STT_SPEAK_ON_EAGER` | `true`, `false` | Write the reply on Fish's early end-of-turn guess; also speak on it (measured no faster) |
| `FISH_STT_TERMS` | `Vobiz,Fish Audio` | Names and brands the recogniser should expect |
| `LLM_MODELS` | `gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-3.5-flash` | Reply models, in order |
| `LLM_PARALLEL`, `LLM_HEDGE_MS` | `3`, `700` | Models asked at once; delay before asking the next if none has answered |
| `LLM_THINKING`, `MAX_REPLY_TOKENS` | `off`, `150` | Fastest thinking setting each model accepts; reply length cap |
| `LIVE_MODEL`, `SILENCE_MS` | `gemini-3.8-live`, `200` | `PIPELINE=gemini-live` only: Live model and end-of-turn pause |
| `SYSTEM_PROMPT`, `GREETING`, `LANGUAGE` | short prompt, English | Persona, first words, default language |
| `GUARDRAILS`, `KNOWLEDGE` | no-invention rules, empty | Rules and facts the agent may use |
| `BARGE_IN_MS` | `300` | Caller speech that interrupts the agent |
| `SILENCE_PROMPT_S` | `10` | Silence before "are you there?"; again before goodbye; `0` off |
| `TRANSFER_NUMBER` | unset | E.164 number of a human; the agent then transfers callers who ask for one (needs `VOBIZ_AUTH_ID`/`TOKEN`; `FROM_NUMBER` is the caller ID shown) |
| `REPROMPT`, `GOODBYE` | model words it | Exact words for "are you there?" and the closing goodbye |
| `TIMEZONE`, `MAX_CALL_S`, `LOG_TRANSCRIPTS` | unset, `900`, `true` | Date/time in the prompt; call cap in seconds (`0` off); words in the log |
| `VOBIZ_AUTH_ID`, `VOBIZ_AUTH_TOKEN`, `VOBIZ_NUMBER` | unset | Vobiz API; with the token set `/answer` and `/hangup` check `X-Vobiz-Signature-V3` |
| `OUTCOME_WEBHOOK_URL`, `OUTCOME_WEBHOOK_SECRET` | off | Post-call JSON, HMAC-SHA256 in `X-Signature` |
| `FISH_MODEL`, `FISH_VOICE_ID` | `s3-pro`, a pinned voice | Fish TTS model and `reference_id`; the pinned voice keeps every reply in the same voice |
| `FISH_LATENCY`, `FISH_MIN_CHUNK` | `low`, `10` | Fish latency mode; characters buffered before speaking |
| `FISH_SPEED` | `1.0` | Speaking rate (`prosody.speed`); `1.0` is the voice's own pace |
| `FISH_FLUSH_AFTER` | `12` | One flush after this many characters (`0` off; can add a short pause) |
| `FISH_SAMPLE_RATE`, `FISH_URL` | `8000`, `wss://api.fish.audio/v1/tts/live` | PCM rate (multiple of 8000); endpoint |
| `HTTP_PORT`/`PORT`, `BIND_HOST`, `MAX_CALLS`, `CLEAR_ACK_TIMEOUT_S` | `5050`, `127.0.0.1`, `20`, `0.5` | Server |
| `FISH_AGENT_ID`, `FISH_SIP_PHONE_NUMBER_ID` | unset | SIP route: `sip_call.py` and `sip_watchdog.py` |
| `SILENCE_END_S`, `WATCHDOG_POLL_S` | `25`, `3` | SIP route: `sip_watchdog.py` ends a Fish agent call silent this long; how often it checks |

Tuning: noise stops the agent → raise `BARGE_IN_MS`; callers cannot interrupt → lower it. Read the
end-of-call log line (noise floor, threshold, peak) first. Slow replies → read the `answered first`
log line: it names the model that won and how long it took; reorder `LLM_MODELS` if one is always slow.

## Models and measurements

Measured on 1 December 2026 from a Google Cloud VM in Mumbai (`asia-south1`, `e2-small`), next to
Vobiz's India media.

**End to end (default settings).** The agent called a Vobiz Indian number answered by another voice
agent, so every turn was real speech over the phone network. Time is from the end of the caller's
speech, as heard by the bridge, to the first reply audio sent to Vobiz.

| Calls | Language | Turns | Caller stops → agent audio |
|---|---|---|---|
| 3 | English | 11 | median **1.46 s**, range 1.31-2.21 s |
| 1 | Hindi (with English words mixed in) | 2 | 1.45 s and 1.76 s |

Per turn that is roughly: Fish STT end-of-turn guess about 0.6 s after the caller stops, first words
from the fastest Gemini model about 0.5-0.6 s after that, Fish S3 Pro first audio about 0.15 s later.

**Fish TTS models** (same sentence, median of 4, `latency=low`):

| Model | First audio | Speaking time |
|---|---|---|
| `s3-pro` (default) | **0.15 s** | 5.5 s |
| `drama-3` | 0.20 s | 6.2 s |
| `s2-pro` | 0.24 s | 5.3 s |
| `s1` | 0.27 s | 6.5 s |
| `s2.1-pro` | 0.30 s | 4.9 s |
| `speech-1.5` | 0.30 s | 6.0 s |
| `speech-1.6` | 0.32 s | 5.6 s |
| `s2.1-pro-free` (no credit needed) | 0.40 s | 5.3 s |

**Fish STT turn detection** (`transcribe-stream-1` is Fish's only realtime model; a 2.9 s sentence, 3
runs each, time after the speech ends):

| Mode | Early guess | Committed |
|---|---|---|
| `auto`, eager (default) | 0.57 s | 1.22 s |
| `vad`, 300 ms | — | 0.63 s |
| `vad`, 500 ms | — | 0.84 s |

`auto` is the default: the reply is written from the 0.57 s guess, so it ends up about as fast as
`vad` 300 ms on calls, without cutting in when a caller pauses mid-sentence.

**Gemini text models**, first words, median of 6. Latency swings by the hour: `gemini-3.5-flash-lite`
measured 0.5 s at one point and 5 s an hour later, which is why the default races three models.

| Model | First words |
|---|---|
| Race of `gemini-3.1-flash-lite`, `gemini-3.5-flash-lite`, `gemini-3.5-flash` (default) | **0.57 s** median, 0.85 s worst |
| `gemini-3.5-flash` | 0.95-1.15 s |
| `gemini-3.6-flash` | 1.05 s |
| `gemini-3.1-flash-lite` | 0.58-1.08 s |
| `gemini-3.5-flash-lite` | 0.54-4.35 s |
| `gemini-3.7-flash`, `gemini-3.8-flash` | 2.3-2.6 s |
| `gemini-4-hydrogen`, `gemini-4-carbon`, `gemini-4-argon` | 2.3-5.6 s |

The earlier `PIPELINE=gemini-live` design measured about 1.0-1.3 s end to end on 30 November.

## SIP route (Fish's own agent platform)

A second way in: Fish Audio's Voice Agents platform answers calls from a Vobiz SIP trunk, no bridge
needed. Setup and gotchas: [docs/SIP-SETUP.md](docs/SIP-SETUP.md); test script and results:
[docs/SIP-TEST-SCRIPT.md](docs/SIP-TEST-SCRIPT.md). Both directions work. Over 41 replies, caller stops
to agent speaks was median 1.34 s, 90th percentile 2.18 s, worst 2.8 s; Hindi mode was slower (7 replies,
median 2.16 s) and a Fish agent converses in one configured language. Packet loss on the Vobiz leg was
4-15%; transfer and the silence re-prompt are not verified there.

## Deploy (Google Cloud, Mumbai)

`gcloud auth login`, then `PROJECT=<project> bash deploy/gcp-deploy.sh`. It creates a static IP and a small
VM in `asia-south1`, installs Docker, copies the source and your `.env` (never committed), and runs the
app behind Caddy with automatic HTTPS on `<ip>.sslip.io`. Then point the Vobiz application's Answer/Hangup
URLs at that host. Update later by re-running the script.

## Testing and layout

`pip install -r requirements-dev.txt && pytest` runs whole calls against a fake Vobiz, Gemini and
Fish (greeting, a turn, noise vs speech, dropped replies, hang-up, silence, webhook, wrong secret),
and the Fish STT pipeline against a fake STT and LLM (eager guess reused or withdrawn, backchannels,
model racing and fallback).
`python mock_vobiz.py` (with `app.py` running) talks to the agent with real models and no phone.

`app.py` HTTP/WebSocket entry · `bridge.py` one call · `pipeline.py` Fish STT + Gemini text pipeline ·
`fish_stt.py` Fish realtime STT client · `gemini_live.py` Gemini Live pipeline and the shared prompt ·
`fish_tts.py` Fish client and warm socket pool · `audio.py` mu-law, PCM, barge-in detector ·
`call.py` outbound · `link_number.py` point a number at the agent · `config.py` env · `docs/` diagram and docs-page builder.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Hangs up at once | Answer XML needs `keepCallAlive="true"` and `audioTrack="inbound"` |
| Silent agent | Check Fish key and `FISH_MODEL`; read the log for a TTS error |
| Answers in another language | Noise became a foreign word: set `LANGUAGE`, tighten `SYSTEM_PROMPT` |
| Slow replies | Read the `answered first` log line; a model having a slow hour is outraced, but reorder `LLM_MODELS` if one always loses |
| A name is misheard | Add it to `FISH_STT_TERMS` |
| Starts speaking late | Keep `FISH_MIN_CHUNK=10`; host near Vobiz; read the `first audio sent` line |
| Mid-sentence pause | Set `FISH_FLUSH_AFTER=0` |

## Costs and limits

Vobiz bills calls; Fish bills speech-to-text ($0.36 per session hour for `transcribe-stream-1`) and
speech; Google bills the reply text. Racing three models means up to three short requests per turn
(the losers are cancelled once one starts writing); `LLM_PARALLEL=1` asks one at a time. With
`PIPELINE=gemini-live`, Gemini Live's own audio is generated and billed but not played. The `/hangup`
webhook only logs; with `VOBIZ_AUTH_TOKEN` set a bad signature is logged and `/answer` is refused (403).
If speech-to-text or every reply model fails mid-call, the caller hears an apology and the call ends
instead of going silent.

[MIT](./LICENSE) © Vobiz
