# Real-call test script (runbook step 6), for the Fish Audio agent over Vobiz SIP

Five calls, to +917965860851 (inbound) or `python sip_call.py --to +91...` (outbound). After each call
run `python tools/sip_latency.py SESSION_ID` and read the Fish session and the Vobiz call record.
Mark pass/fail per line.

| Call | Where | Lines to run | Pass |
|---|---|---|---|
| **1 Inbound, quiet room** | handset | **1** answer and wait; **2** talk over the greeting; **3** ask three normal questions; **4** long question with a pause mid-sentence | greeting within ~1 s; it stops when you talk; each answer under ~1.5 s, 1-2 sentences; waits for the end of your sentence |
| **2 Outbound, quiet room** | handset | **5** cough, tap the phone, say "hmm" during a long answer; **6** "wait, stop, I have a different question"; **7** mumble something unclear | keeps talking; stops within ~0.5 s and answers the new question; asks you to repeat, does not guess |
| **3 Inbound, languages** | handset | **8** a full sentence in Hindi, then in Hinglish; **10** give a phone number, a date and a name | answers in that language, correct script; repeats the three details back correctly |
| **4 Inbound, speakerphone + noise** | speakerphone, TV or traffic on | **9** ask a question over the noise; **17** speakerphone | understands, no language jump; no self-interruptions (echo) |
| **5 Inbound, tools and ending** | handset | **11** something needing a lookup (if configured); **12** out of scope; **13** ask for a human; **14** stay silent 10 s; **15** say goodbye | filler during a lookup; says it does not know, offers a person; transfers (if built); re-prompts once then closes; summarises, says goodbye, hangs up |

Then **16**: no gaps or unexplained cut-offs in the recordings; the post-call summary exists. The agent's
own latency: median under 1.5 s, worst under 2.5 s over 30+ turns.

## Results (fill in)

| Call | Date | Session | Vobiz MOS / loss | Median ms | Lines failed | Notes |
|---|---|---|---|---|---|---|
| 1 | 2026-11-26 | sess_92746e71... (60 s, inbound) | 4.5 / 4.78% | 1600 (worst 2580, 5 replies) | none reported (lines 1-4 judged by the caller, not measured) | Caller: talking over the greeting stopped it; it waited through a mid-sentence pause. 4 replies to a bakery-name request, agent said goodbye and hung up. Greeting timing not measured. Choppy audio not yet asked. |
| 2 | 2026-11-26 | b2c3e02d... (61 s, outbound) | 4.5 / 7.37% | 1340 (worst 2240, 8 replies) | none reported (lines 5-7 judged by the caller, not measured) | Caller: kept talking through the cough/tap and asked to repeat the mumble. Agent stopped mid-sentence when the caller spoke, answered "I don't know" instead of guessing about buying a number, said "I'll wait" twice, hung up after bye. An extra outbound call (f5f9742c..., user_hangup) included a Hinglish phrase it understood as "speak with a person". Interruption speed not measured. |
| 3 | 2026-11-26 | sess_a52b79cd... (72 s, inbound) | 4.5 / 4.14% | 1040 (worst 1220, 6 replies) | line 8 (replied in English to Hindi) | Hindi heard correctly in Devanagari, but both replies were English because the agent's speaking language was `en`. Line 10 passed: phone number, date and name read back correctly (916398914102, 26 Nov 2026, Tanishka). Agent switched to `hi` + a follow-the-caller prompt (published v2); Hindi/Hinglish needs a re-test. |
| 3b (re-test) | 2026-11-26 | sess_48af97cb... (40 s, inbound) | 4.5 / 6.77% | about 2180 (worst 2200, only 3 replies) | none on line 8 | After the language fix the agent answered every Hindi turn in Devanagari, followed a correction ("not the long i, the long o") and gave correct example words. English and Hinglish replies not re-tested. Latency was higher than the English calls; 3 replies is too few to say whether Hindi is slower. |
| 4 | 2026-11-26 | sess_61ec5257... (32 s, inbound, speakerphone) | 4.5 / 9.1% | about 2160 (worst 2700, 4 replies) | not judged | Only "am I audible" questions, so noise handling and echo were barely exercised; agent answered in English (language fix did not break English), no self-interruption visible in the transcript, hung up after bye. Latency higher than Call 3 (v1 agent, English): possible effect of the Hindi setting in v2, A/B pending. |
| 3c (A/B, agent v3: speaking language `en` + follow-the-caller prompt) | 2026-11-26 | sess_62afb0fc... (58 s, inbound) | 4.5 / 4.49% | 1360 (worst 1680, 4 replies) | line 8 again: answered Hinglish and Hindi in English | The prompt alone did not make the agent answer in Hindi; `speaking_language` decides the reply language. Latency was lower than v2 (about 2.1 s), but the replies were short English ones, so language and reply length are mixed in. Caller hung up without saying bye. |
| 5 | 2026-11-26 | sess_8543cd76... (47 s, inbound, agent v3) | 4.5 / 5.32% | 1520 (worst 2800, 4 replies) | line 13 (no transfer built); lines 11 and 14 not exercised | Line 12 passed: asked who won the cricket World Cup, it said it did not know and offered a person, no invention. Line 13: asked for a human, it said it cannot connect from this call (transfer is not configured). Line 14: the caller did not stay silent, so the silence re-prompt was not tested. Line 11: no lookup tool configured. Line 15 passed: said goodbye and hung up itself. |

## Latency summary (from the recordings, `tools/sip_latency.py`, 2026-11-26)

41 agent replies over 9 calls: **median 1340 ms, 90th percentile 2180 ms, worst 2800 ms**.
English-speaking agent (v1, v3): 34 replies, median 1100 ms, 90th percentile 2160 ms.
Hindi-speaking agent (v2): 7 replies, median 2160 ms, worst 2700 ms.
Targets: median under 1500 ms (met), worst under 2500 ms (not met: 2800 ms). These are estimates from audio
energy on a shared two-track recording, not Fish's own timings, and the Hindi sample is small.

## Line 14 re-test: silence (2026-11-26, session sess_d3628057..., 65 s, agent v3)

**Failed.** After the greeting and one reply the caller stayed silent for about 40 seconds (from 22:10 to 22:50
in the session log) and the agent said nothing: no "are you still there?" and no hang-up. It only
spoke again when the caller said "Hello?". Fish's agent docs have no silence or idle setting; the only
related control is `conversation.max_duration_seconds` (60-3600, default 1800). A silent caller would hold
the line, and the billed session, for up to 30 minutes. Mitigation applied: the demo agent is capped at
300 s (published v4). The streaming build (Gemini bridge) does handle this: it asks after `SILENCE_PROMPT_S`
seconds, then says goodbye and hangs up. To report to Fish as a platform gap.

### Line 14 with the watchdog (session sess_621a5682..., 39 s, agent v4 + `sip_watchdog.py`)

**Passed (workaround).** The agent greeted, the caller said "hello", the agent replied at 08:25:28.8 UTC, and
the caller stayed silent. The watchdog logged "silent for 25 s: ended the call (HTTP 204)" and Fish closed the
session at 08:25:56, about 27 s after the last message (25 s threshold plus a 3 s poll). Fish records an
API-ended call as `end_reason: user_hangup`. The call is ended without a goodbye or "are you still there?".
