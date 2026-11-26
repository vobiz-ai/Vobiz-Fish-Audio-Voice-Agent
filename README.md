# Vobiz × Fish Audio Voice Agent

A real-time phone agent on a [Vobiz](https://vobiz.ai) number. **Gemini Live** listens to the
caller, decides when they have finished and writes the reply; **[Fish Audio](https://fish.audio)**
speaks it. Callers can interrupt at any time, and background noise does not cut the agent off.

| | |
|---|---|
| Telephony | Vobiz bidirectional `<Stream>`, 8 kHz mu-law |
| Hearing + reply | Gemini Live, `gemini-3.8-live` |
| Voice | Fish Audio TTS, `s2.1-pro` (PCM 8 kHz, converted to mu-law) |
| Languages | Whatever the caller speaks; tested in English and Hindi |
| Stack | Python 3.10+, FastAPI, WebSockets |

---

Docs page preview: [fish-audio-vobiz-integration-docs-preview.html](fish-audio-vobiz-integration-docs-preview.html) · Architecture: [docs/architecture.svg](docs/architecture.svg)

## Contents

- [How it works](#how-it-works)
- [Features](#features)
- [Quick start](#quick-start)
- [Making calls](#making-calls)
- [Configuration](#configuration)
- [Testing](#testing)
- [Project structure](#project-structure)
- [How interruptions and noise are handled](#how-interruptions-and-noise-are-handled)
- [Troubleshooting](#troubleshooting)
- [Costs and limits](#costs-and-limits)

---

## How it works

```mermaid
flowchart LR
    caller(["📞 Caller"])
    vobiz["Vobiz<br/>phone call + media stream"]
    bridge["Bridge<br/>(this app)"]
    gemini["Gemini Live<br/>hears · ends turn · writes reply"]
    fish["Fish Audio TTS<br/>speaks the reply"]

    caller <-->|PSTN| vobiz
    vobiz -->|"caller audio<br/>mu-law 8 kHz"| bridge
    bridge -->|"PCM 16 kHz"| gemini
    gemini -->|"reply transcript,<br/>word by word"| bridge
    bridge -->|"words"| fish
    fish -->|"PCM 8 kHz"| bridge
    bridge -->|"playAudio<br/>20 ms frames"| vobiz

    classDef ext fill:#f6f8fa,stroke:#57606a,color:#24292f
    classDef app fill:#ddf4ff,stroke:#0969da,color:#0a3069
    classDef ai fill:#f1e8ff,stroke:#8250df,color:#3b1d78
    class caller,vobiz ext
    class bridge app
    class gemini,fish ai
```

One Gemini Live connection does the work of three services: speech-to-text, end-of-turn detection
and the language model. Live models answer only in audio, so the bridge asks Gemini for a
**transcript** of its reply, streams that transcript to Fish Audio word by word, and discards
Gemini's own audio.

**One turn, step by step:**

```mermaid
sequenceDiagram
    autonumber
    participant C as Caller
    participant V as Vobiz
    participant B as Bridge
    participant G as Gemini Live
    participant T as Fish Audio TTS

    Note over B,T: A Fish Audio socket is already open and ready
    C->>V: speaks
    V->>B: media frames (mu-law 8 kHz)
    B->>G: PCM 16 kHz, continuously
    Note over G: caller pauses 500 ms → turn ends
    G-->>B: reply transcript (streams ~3.5× faster than speech)
    B->>T: whole words, as they arrive
    T-->>B: audio (mu-law 8 kHz)
    B->>V: playAudio, 20 ms frames
    V->>C: agent speaks
    G-->>B: generation_complete
    B->>T: end_of_stream
    B->>V: checkpoint
```

---

## Features

- **Natural interruptions**: the caller can talk over the agent; it stops within ~0.5 s.
- **Noise-tolerant**: coughs, taps and stray background words do not interrupt or derail it.
- **No half answers**: waits for callers who pause mid-sentence, and never speaks a half-written
  reply.
- **Multilingual**: answers in the caller's language (default set by `LANGUAGE`); Hindi tested.
- **Instant greeting** from a pre-opened Fish Audio socket.
- **Per-turn latency, playback-gap and line-level logs** for tuning.
- **Vobiz simulator** to test with real models and no phone.
- **Secured media socket**: a secret in the WebSocket path, checked before the socket is accepted.

---

## Quick start

**You need:** Python 3.10+, a [Fish Audio](https://fish.audio/app/api-keys) API key, a
[Gemini](https://aistudio.google.com/apikey) API key, and a Vobiz account with a phone number.

```bash
git clone https://github.com/vobiz-ai/Vobiz-Fish-Audio-Voice-Agent.git
cd Vobiz-Fish-Audio-Voice-Agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env`:

```bash
FISH_API_KEY=your_fish_audio_key
GEMINI_API_KEY=your_gemini_key
STREAM_SECRET=$(openssl rand -hex 16)   # paste the generated value
PUBLIC_HOSTNAME=                        # set in the next step
```

Vobiz must reach the app over the internet. For local development, start a tunnel and put its
hostname (no `https://`) in `PUBLIC_HOSTNAME`:

```bash
cloudflared tunnel --url http://127.0.0.1:5050
```

Run the agent:

```bash
python app.py
```

`GET /health` shows the models and settings in use.

---

## Making calls

### Inbound

1. In the [Vobiz console](https://console.vobiz.ai), create a **Voice Application**:
   - Answer URL: `https://PUBLIC_HOSTNAME/answer` (POST)
   - Hangup URL: `https://PUBLIC_HOSTNAME/hangup` (POST)
2. Attach your Vobiz number to the application.
3. Call the number.

### Outbound

Add `VOBIZ_AUTH_ID`, `VOBIZ_AUTH_TOKEN` and `FROM_NUMBER` (a number your account owns) to `.env`:

```bash
python call.py --to +91XXXXXXXXXX
python call.py --dry-run          # print the request without dialling
```

Outbound calls are billed and ring a real phone; call only numbers you may call.

---

## Configuration

| Variable | Default | Description |
|---|---|---|
| `FISH_API_KEY` | required | Fish Audio text-to-speech |
| `GEMINI_API_KEY` | required | Gemini Live |
| `PUBLIC_HOSTNAME` | required | Public host Vobiz reaches, bare hostname |
| `STREAM_SECRET` | unset | Secret in the media socket path; **set it before sharing the hostname** |
| `LIVE_MODEL` | `gemini-3.8-live` | Gemini Live model |
| `LANGUAGE` | `English` | Language spoken until the caller clearly switches |
| `SYSTEM_PROMPT` | short phone prompt | Agent instructions |
| `GREETING` | English greeting | First thing the caller hears |
| `SILENCE_MS` | `500` | Caller pause that ends the turn |
| `BARGE_IN_MS` | `300` | Caller speech that interrupts the agent |
| `FISH_MODEL` | `s2.1-pro` | Fish TTS model (`s2.1-pro-free` needs no credit; `s1` retires 2026-12-31) |
| `FISH_VOICE_ID` | empty (default voice) | Fish `reference_id`, from the voice library |
| `FISH_URL` | `wss://api.fish.audio/v1/tts/live` | Fish endpoint |
| `FISH_LATENCY` | `balanced` | `low`, `balanced` or `normal` (quality) |
| `FISH_MIN_CHUNK` | `10` | Characters Fish buffers before it starts speaking (Fish default 50 added ~400 ms) |
| `FISH_FLUSH_AFTER` | `40` | One flush after this many characters, so a long reply starts speaking before its last word arrives (0 = off; flushing can add a short pause) |
| `FISH_SAMPLE_RATE` | `8000` | PCM rate requested from Fish; a multiple of 8000 |
| `HTTP_PORT` / `PORT` | `5050` | Server port (`PORT` wins, for hosting platforms) |
| `BIND_HOST` | `127.0.0.1` | Bind address |
| `MAX_CALLS` | `20` | Concurrent calls; extra calls are refused |
| `CLEAR_ACK_TIMEOUT_S` | `0.5` | Wait for Vobiz to confirm a flush before playing again |

**Tuning:** if callers are cut off mid-sentence, raise `SILENCE_MS`. If noise still interrupts
the agent, raise `BARGE_IN_MS`. If callers cannot interrupt, lower it. Check the end-of-call log
line (noise floor, threshold, peak) first.

---

## Testing

```bash
pip install -r requirements-dev.txt
python -m pytest                 # 10 tests, no network or keys
```

The tests run whole calls against a fake Vobiz, a fake Gemini and a fake Fish Audio: greeting, a
full turn, noise not interrupting, speech interrupting, and a dropped reply to noise.

**Simulated call, with real models and no phone:**

```bash
python app.py                    # terminal 1
python mock_vobiz.py             # terminal 2
python mock_vobiz.py --say "Do you deliver on Sundays?" --turns 2
```

`mock_vobiz.py` plays the Vobiz side: it speaks a question as real-time audio, prints how long
the first reply audio took, and saves each agent turn to `out/turn-N.wav`.

---

## Project structure

```
app.py            HTTP + WebSocket routes: /answer, /media/{secret}, /hangup, /health
bridge.py         One call: caller audio, barge-in, playback, per-turn logs
gemini_live.py    The Gemini Live session (audio in, reply transcript out)
fish_tts.py       Fish Audio TTS client (MessagePack) and the pre-opened socket pool
audio.py          mu-law decoding, 8→16 kHz upsampling, 20 ms framing, speech detector
config.py         Settings from the environment
call.py           Place an outbound test call
mock_vobiz.py     Vobiz simulator for tests without a phone
tests/            Unit and whole-call tests with fakes
```

**Routes**

| Method | Path | Purpose |
|---|---|---|
| GET/POST | `/answer` | Returns the `<Stream>` XML for the call |
| WS | `/media/{secret}` | Bidirectional call audio |
| POST | `/hangup` | Call-ended webhook (logged) |
| GET | `/health` | Models and settings in use, active calls |

---

## How interruptions and noise are handled

Phone lines are noisy, and each shortcut below failed on real calls before this design:

| Situation | What the bridge does |
|---|---|
| Caller talks over the agent | It measures the caller's audio against the line's adaptive noise floor. After ~300 ms of real speech it stops playback, sends `clearAudio`, and waits for Vobiz to confirm the flush before playing anything new |
| Cough, tap, "hmm" | Too short to count as speech; the agent keeps talking |
| Gemini answers background noise while the agent is talking | That reply is dropped |
| Gemini flags an interruption on its own | Not trusted alone; it fired on line noise during testing |
| Caller pauses mid-sentence | The 500 ms end-of-turn pause waits; if Gemini answers early and the caller keeps talking, the half-written reply is discarded, not spoken |
| A noise is transcribed as a foreign word | The prompt keeps the default language and ignores stray words |

At the end of each call the log prints the number of interruptions and the line's noise floor,
threshold and peak level, for tuning `BARGE_IN_MS`.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Call hangs up immediately | The answer XML needs `keepCallAlive="true"` and `audioTrack="inbound"` (already set in `/answer`) |
| Inbound call is not answered | Attach the number to the Voice Application, and check the Answer URL points to this app |
| WebSocket refused with 1008 | `STREAM_SECRET` changed after Vobiz fetched `/answer`; restart and call again |
| Startup exits naming a variable | Set it in `.env` |
| Agent cuts the caller off | Raise `SILENCE_MS` |
| Noise interrupts the agent | Raise `BARGE_IN_MS` |
| Caller cannot interrupt | Lower `BARGE_IN_MS`; check the end-of-call level log |
| Silence in the middle of a sentence | Check the `playback gaps` log line and the network to Fish Audio |
| Outbound call returns 401 / 402 | 401: Vobiz credentials. 402: balance. "from number not owned": use a number on this account |

---

## Models chosen (measured 2026-11-26)

Listed from the keys' own model lists, not from docs. One run set each, from a dev machine.

| Job | Model | Measured | Why |
|---|---|---|---|
| Hears + writes (Gemini Live) | `gemini-3.8-live` | audio end -> first reply text 1050-1074 ms | Fastest Live model the key can use |
| | `gemini-3.1-flash-live-preview` | 1131-1218 ms | Older, slower |
| | `gemini-2.5-flash-native-audio-latest` | 2288-2518 ms | Much slower |
| | `gemini-3.8-live-extended-thinking` | not usable as is (needs a thinking level) | Thinking adds latency by design |
| | `genie-4` | quota error on this key | Not tested |
| Speaks (Fish Audio) | `s2.1-pro` (**used**) | first audio 313-344 ms | Latest; Fish recommends it for production |
| | `s2-pro` | 312 ms | Previous generation |
| | `drama-3` | 203-234 ms | Faster, but Fish does not document it for phone agents; quality not judged |

`s1` is deprecated and retires 2026-12-31. Re-run this check when either provider ships a new model.

## Status

Streaming bridge, playbook pattern B (a realtime model hears and writes, Fish Audio speaks). Unit and flow tests pass.

Fish TTS measured alone on 2026-11-26 (one run each, from a dev machine, 20-word text sent at once):

| Model | Rate | Connect | Text → first audio |
|---|---|---|---|
| `s2.1-pro` | 8 kHz PCM | 547 ms | 344 ms |
| `s2.1-pro` | 16 kHz PCM | 593 ms | 438 ms |
| `s2.1-pro-free` | 8 kHz PCM | 1344 ms | 922 ms |

8 kHz PCM is accepted on the WebSocket, so no resampling is needed. First real call (2026-11-26, 10 turns, English + Hindi, `min_chunk_length` at Fish default 50):
caller stops -> first audio 1.4-2.0 s, median 1.73 s, with Fish taking 0.6-1.2 s after the first
text. Setting `min_chunk_length=10` cut Fish's first audio from ~900 ms to ~510 ms in isolation;
re-measure on a call. Hindi was understood and answered in Devanagari. Noise transcripts were
dropped and did not derail the call.

Inbound and outbound both work. The agent hangs up by itself: Gemini calls an `end_call` tool after
its goodbye, and the bridge sends the stream `stop` once the goodbye has played (about 4 s after the
goodbye starts). An `end_call` that arrives with a dropped (noise) reply is ignored.

**Not yet done:** the 30-turn
latency table, the 17-step real-call test script, Hindi/Hinglish, idle timeout and flush behaviour.

## Costs and limits

- Calls are billed by Vobiz; speech by Fish Audio; Gemini Live by Google.
- **Gemini's own audio is generated and billed but not played**: only its transcript goes to
  Fish Audio. That is the price of using a Live model for hearing and replying.
- Fish returns PCM16, so the bridge converts to mu-law itself (`audio.PcmToUlaw`). Fish's WebSocket
  docs do not list 8 kHz PCM, mu-law, idle timeouts, Hindi or flush behaviour: **measure these
  before sharing** (see Status). Host the app near Vobiz (Mumbai) and `dig api.fish.audio` for
  its region.
- The webhooks only log. Add Vobiz signature verification (`X-Vobiz-Signature-V3`) before acting
  on them.

---

## License

[MIT](./LICENSE) © Vobiz
