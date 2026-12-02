# Reckon AI Voice Agent

Developed by [Reckon Technologies Ltd.](https://www.reckon.tech)

A self-hosted AI voice agent that answers your phone line in English (phase 1) and Bangla (phase 2), checks who is calling, answers from your own data and knowledge base, and hands over to your team when it should. A web console runs it.

![Dashboard](docs/screenshots/dashboard.png)

| | |
|---|---|
| ![Calls](docs/screenshots/calls.png) | ![Integrations](docs/screenshots/integration-pane.png) |
| ![Agent settings](docs/screenshots/agent-settings.png) | ![Numbers and routing](docs/screenshots/numbers-and-routing.png) |

More screenshots and the story as a page: [`docs/index.html`](docs/index.html). Documentation: [`docs/wiki/Home.md`](docs/wiki/Home.md) (also usable as the repository wiki), [`docs/RUNNING.md`](docs/RUNNING.md), [`docs/UBUNTU.md`](docs/UBUNTU.md), [`docs/OPEN-SOURCE-SPEECH.md`](docs/OPEN-SOURCE-SPEECH.md), [`docs/DECISIONS-NEEDED.md`](docs/DECISIONS-NEEDED.md).

**Status:** built and tested (about 590 Python tests and three browser suites), **not yet run on a real call**: no phone carrier, language-model key or production server has been used. See [what is missing](docs/wiki/Status-and-what-is-missing.md).


> **Frappe (Reckon CRM) and Salesforce are parked until later.** Their code is in the repository and switched off; the agent, console, built-in CRM and everything else run without them.

LiveKit Agents voice agent + pluggable CRM (`memory`, `salesforce`, `reckon`) + admin API + the console mock-up in `web/`.

## Layout
- `agent/crm/` CRM contract and adapters. Salesforce: JWT bearer, upserts on `Call_Id__c`. Reckon: **assumed REST contract**, paths configurable.
- `agent/state_machine.py`, `agent/tools/core.py` gating, OTP, write limits, ownership checks. Outbound `restricted` and takeover `paused` states.
- `agent/main.py` LiveKit entrypoint: inbound and outbound (job metadata from the dialer), control channel for takeover.
- `agent/dialer.py` outbound dialer: policy (calling hours, do-not-call, caller-ID allowlist, rate limit), call lifecycle, wrap-up to CRM. `LiveKitBackend` or `FakeBackend`.
- `agent/ai/` Ask AI (Python computes facts, LLM only phrases), AI assist (pre-score, analysis, briefs, KB gaps and drafts, prompt review, wrap-up), PII redaction, LLM client.
- `api/` FastAPI admin API, bearer-token roles. `web/index.html` is the console mock (still uses sample data in the browser).
- `agent/speech/` STT/TTS factories, intentionally unwired until the Bangla bake-off. SMS gateway also unwired.

## Console screen -> endpoint
| Mock | Endpoint | Role |
|---|---|---|
| Dialer, agent dock: start / hangup / hold / takeover / wrap-up | `POST /api/dialer/calls`, `/{id}/hangup`, `/hold`, `/mode`, `/wrapup`, `GET /api/dialer/calls` | supervisor |
| Ask AI agent, dock Ask | `POST /api/ask` (sources on/off per request) | viewer; customer records need supervisor |
| Dashboard insights | `GET /api/ai/insights` | viewer |
| Call detail analysis | `GET /api/ai/calls/{id}/analysis` | qa |
| Review pre-score | `GET /api/ai/reviews/{id}/suggestion` | qa |
| Customer brief | `GET /api/ai/customers/{id}/brief` | supervisor |
| KB gaps and spoken-answer draft | `GET /api/ai/kb/gaps`, `POST /api/ai/kb/draft` | qa |
| Prompt reviewer | `POST /api/ai/prompt-review` | admin |
| Dialer wrap-up summary | `POST /api/ai/wrapup` | supervisor |
| Calls list and detail | `GET /api/calls`, `GET /api/calls/{id}` (detail: qa) | viewer |
| Customers | `GET /api/customers` (masked) | supervisor |
| Live calls | `GET /api/live` | viewer |
| Knowledge base | `GET /api/kb` (viewer), `POST /api/kb`, `PUT /api/kb/{id}` | qa |
| Review save | `GET` / `POST /api/reviews/{call_id}` | qa |

Saves write an `audit_log` row. The console is not wired to these yet.

## Install (Python 3.12)
`livekit-agents` does not install on Python 3.15 yet, so use 3.12 for everything (the API and the tests run on it too).

    python -m venv .venv && .venv\Scripts\activate          # use python3.12
    pip install -r requirements.lock                          # exact tested versions; add requirements-dev.lock to run the tests
    pip install -r requirements-dev.lock && pytest

`requirements.txt` lists the direct dependencies with minimum versions; `requirements.lock` pins all 96 packages that were tested together (253 tests pass on exactly these, and `pip-audit` found no known vulnerabilities on 2026-11-29). To update a dependency: change `requirements.txt`, build a clean 3.12 environment, `pip install -r requirements.txt && pip freeze > requirements.lock`, run the tests, and read the diff. The lock is not hash-pinned and was generated on Windows: regenerate it on the platform you deploy to if you see a platform-only difference.

## Run
**Quickest:** set `DATABASE_URL` and run `.\scripts\start.ps1`. The console starts empty (no sample data), and you enter your API keys on its **Integrations** page, then add customers and knowledge-base articles and try the agent in **Try the agent**. See `docs/RUNNING.md` for the steps, what a real call still needs, the processes, `.env.example` and `config/prod.example.yaml`. `.\scripts\start-demo.ps1` is the explicit demo mode with sample data.

    pip install -r requirements.txt && pytest
    API_TOKENS="tok:admin" uvicorn api.main:app --port 8080     # console at /, API at /api (no real calls: FakeBackend, StubLlm)
    ANTHROPIC_API_KEY=... enables the real LLM; LIVEKIT_URL/KEY/SECRET enable real dialing (edit dialer.trunks in config/demo-co.yaml)
    TENANT_CONFIG=config/demo-co.yaml python -m agent.main dev   # needs LiveKit + STT/TTS wired

## Postgres (Phase 2)
- `db/schema.sql` (core), `db/schema_vector.sql` (optional pgvector), `db/seed_demo.sql` (demo data only).
- `crm.adapter: builtin_pg` and `data.source: postgres` read `DATABASE_URL`. `crm.retry_queue: true` queues failed call logs; replay with `python -m agent.crm.retry`.
- Adapter contract tests run on `memory` always and on `builtin_pg` when `TEST_PG_DSN` is set (each run uses a throwaway schema and drops it):
      $env:TEST_PG_DSN="postgresql://USER:PASSWORD@localhost:5432/DBNAME"; pytest tests/unit/test_crm_contract.py

## Phase 3 (agent quality)
- `agent/rag/`: knowledge-base search (max 4 passages, abstains below `kb.min_coverage`, 300 ms budget, Published and unexpired only). `python -m agent.rag.ingest` rebuilds `kb_chunks`; saving an article through the API re-ingests it. Lexical only: semantic search waits for an embedding model.
- `agent/sms.py`: SMS gateway adapter (`sms:` in the tenant config, token in `SMS_API_TOKEN`). The default `stub` sends nothing. Message text is never logged.
- `CallSession.caller_turn` / `Tools.after_caller_turn`: record the transcript (saved with the call log) and hand off when an escalation trigger fires; `VoiceAgent.on_user_turn_completed` calls it (see below).
- `tests/scenarios/`: scripted calls proving the code-level rules (status lookup, booking, wrong code x3, refund, injection in caller speech and in KB text).
- `tools/bakeoff/`: speech vendor comparison harness; see its README. No vendor is wired.
- Three wrong codes now lock verification: even the right code is refused afterwards.

## Phase 4 (telephony)
- Use Python 3.12 for the agent worker (`livekit-agents` does not install on 3.15 yet): `python -m venv .venv312 && .venv312\Scripts\pip install -r requirements.txt`.
- Dialer: `LiveKitBackend` dials in the background with `wait_until_answered`, tries `dialer.trunks[caller_id]` in order (a list gives failover), and reports answered or failed to the console. Hang-ups arrive on the signed `POST /webhooks/livekit` (needs `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET`; without them the route answers 503).
- `python -m tools.sip_setup` creates the SIP trunks and the inbound dispatch rule from the `sip:` config block (dry run by default).
- `docs/telephony-test.md` lists what was checked offline and the real-call and load tests still to run.

## Phase 5 (security and operations)
- **Sign-in:** `auth.mode: oidc` in the tenant config verifies bearer tokens from your identity provider (RS256 or ES256 only; issuer, audience and expiry checked; roles from a claim through `role_map`; a user with no mapped role gets 403). `static` (API_TOKENS) stays for development. The console can also sign in through the provider (see below).
- **Kill switch:** `POST /api/ops/kill-switch` (admin). While on, the dialer refuses AI calls (`kill_switch_on`) and the agent says one fixed line and transfers every new call. Stored in `system_flags` so the API and all workers agree. Needs `handoff.transfer_to` to reach a person; without it the agent promises a callback.
- **Audit:** dialer actions, takeovers, review saves, KB edits and kill-switch changes are written to `audit_log` (numbers masked, no free text); `GET /api/audit` (admin).
- **Metrics:** `GET /metrics` with `METRICS_TOKEN` (404 when unset). Per-call numbers are saved with the call log and aggregated over 24 hours, so they cover every worker process. Alert rules: `ops/alerts.yml`.
- **Retention:** `python -m agent.retention [--dry-run]` deletes transcripts older than `retention.transcripts_days` (placeholder 365, to be confirmed). Audio is not stored yet, so audio retention is not enforced.
- API responses carry `Cache-Control: no-store`, `X-Content-Type-Options`, `X-Frame-Options`.

## Phase 6 (CRM alignment)
- **Salesforce:** `salesforce/` holds the metadata to deploy (`sf project deploy start -d salesforce/force-app`): `Call_Id__c` (unique external id) on Case, Event and Task, `Slot_Id__c` (unique) on Event, the `Slot__c` object, and the `Voice_Agent_Integration` permission set (read Contact, Account and Order; create and edit Case, Event, Task; create CaseComment; edit `Slot__c.Booked__c`; delete only Event; API access only). Assign the permission set to the integration user.
- `python scripts/salesforce_sandbox_check.py` runs the adapter against a **sandbox** (refuses anything else) and deletes what it creates. It is not in the test suite and has not been run: it needs a sandbox, a connected app and a test contact.
- Fixed in the Salesforce adapter: a replayed booking now returns the same appointment (it used to say "slot unavailable"), cancel and reschedule release the old slot, and the unique `Slot_Id__c` stops two callers holding one slot.
- **Reckon:** `docs/reckon-crm-mapping.md`. Reckon CRM is a field-sales CRM with no cases, orders or appointment slots, so the adapter is unchanged until the owner decides the mapping.

## Standalone CRM pages (the app does not depend on Frappe or Salesforce)
- The built-in CRM (`crm.adapter: builtin_pg`, or `memory` for development) is the source of truth the agent reads and writes. The console now manages it: **Customers** (new, edit), **Orders**, **Cases** (status, notes), **Appointments** (add and delete bookable times, cancel appointments). API: `/api/crm/*`, supervisor role, audited without personal text. `agent/crm/admin.py` holds the logic (memory and Postgres versions pass the same tests).
- Staff data is what the agent uses: a customer you add is found by phone, an order you enter is what it reads to its owner only, slots you add are bookable, and a closed case stops being read out as open.
- Next: push what happens here to Frappe (Reckon CRM) and Salesforce as outside systems. Not built; see `docs/reckon-crm-mapping.md`.

## Sync to Frappe (Reckon CRM) and Salesforce
- The built-in CRM stays the source of truth. With `sync.enabled: true` (and `crm.adapter: builtin_pg`), every change that matters is written to `sync_outbox` in the same database transaction: calls logged, cases opened, case status changes and notes (from the agent or staff), appointments booked, moved or cancelled, customers saved. Nothing a caller waits on depends on the outside systems.
- `python -m agent.sync` delivers each event to each enabled sink on its own: failures retry with growing delays (30 s up to an hour) and give up as `dead` after 12 attempts; events about one case or appointment go out in order; an outage at one sink never holds back the other. `GET /api/ops/sync` (admin) shows backlog and problems, `POST /api/ops/sync/{id}/{sink}/retry` revives a dead one, `voice_sync_deliveries` is the metric, and `CrmSyncStuck` the alert.
- **Salesforce** (`agent/sync/salesforce.py`): customers are matched to existing Contacts by phone, never created or edited, never guessed when two share a number. Calls become Tasks, cases become Cases (status and notes follow), appointments become Events. Every write is keyed, so a retry updates the same record. A case for a customer with no Salesforce Contact is skipped, with the reason kept.
- **Frappe** (`agent/sync/frappe.py`): the phone number is matched to a Contact, CRM Lead or CRM Deal (`link_order`). Calls become CRM Call Logs (a retry cannot add a second one) with the summary as a Note on a Lead or Deal, cases become CRM Tasks with comments, status changes update the Task. Appointments and customer edits are not sent.
- The console's **Admin > Sync** page (admin only) shows, per system, how many events are waiting, delivered or gave up, lists what needs attention with the last error, refreshes every 10 seconds, and has a Retry button for events that gave up.
- Transcripts are never sent. Orders are not sent either (neither system has a place for them yet).
- Setup: set the `sync:` block in the tenant config, the `SF_*` or `FRAPPE_*` environment variables, deploy `salesforce/` for Salesforce, and start `python -m agent.sync`.
- Not verified against a real Salesforce org or a running Frappe site: the Frappe field names and select values come from the Frappe CRM doctype files in `reckon_crm/.upstream-crm`, the Salesforce side reuses the adapter checked against a fake org.

## Sentiment and intent (agent/nlu.py)
- Every caller turn is read for **sentiment** (-1 to +1) and **intent** (the five the console knows) in Bangla, English and Banglish. Word lists answer instantly inside the call, so an angry caller is noticed on the same turn; with `nlu.llm_refine: true` a small model improves the answer in the background (one extra call per turn, never on the reply path; a slow or failing model changes nothing).
- Sentiment is a running average that leans on the latest turn: one mildly cross turn does not end the call, a second does, and one furious turn (at or below -0.6) does at once. A turn the speech recogniser was unsure about (transcript confidence under 0.5) is counted as not understood and is not read.
- `VoiceAgent.on_user_turn_completed` records each turn, says a fixed goodbye line and transfers when a hard trigger fires (wrong codes, tool failures, two misunderstandings, unhappy caller, legal words), and stops the model from also answering that turn. The agent's own lines are recorded through `conversation_item_added`. Names checked against livekit-agents 1.9.0; not run in a live call.
- The intent and its confidence are saved with the call and shown in the call analysis card.
- **Accuracy is not measured on real callers.** `python -m tools.nlu_eval tests/data/nlu_cases.csv` scores the 47-turn smoke set shipped here (written by the same person as the word lists, so it is optimistic: intent right on about 90% of labelled turns, sentiment about 96%). Label a few hundred real turns and run `python -m tools.nlu_eval your.csv [--llm]` to see the real numbers, and to compare the model against the word lists.

## Outbound calls are stored in Postgres
- With `crm.adapter: builtin_pg`, calls placed from the console live in the `dialer_calls` table (`agent/dialer_store.py`), not in the API process. Any number of API processes can serve the same calls, a restart forgets nothing, and every change is an atomic "only if it is still in this state" update, so two people (or two processes) acting at once cannot both win.
- One active call per phone number is enforced by a unique index. A call stuck as "dialing" for 10 minutes is closed as no answer, and one "connected" for 4 hours as timed out (their hang-up signal was lost), so a number is never blocked for ever.
- Saving a wrap-up twice with the same outcome and note is harmless; a different second Save is refused (`already_saved`).
- Finished call records hold full phone numbers, so `python -m agent.retention` deletes them with the transcripts.
- With the memory CRM (development), calls stay in the process: run one API process. The API refuses to start if `WEB_CONCURRENCY` is above 1 in that mode; `uvicorn --workers N` does not set that variable, so do not use it with the memory CRM.
- Not covered: the hourly call limit is counted before the call is saved, so two processes dialing at the same instant can both pass it. The one-call-per-number rule has no such gap.

## Verification code limits
- Per call: at most 3 codes (`escalation.max_otp_sends`). Per phone number, over all calls: 5 an hour and 10 a day by default (`otp.limits` in the tenant config), kept in the `otp_sends` table so it holds across calls and processes (`agent/otp_limit.py`). When a number is over its allowance the agent is told to offer a person and sends nothing.
- A slot is taken before the text goes out and given back if the text could not be sent, so a gateway outage does not use up a customer's allowance. If the limit cannot be checked (database down), no code is sent and the tool counts as failed.
- The limit follows the number on file for the customer, written any way (`01711...`, `+880 1711-...`). It needs `data.source: postgres`; with the memory source each call runs in its own process, so only the per-call limit holds.
- Each call now uses one shared database connection pool for the kill switch, knowledge base and this limit (it was three).
- **System-wide cap** (`otp.global_limits`, default 200 an hour and 1000 a day: a placeholder, set it from your real volume). Someone who spoofs many different numbers gets each its own allowance, so only a total cap bounds the texts and the bill. When it stops a code the agent is told codes are temporarily unavailable and offers a person.
- A per-caller-ID limit was considered and not built: the agent finds the customer by the number the caller rings from and texts that same number, so it would count exactly what the per-number limit already counts.
- Every refusal is written to the audit log (`otp.limited`, which limit, last three digits only) and shows in `/metrics` (`voice_otp_sends_1h`, `voice_otp_limited_1h{scope}`). Alerts: `VerificationCodeCapReached` (the system cap was hit: check for abuse before raising it) and `VerificationCodesRepeatedlyRefused`.
- Not covered: the caller ID itself is whatever the carrier delivers and can be forged. The limits bound the damage (texts to any one person, and in total); they cannot tell a forged call from a real one. Carrier-side caller-ID checks (STIR/SHAKEN equivalents, where your carrier offers them) are outside this code.

## Console sign-in and browser tests
- **Sign-in:** with `auth.mode: oidc` and `client_id`, `authorize_url` and `token_url` set, the console shows **Sign in** and uses the authorization code flow with PKCE (it is a public client: no secret in the browser). The token stays in memory (a reload signs you out), the one-time code is removed from the address bar, only the PKCE verifier is kept briefly in session storage for the round trip, and a wrong state, a replayed code or a refusal at the provider is shown instead of signing in. Without those settings the console still takes a pasted token. `python scripts/oidc_check.py` checks a provider first (exact issuer, signing keys, PKCE, whether the browser may call its token endpoint) and prints the config to use. Checked in a real browser against a stand-in provider (`tests/web/fake_idp.py`); not yet against a real one.
- **Smoke tests:** `cd tests/web && npm ci`, then `pytest tests/web`. `smoke.js` opens the console in jsdom against a real API and checks that every screen renders without a script error, that connecting loads live data, and that orders, cases, Ask AI, the kill switch and the sync page work; `signin.js` covers sign-in. They skip themselves when Node or the package is missing. They test behaviour, not how it looks.
- **Site checks:** `scripts/frappe_site_check.py` (a Reckon CRM site), `scripts/salesforce_sandbox_check.py` (a sandbox), `scripts/oidc_check.py` (an identity provider). What you still have to supply is in `docs/DECISIONS-NEEDED.md`.
- Settings added: `kill_switch.if_unreadable` (carry on, or treat an unreadable kill switch as on) and `crm.salesforce.order_scope` (account or contact).

## Not done / not verified
- Phase 3: nothing has run in a live call. Open: the speech vendor, fluency measurements, accuracy of the sentiment and intent classifier on real callers, and a recorded-call evaluation of how the model behaves (the scenario tests script the model).
- Postgres code has run against a local PostgreSQL (the Postgres tests skip without `TEST_PG_DSN`); not against a production-sized database.
- Speech: the STT/TTS factories (`agent/speech/`) accept Google, Azure, Deepgram, OpenAI and ElevenLabs and were checked against the plugins' constructors, but no vendor is chosen and nothing was heard or spoken. `speakable()` spells out Bangla numbers before the voice reads them.
- LiveKit code (`agent/main.py`, `LiveKitBackend`) has never run against a live server. Names were checked against livekit-agents 1.9.0 and livekit-api 1.2/2.0 (see `docs/telephony-test.md`).
- Reckon contract is assumed. Salesforce fields and object are in `salesforce/`; deploy them to the sandbox first.
- The console (`web/index.html`, `web/js/`) contains no sample data: every page reads the API and shows plain empty states. Phone lines (inbound and outbound SIP) are managed and applied to LiveKit from the console, and a line can be taken out of service for real (outbound calls fail over to the next line); there is no simulated outage because a simulation would not be a real feature. Written but never run against LiveKit or real storage: applying lines to LiveKit, the failover dialing, the Dialer's microphone join, live call controls, recording to S3-compatible storage with the audio player, and the per-call usage that feeds the cost estimate.
- Auth: OIDC verification and the console sign-in are built and tested against a stand-in provider (jsdom and a real browser), not against a real identity provider.
- Calling hours (09:00-21:00 Dhaka), recording consent and AI disclosure wording must be confirmed with counsel and the carrier before any outbound campaign.
- `MemorySources` is seed data; with `data.source: postgres` the API reads Postgres (`PgSources`).
- Try the agent keeps conversations in the API process for 30 minutes; with several API processes a conversation continues only on the process that started it.
