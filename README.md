# Vobiz × Fish Audio Voice Agent

A real-time phone agent on a [Vobiz](https://vobiz.ai) number. **Gemini Live** hears the caller,
decides when they have finished and writes the reply; **[Fish Audio](https://fish.audio)** speaks
it. Callers can interrupt at any time; background noise does not cut the agent off.

Docs page source: [docs/page.body.html](docs/page.body.html) (build the preview with `python docs/build_page.py`) ·
Architecture: [docs/architecture.svg](docs/architecture.svg)

| | |
|---|---|
| Telephony | Vobiz bidirectional `<Stream>`, 8 kHz mu-law |
| Hearing + reply | Gemini Live, `gemini-3.8-live` |
| Voice | Fish Audio TTS, `drama-3` at 1.2x speed, a pinned voice (PCM 8 kHz, converted to mu-law) |
| Stack | Python 3.10+, FastAPI, WebSockets |

```
Caller -> Vobiz -> bridge (this app) -> Gemini Live (hears, writes reply text)
                        ^                      |
                        |<-- Fish Audio TTS <--+  words, as they arrive
```

## Features

- Reply streamed word by word to Fish Audio on a socket opened before the turn; one flush after 40
  characters so long replies start early.
- Barge-in from the caller's audio (adaptive noise floor, ~300 ms), `clearAudio` handshake; noise and
  half-answers are dropped, not spoken.
- Human transfer: with `TRANSFER_NUMBER` set, asking for a person makes the agent say so and Vobiz moves the call to that number.
- The agent ends the call itself: Gemini calls `end_call` after goodbye, the bridge hangs up once it played.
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
| `FISH_API_KEY`, `GEMINI_API_KEY` | required | Provider keys |
| `PUBLIC_HOSTNAME` | required | Public host Vobiz reaches, bare hostname |
| `STREAM_SECRET` | unset | Secret in the media socket path; **set before sharing the host** |
| `LIVE_MODEL` | `gemini-3.8-live` | Gemini Live model |
| `SYSTEM_PROMPT`, `GREETING`, `LANGUAGE` | short prompt, English | Persona, first words, default language |
| `GUARDRAILS`, `KNOWLEDGE` | no-invention rules, empty | Rules and facts the agent may use |
| `SILENCE_MS` | `200` | Caller pause that ends the turn; raise to 300-500 if callers get cut off |
| `BARGE_IN_MS` | `300` | Caller speech that interrupts the agent |
| `SILENCE_PROMPT_S` | `10` | Silence before "are you there?"; again before goodbye; `0` off |
| `TRANSFER_NUMBER` | unset | E.164 number of a human; the agent then transfers callers who ask for one (needs `VOBIZ_AUTH_ID`/`TOKEN`; `FROM_NUMBER` is the caller ID shown) |
| `REPROMPT`, `GOODBYE` | model words it | Exact words for "are you there?" and the closing goodbye |
| `TIMEZONE`, `MAX_CALL_S`, `LOG_TRANSCRIPTS` | unset, `900`, `true` | Date/time in the prompt; call cap in seconds (`0` off); words in the log |
| `VOBIZ_AUTH_ID`, `VOBIZ_AUTH_TOKEN`, `VOBIZ_NUMBER` | unset | Vobiz API; with the token set `/answer` and `/hangup` check `X-Vobiz-Signature-V3` |
| `OUTCOME_WEBHOOK_URL`, `OUTCOME_WEBHOOK_SECRET` | off | Post-call JSON, HMAC-SHA256 in `X-Signature` |
| `FISH_MODEL`, `FISH_VOICE_ID` | `drama-3`, a pinned voice | Fish model and `reference_id`; keep a voice set with `drama-3`, which otherwise picks a new voice per reply |
| `FISH_LATENCY`, `FISH_MIN_CHUNK` | `low`, `10` | Fish latency mode; characters buffered before speaking |
| `FISH_SPEED` | `1.2` | Speaking rate (`prosody.speed`); `1.0` is the voice's own pace |
| `FISH_FLUSH_AFTER` | `12` | One flush after this many characters (`0` off; can add a short pause) |
| `FISH_SAMPLE_RATE`, `FISH_URL` | `8000`, `wss://api.fish.audio/v1/tts/live` | PCM rate (multiple of 8000); endpoint |
| `HTTP_PORT`/`PORT`, `BIND_HOST`, `MAX_CALLS`, `CLEAR_ACK_TIMEOUT_S` | `5050`, `127.0.0.1`, `20`, `0.5` | Server |

Tuning: callers cut off mid-sentence → raise `SILENCE_MS`; noise stops the agent → raise `BARGE_IN_MS`;
callers cannot interrupt → lower it. Read the end-of-call log line (noise floor, threshold, peak) first.

## Models and measurements

**Defaults (2026-11-30):** `gemini-3.8-live` hears and replies; Fish `drama-3` speaks at 1.2x with a pinned
voice. On real calls the agent starts replying **about 1.0-1.3 s** after the caller stops (it was about 1.8 s
with the earlier `s2.1-pro` defaults). Gemini Live is now most of that.

Fish Audio, measured from a Mumbai server (asia-south1), median of 4, same sentence:

| Fish model | First audio | Sentence at 1.0x | at 1.2x |
|---|---|---|---|
| `drama-3` (default) | 0.17-0.20 s | 7.1 s | 5.3 s |
| `s1` (retires 2026-12-31) | 0.24-0.25 s | 5.3 s | 3.5 s |
| `s2.1-pro` | 0.29-0.31 s | 5.8 s | 4.8 s |
| `s2.1-pro-free` (no credit needed) | 0.36-0.37 s | 5.5 s | |

`drama-3` starts speaking first but talks slowly, hence `FISH_SPEED=1.2`. A fixed voice adds no delay.

Gemini Live, from the same server: `gemini-3.8-live` is the fastest Live model on our key (first text about
0.49 s for a typed turn; `gemini-3.1-flash-live-preview` 0.61-0.65 s; the 2.5 native-audio models above 2 s).
A pipeline of `gemini-3.5-transcribe-live` plus `gemini-3.5-flash-lite` measured about 1.6 s from Mumbai,
slower than Gemini Live doing both.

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
Fish (greeting, a turn, noise vs speech, dropped replies, hang-up, silence, webhook, wrong secret).
`python mock_vobiz.py` (with `app.py` running) talks to the agent with real models and no phone.

`app.py` HTTP/WebSocket entry · `bridge.py` one call · `gemini_live.py` Gemini session ·
`fish_tts.py` Fish client and warm socket pool · `audio.py` mu-law, PCM, barge-in detector ·
`call.py` outbound · `link_number.py` point a number at the agent · `config.py` env · `docs/` diagram and docs-page builder.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Hangs up at once | Answer XML needs `keepCallAlive="true"` and `audioTrack="inbound"` |
| Silent agent | Check Fish key and `FISH_MODEL`; read the log for a TTS error |
| Answers in another language | Noise became a foreign word: set `LANGUAGE`, tighten `SYSTEM_PROMPT` |
| Starts speaking late | Keep `FISH_MIN_CHUNK=10`; host near Vobiz; read the `first audio sent` line |
| Mid-sentence pause | Set `FISH_FLUSH_AFTER=0` |

## Costs and limits

Vobiz bills calls, Fish speech, Google Gemini Live (its own audio is generated and billed but not
played). The `/hangup` webhook only logs; with `VOBIZ_AUTH_TOKEN` set a bad signature is logged and `/answer` is refused (403).
If Gemini fails mid-call the caller hears an apology and the call ends instead of going silent.

[MIT](./LICENSE) © Vobiz
