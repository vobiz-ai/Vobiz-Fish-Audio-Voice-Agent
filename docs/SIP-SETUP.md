# Fish Audio agent over a Vobiz SIP trunk (Part 1: SIP)

In this route Fish Audio's Voice Agents platform runs the agent (its own speech and language
models). Vobiz only carries the call over SIP. The Gemini bridge in this repo is **not** used.

Verified 2026-11-26 on a Vobiz sub-account with an India number. Secrets stay in `.env`.

## 1. Fish Audio: agent and imported number

1. Create and publish an agent (console **Agents**, or `POST /v1/agent/agents` then `POST .../publish`).
2. Import the Vobiz number: `POST /v1/agent/phone-numbers` with `provider: "sip"`, `phone_number`
   (E.164), `agent_id`, and `inbound_allowed_addresses` set to Vobiz's SIP signalling IPs
   (<https://www.vobiz.ai/docs/concepts/ip-whitelisting>). Vobiz does not answer digest challenges
   on origination, so source addresses are the inbound factor.
3. Outbound (optional): `PUT /v1/agent/phone-numbers/{id}/sip-config` with `termination_uri` = the
   Vobiz outbound trunk domain (`<id>.sip.vobiz.ai`, bare host), `termination_transport`, and the
   Vobiz SIP credential as `termination_auth_username` / `termination_auth_password`.

## 2. Vobiz: inbound trunk

1. Origination URI pointing at Fish, as a **bare host** `1pv316az391.sip.livekit.cloud:5060` (no `sip:`; transport TCP).
2. Inbound trunk with that URI as `primary_uri_uuid`; assign the number to it
   (`POST /Account/{auth_id}/numbers/%2B91…/assign` with `trunk_group_id`).
3. Call the number.

## 3. Vobiz: outbound trunk

1. SIP credential (username, password with a special character, 5-20 characters).
2. Outbound trunk with `credential_uuid`; copy its `trunk_domain` into Fish (step 1.3).
3. `python sip_call.py --to +91…` places the call from the Fish agent.

## Gotchas found

- **Create-origination-URI field names:** the live API stored an empty URI when sent the documented
  `sip_uri` / `name`; it stored it when sent `uri` / `description`. Check the saved `uri` after creating.
- **A `sip:` prefix in the origination URI made Vobiz refuse inbound calls with SIP 404** (call record: `sip-trunking`, `send_refuse`, no `terminated_to`). Use the bare `host:port` the console form takes. A `;transport=tcp` suffix on the origination URI was not accepted; the default transport was TCP.
- Fish's outbound traffic has no fixed IPs, so the Vobiz outbound trunk must use credentials, not an IP list.
- Cold transfer to a human needs the carrier to honour SIP REFER; warm transfer needs the termination set.
- Fish agents have no silence handling: a caller who goes quiet keeps the line open until `conversation.max_duration_seconds` (default 1800 s). The demo agent is capped at 300 s.
- **Silence workaround:** `python sip_watchdog.py` polls the agent's active sessions and ends any whose last
  message is older than `SILENCE_END_S` (default 25 s) with `POST /v1/agent/sessions/{id}/end`. It cannot make the
  agent say "are you still there?" first (no API to inject speech), so the call is simply ended.
- Not yet verified: TLS/SRTP, DTMF, transfer.

- A Fish agent converses in **one** configured language per session (`voice.speaking_language`). With `en` it
  understood Hindi but answered in English. Use `hi` plus a prompt that follows the caller's language.

- **Decision (2026-11-26):** the demo agent stays on `speaking_language: en` (published v3): about 1.4 s
  replies, but Hindi callers get English replies. `hi` (v2) answers in Hindi but measured about 2.1 s in
  two calls. A fair A/B (same script, 8+ turns per version) has not been run.

## Test results

**Outbound, 2026-11-26** (Fish agent -> Vobiz outbound trunk -> a mobile in India; one 51 s call):
connected and answered; the agent greeted, held a 5-turn conversation, declined to invent weather
data (guardrail), and hung up itself after goodbye (`end_reason: agent_hangup`). Vobiz call record:
PCMU (G.711), MOS 4.5, jitter 0, **packet loss 5.48%**, normal clearing, trunk = the outbound trunk.
Fish's session log has no per-turn latency, so caller-stops -> agent-speaks still has to be timed
from the recording (one audio track per speaker is available at `GET /v1/agent/sessions/{id}/recording`).

**Inbound, 2026-11-26** (mobile -> Vobiz number -> inbound trunk -> Fish agent; one 26 s call): after the
origination URI fix the call connected, the agent greeted and answered, and ended the call after "bye"
(Fish `agent_hangup`). Vobiz call record: `sip-trunking`, MOS 4.5, **packet loss 14.97%**, normal clearing.
Fish stored the session and a two-track recording.

Not yet tested: Hindi, speakerphone, noisy place, a longer call, DTMF, transfer, latency measurement.
