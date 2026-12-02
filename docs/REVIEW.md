# Whole-project review, 2026-11-29

Scope: everything under `agent/`, `api/`, `tools/`, `scripts/`, `db/`, `salesforce/`, `ops/`, `web/index.html` and the tests, read for security, correctness and gaps.
Method: ruff (errors, bugs, injection patterns), test coverage with Postgres (83% before this review), a manual read of the riskiest paths (sign-in, SQL and SOQL
construction, outside-system URLs, webhooks, tool gating, the sync worker, the agent entry point), and new tests for what was untested.
Not done: no real call, carrier, Salesforce org, Frappe site, identity provider or speech vendor was available, so nothing that depends on them was exercised.

## Fixed in this review (each has a test in `tests/unit/test_review_gaps.py`)
| # | Finding | Why it mattered | Fix |
|---|---|---|---|
| 1 | `API_TOKENS=":admin"` (or a stray comma-colon) made the empty token valid | A request with no Authorization header would have been admin | Empty tokens are rejected when the list is read, and again when a request is checked |
| 2 | `/metrics` compared the token with `compare_digest` on text | A non-ASCII header caused a server error (500) | Compare as bytes: now a 401 |
| 3 | Salesforce URLs were built from raw keys (`/sobjects/Case/Call_Id__c/{call_id}`) | httpx collapses `..`, so a key like `../../Account/001A?x=1` would have sent the write to a different record. Call ids are internal today, so this was defence in depth, but the sync now passes more values through | Every key and id in a Salesforce or Frappe path is percent-encoded |
| 4 | `send_otp` had no limit | A caller could make the agent text the account holder any number of times in one call | At most 3 codes per call (`escalation.max_otp_sends`), then the agent is told to offer a person |
| 5 | Knowledge-base search ignored the "a person took over" gate | The agent could still answer from the knowledge base after a takeover | Search follows the same gate as every other tool |
| 6 | Each call opened its own database pools (flags, knowledge base) and never closed them; the knowledge-base pool had a 0.25 s connect time | Leaked connections under load; the first knowledge-base question of a call could time out while connecting and make the agent abstain | The flag pool is closed after one read, the knowledge-base pool is closed when the call ends, its connect time is 3 s (the 300 ms budget still applies to the search), and the passages are loaded in the background while the greeting plays |
| 7 | The voice-activity model was loaded inside every call | Added load time to the caller's greeting | Loaded once per worker process in `prewarm` |
| 8 | No `.gitignore` | A first `git add .` would have committed both virtual environments, caches and any key file | Added |
| 9 | Unused imports and variables | Noise that hides real warnings | Removed |

Also checked and found sound: every SOQL value goes through `soql_str`; every Postgres query uses parameters (the few f-strings in SQL only insert constants); the console escapes
API text before putting it in the page and keeps the token in memory only; webhook signatures are checked against the raw body; the OIDC checks reject unsigned, wrong-key,
wrong-audience, expired and shared-secret tokens; the Postgres retry queue (which had no test) works, including leases and giving up; transcripts never reach the outside systems.

## Still open (not fixed here)
| # | Item | Notes |
|---|---|---|
| A | ~~The dialer keeps calls in memory in the API process~~ | **Fixed afterwards:** calls are stored in Postgres (`dialer_calls`) when the built-in CRM is on Postgres; see the README. Tested with two API processes sharing one database. |
| B | ~~Salesforce orders are looked up by Account~~ | **Now a setting:** `crm.salesforce.order_scope` is `account` (default, unchanged) or `contact`, which uses an Order field you name. Which one is right is your call. |
| C | ~~OTP sends are limited per call, not per phone number~~ | **Fixed afterwards:** 5 an hour and 10 a day per number across all calls and processes, plus a system-wide cap (`agent/otp_limit.py`); refusals are audited and alerted. A per-caller-ID limit was not built: it would count the same thing as the per-number limit. The remaining gap is a forged caller ID, which only the carrier can address. |
| D | ~~Static tokens compared by dictionary lookup~~ | **Fixed:** every configured token is compared in constant time. |
| E | ~~Nothing in the console signs a user in~~ | **Fixed:** authorization code with PKCE; see the README. Tested against a stand-in provider, not a real one. |
| F | ~~The console shows the token as typed in a browser prompt~~ | **Fixed for sign-in mode** (no prompt, token in memory). The pasted-token fallback remains for development. |
| G | ~~Kill-switch read fails open~~ | **Now a setting:** `kill_switch.if_unreadable: continue` (default) or `handoff`. |
| H | ~~`CLAUDE.md` points to `docs/PLAN.md` but the plan was at the root~~ | **Fixed:** the plan moved to `docs/PLAN.md` with a status section on top; `CLAUDE.md` is unchanged. |
| I | ~~Dependencies are not pinned~~ | **Fixed afterwards:** `requirements.lock` and `requirements-dev.lock` pin everything that was tested; see the README. Not hash-pinned. |
| J | ~~Python 3.15 and 3.12 are both in use here~~ | **Settled on 3.12** (`.python-version`, README). The older `.venv` in this folder is Python 3.15 and lacks `livekit-agents`; recreate it with 3.12 (`.venv312` here already is). |
| K | ~~No tests for the console~~ | **Browser smoke test and sign-in test added** (`tests/web`). `agent/main.py` still needs a LiveKit server to be exercised. |
| L | ~~The console page code has no automated tests~~ | **Fixed:** jsdom smoke test (a dev-only Node dependency, pinned in `tests/web/package-lock.json`). |

## Coverage after the review
Run `pytest --cov=agent --cov=api --cov=tools` with `TEST_PG_DSN` set. Least covered: `agent/main.py` (needs LiveKit), `agent/speech/` (no vendor chosen), `agent/sync/__main__.py`, `tools/sip_setup.py` apply path.

## Things only you can decide or supply
The speech vendor (bake-off recordings), the Reckon CRM integration user and site URL, Salesforce sandbox and connected app, the identity provider, calling-hours and recording-consent wording for Bangladesh, retention periods, carrier trunks and numbers.
