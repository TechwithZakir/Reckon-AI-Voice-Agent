# Telephony test record

Status: **not run.** Everything below is a plan to fill in. Nothing in this repository has been run against a LiveKit server, a SIP carrier or a real phone.

## What was checked offline (done)
- Python 3.12 is needed for `livekit-agents` (its dependency `numpy` has no Python 3.15 build yet). Use `.venv312`, created from `requirements.txt`.
- Every LiveKit name used by `agent/main.py`, `agent/dialer.py` and `tools/sip_setup.py` was checked against the installed packages (livekit-agents 1.9.0, livekit-api 1.2.3 and 2.0.1): request fields, service methods, `WebhookReceiver`, `session.input.set_audio_enabled`, `session.interrupt`, the `participant_attributes_changed` event, and the `data_received` packet fields.
- Fixed from that check: `AgentSession` no longer uses the deprecated `turn_detection` / `min_endpointing_delay` / `preemptive_generation` arguments (now `turn_handling`); the outbound greeting waits for `sip.callStatus == "active"`; the dialer dials with `wait_until_answered`, tries trunks in order, and tells the console when the call is answered or has failed; the unsigned webhook route was replaced by a signed `/webhooks/livekit`.
- `livekit.plugins.turn_detector` is deprecated in livekit-agents 1.9 in favour of `livekit.agents.inference.TurnDetector`, which uses LiveKit Cloud inference. It was **not** switched: that would add an external service. The plugin still works; revisit if it is removed.

## Setup (once, by a person)
1. LiveKit server with SIP enabled, a webhook URL of `https://<api host>/webhooks/livekit`, and the same API key and secret in `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` for the API process and the agent worker.
2. Carrier details in the `sip:` block of the tenant config, then `python -m tools.sip_setup` (dry run), then `--apply`. Copy the printed outbound trunk ids into `dialer.trunks` (a list per caller ID gives failover).
3. Fill `inbound.allowed_addresses` with the carrier's addresses before going live.
4. Start the worker: `python -m agent.main start` (it registers as `voice-agent`). Wire the speech vendor first (`agent/speech/`); the worker cannot start without it.

## Test calls (record the result of each)
| # | Test | How | Expected | Result |
|---|---|---|---|---|
| 1 | Inbound call | Call the test number from a mobile | Agent greets in Bangla, says it is an AI, recording notice | |
| 2 | Inbound status lookup | Ask for an order status, read the SMS code | Verified, status read out, call logged in the CRM | |
| 3 | Outbound AI call | Console Dialer, AI mode, to a test mobile | Phone rings; greeting starts only after you answer | |
| 4 | Outbound not answered | Do not pick up | Console ends as "No answer" within the ringing timeout (40 s) | |
| 5 | Failover | Make the first trunk fail (wrong address) | Second trunk dials; console shows connected | |
| 6 | Takeover | Take over from AI during a call, then hand back | Agent goes silent on takeover and resumes after hand-back | |
| 7 | Hold | Hold and resume | Audio paused and resumed | |
| 8 | Hang up from the phone | End the call on the mobile | Console moves to wrap-up (webhook) | |
| 9 | Forged webhook | `curl -X POST .../webhooks/livekit -d '{}'` | 401 | |
| 10 | Barge-in | Talk over the agent | It stops within about 400 ms | |

Record: date, who tested, LiveKit and package versions, carrier, and anything that differed from "Expected".

## Load test (30 concurrent calls)
Needs the real worker with a chosen speech vendor, so it cannot be run until the bake-off is done.
- LiveKit's CLI has an agent load test (`lk perf agent-load-test`; confirm the exact flags with `lk perf --help` for your version). Run it with 30 rooms against agent name `voice-agent` for at least 5 minutes.
- While it runs, record from the worker host: CPU %, memory (RSS) per job and in total, and the time from caller speech end to first agent audio (p50 and p95) from the worker's own metrics logs.
- Pass mark to agree with the owner before the run; the design budget is p95 first audio under 1.0 s with 30 calls active.

| Concurrent calls | CPU % | Memory (GB) | First audio p50 | First audio p95 | Errors |
|---|---|---|---|---|---|
| 10 | | | | | |
| 20 | | | | | |
| 30 | | | | | |
