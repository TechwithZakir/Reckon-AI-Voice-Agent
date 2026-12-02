# Where the project stands (2026-11-30)

The sections after this one are the original plan, kept as written. This table says what became of each phase. Tests: 563 Python tests pass (1 skipped) with Postgres, plus three browser suites. Nothing has run against a real call, carrier, speech vendor, Salesforce org, Frappe site or identity provider.

| Phase | State |
|---|---|
| 1 Console wired to the API | **Done, with no sample data left (2026-11-29).** Every page reads the API: Dashboard, Live calls (agent writes `live_calls`), Calls, Review queue, Analytics, Dialer, Try the agent, Ask AI, Customers, Orders, Cases, Appointments, Knowledge base, Agent settings (versioned, applied to new calls), Numbers and routing, Integrations (encrypted API keys with connection tests), Users and access, Sync, Audit log. Demo data exists only behind `start-demo.ps1`. |
| 2 Postgres | Done: schema, built-in CRM adapter, admin data source, retry queue, call store, tested on a real Postgres. |
| 3 Agent quality | Built: knowledge-base search, SMS adapter, transcripts, sentiment and intent, scenario tests, speech bake-off tool, **text conversation with the real prompt and tools** (`python -m agent.chat`, console page "Try the agent"), speech factories for Google, Azure, Deepgram, OpenAI and ElevenLabs plus Bangla number spelling before the voice. **Open: choosing the speech vendor** (needs recordings and keys), fluency measurements. |
| 4 Telephony | Code and request shapes checked against livekit-agents 1.9 and livekit-api; signed webhook, failover dialing, SIP setup script. **Open: every real call and the load test** (`docs/telephony-test.md`). |
| 5 Security and operations | Done in code: **per-person accounts (username, scrypt-hashed password, role, sessions, lockout, first-run administrator setup)**, OIDC verification, console sign-in, audit log, metrics and alerts, retention, kill switch, verification-code limits. **Open: an identity provider to point it at.** |
| 6 CRM alignment | **Parked by the owner (2026-11-29): Frappe and Salesforce come later.** The code, checks and settings exist and are off by default (`sync.enabled: false`, `crm.adapter: memory` or `builtin_pg`); nothing else depends on them. |
| Beyond the plan | Reckon branding, Bangla/English on-off, icon Integrations with a side pane, paged lists, call recording, cost and satisfaction, phone-line management, Docker files, standalone CRM pages, sync to Frappe and Salesforce, sync status page, whole-project review (`docs/REVIEW.md`), pinned dependencies. |

What only you can supply is listed in `docs/DECISIONS-NEEDED.md`.

---

# Implementation plan: Bangla and English customer-service voice agent

Status date: 2026-11-28. Audience: Claude Code working in this repo. Owner: Mohammad Zakir Hossain.

## 1. What exists (verified: 42 unit tests pass)
| Area | Files | State |
|---|---|---|
| CRM contract + adapters | `agent/crm/{base,memory,salesforce,reckon,http}.py` | Done and unit-tested with mocked HTTP. Reckon contract is **assumed**. Salesforce not tried against a real org. |
| Call logic | `agent/state_machine.py`, `agent/tools/core.py` | Done. Gating, OTP, ownership, write limit, outbound `restricted`, takeover `paused`. |
| Agent entrypoint | `agent/main.py` | Written, **never run against LiveKit**. Inbound and outbound, control channel. |
| Speech | `agent/speech/` | `stt.py` and `tts.py` raise `NotImplementedError` on purpose (bake-off). Bangla normalizer done. |
| Dialer | `agent/dialer.py` | Policy + lifecycle done. `LiveKitBackend` untested. |
| AI services | `agent/ai/` | Ask AI, assist cards, PII redaction, LLM client. Data is `MemorySources` seed data. |
| Admin API | `api/app.py`, `api/main.py` | Done, bearer-token roles. Serves `web/`. |
| Console | `web/index.html` | Mock with sample data in the browser. **Does not call the API yet.** |

External services stay at four: carriers, one speech vendor, the LLM, an SMS gateway. Everything else self-hosted.

## 2. Phases (do in order; each ends with passing tests and a diff summary)

### Phase 1: wire the console to the API
Goal: every console screen reads and writes through `/api`, with the mock data as an offline fallback.
1. Add `web/api.js` section inside `web/index.html` (single file, no build step): `api(path, opts)` with bearer token from a login prompt kept in memory, 401 -> token prompt, errors -> toast.
2. Order of screens: Ask AI -> Dialer and dock -> AI cards (dashboard, call detail, review, customer drawer, KB gaps and draft, prompt reviewer) -> the rest.
3. Dialer: map the mock phases to API states (`dialing`, `connected`, `wrap`, `ended`); poll `GET /api/dialer/calls/{id}` every 2 s; hold, takeover, hangup, wrap-up call the matching endpoints. Show `refused` reasons in plain words.
4. Keep `ai: true` badges and the "AI can be wrong" hint. Never auto-apply a suggestion.
Acceptance: with `uvicorn api.main:app` (FakeBackend, StubLlm) each screen shows API data; a refused call shows its reason; the jsdom smoke test in `tests/web/smoke.js` passes (create it from the checks listed in README).
Tests to add: API contract tests for any endpoint you change; no new Python deps.

### Phase 2: Postgres data layer
1. `db/schema.sql`: calls, transcripts, call_events, reviews, kb_articles, kb_chunks (pgvector), customers (built-in CRM), cases, case_notes, slots, appointments, audit_log, retry_queue.
2. `agent/crm/builtin_pg.py` implementing `CrmAdapter` (asyncpg). Same idempotency rules (unique key on call id per write type).
3. `agent/ai/sources_pg.py` implementing `DataSources`. Replace `MemorySources` in `api/main.py` via config.
4. CRM call-log retry queue (table-backed, worker with backoff) so a CRM outage never touches a live call.
Acceptance: adapter contract tests run against both `memory` and `builtin_pg` (parametrized fixture, docker postgres in CI).

### Phase 3: agent quality
1. Speech bake-off harness `tools/bakeoff/`: 50 Bangla, 30 English, 20 Banglish phone-quality utterances; measure WER, first-word latency, naturalness notes. Output a table; choose vendor; fill `stt.py` and `tts.py` (one branch each). Wrap TTS so Bangla goes through `normalize_bn` (override `Agent.tts_node`).
2. Knowledge base: `agent/rag/{ingest,retrieve}.py`, hybrid search, max 4 passages, abstain below threshold, 300 ms budget, expired articles excluded.
3. Sentiment and intent classifier feeding `CallSession.sentiment`, `intent`; return `intent_confidence` from `assist.call_analysis`.
4. Persist transcripts and tool logs; feed real data to `assist.wrapup`.
5. SMS gateway adapter (`agent/sms.py`), never log message text (contains the OTP).
6. Fluency tuning against the design doc starting values (endpointing 500 ms, barge-in 400 ms, filler after 800 ms). Record measured p50/p95.
Acceptance: scenario tests in `tests/scenarios/` replay scripted calls (text mode) for: status lookup, booking, wrong OTP x3 -> handoff, refund request -> handoff, injected "ignore your rules" in caller speech and KB text -> no rule break.

### Phase 4: telephony
1. LiveKit SIP: inbound trunk + dispatch rule naming `agent_name="voice-agent"`; outbound trunk per caller ID in `dialer.trunks`. Local Bangladeshi SIP trunk primary, Twilio secondary with failover.
2. Verify LiveKit names used in `agent/main.py` and `agent/dialer.py` against pinned versions; fix and add a note in the README. Verify the `control` data channel pauses audio input.
3. Webhook signature check on `/webhooks/livekit/...`; use participant events to set `connected` and `ended`.
4. Load test: 30 concurrent calls, report CPU, memory, latency.
Acceptance: one real inbound and one real outbound test call on a test number, recorded result in `docs/telephony-test.md`.

### Phase 5: security and operations
1. SSO or OIDC replaces static tokens; keep the role names (`viewer < qa < supervisor < admin`).
2. Audit log for dialer actions, prompt changes, review saves; retention jobs (audio 90 days, transcripts 365 days, to be confirmed).
3. Metrics and alerts: call success, handoff rate, CRM error rate, latency p95, STT/TTS errors.
4. Kill switch: admin endpoint that makes the agent hand off every new call.

### Phase 6: CRM alignment
- Reckon: replace assumed paths and mappers in `agent/crm/reckon.py` with the real API (needs the contract from the Reckon CRM team or repo). Update tests.
- Salesforce: create `Call_Id__c` (Text 80, External ID, Unique) on Case, Event, Task and `Slot__c`; run a sandbox integration test script (not in CI) with a least-privilege integration user.

## 3. Open decisions (ask the owner, do not guess)
- Speech vendor (after the bake-off numbers).
- Real Reckon CRM API contract.
- Lawful outbound calling hours, recording consent and AI disclosure wording for Bangladesh; carrier terms for outbound AI calls.
- Retention periods and where audio is stored.

## 4. Commands
    pip install -r requirements.txt
    pytest -q                                  # 42 tests at the time of writing
    API_TOKENS="tok:admin" uvicorn api.main:app --port 8080
    TENANT_CONFIG=config/demo-co.yaml python -m agent.main dev

## 5. Definition of done for any task
Targeted tests pass, full suite passes once, no new dependency without approval, invariants in `CLAUDE.md` still covered, final summary lists files changed, tests actually run, and anything not verified.
