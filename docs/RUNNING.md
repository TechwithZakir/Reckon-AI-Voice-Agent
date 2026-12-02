# Running the Reckon AI Voice Agent

## The real system on your computer (10 minutes)

You need Python 3.12 and a PostgreSQL (14 or newer).

    py -3.12 -m venv .venv
    .\.venv\Scripts\pip install -r requirements.lock
    # create an empty database once (pgAdmin, or: createdb voice_agent), then:
    $env:DATABASE_URL = "postgresql://USER:PASSWORD@localhost:5432/voice_agent"
    .\scripts\start.ps1

Open http://localhost:8080/. The first time, it asks you to **create the administrator account** (your name, a username, a password of at least 10 characters). After that everyone **signs in with their own username and password**; there is no shared password. The console starts **empty**: nothing in it is sample data, and what you do there is saved in your database.

People and roles (**Users and access**, administrators only): add each person with a role (viewer, QA reviewer, supervisor, administrator) and a temporary password; they change it under their account menu. Changing someone's role, deactivating them, or resetting their password signs them out at once. Five wrong passwords lock an account for 10 minutes. The last active administrator cannot be removed. If every administrator forgets their password, run `python -m agent.users reset <username>` on the server (it reads `DATABASE_URL` and asks for the new password).

1. **Dashboard** shows a checklist of what is still missing for real calls.
2. **Integrations**: paste your keys. For the **language model** choose the provider: **Anthropic** (key, optional endpoint and model name) or **OpenAI-compatible** (key, endpoint and model name; this covers OpenAI, OpenRouter, Together, Groq and servers of your own such as vLLM or Ollama). The phone agent, Try the agent, Ask AI and the AI drafts all use that one choice, and **Test connection** asks the chosen provider at the endpoint you entered, including whether it lists your model. Each is stored encrypted, takes effect at once, is never shown again, and has a **Test connection** button that makes one cheap request to the service and tells you in words whether the key was accepted.
3. **Customers, Orders, Cases, Appointments, Knowledge base**: add your real data. The agent reads exactly this. An article is used only when its status is Published.
4. **Agent settings** (administrators change them, supervisors read them), in eight tabs: persona and voice, turn-taking, escalation, speech provider, **business hours and routing** (open days and times in Dhaka time; outside them the agent can answer and offer a callback, play a closing message and end, or transfer to a person; a limit on calls at once and a longest call length), outbound calling rules, a **test console** that runs the saved version, and the version history. The agent worker reads the live version at the start of every call. the assistant's name and opening lines, how long it waits, when a person takes over, outbound calling hours and the do-not-call list. Every save is a numbered version you can restore. Only an administrator can change them; limits can only be tightened, never loosened past the safety rules (3 wrong codes, 3 texts, 3 writes per call).
5. **Try the agent** (needs the Anthropic key): talk to the agent in text, as a caller would. It uses your live settings, your knowledge base and your customers, with the same twelve tools and safety rules as a phone call.
   - It texts a verification code, and the code appears in the conversation (a test console cannot send a real text).
   - Anything it writes (a case, a note, a booking) is only pretended unless an administrator turns **Dry run** off.
   - An angry caller, a legal threat, or three wrong codes ends the conversation with a hand-off, exactly as on a call.
   The same thing from a terminal: `python -m agent.chat --phone 01711000101`.

To look around with sample customers, calls and articles instead, use `.\scripts\start-demo.ps1` (in memory; nothing is saved). Sample data is never loaded by `start.ps1`.

Where things are kept: your data and settings versions in the Postgres database; API keys encrypted in the same database. The encryption key is `APP_SECRET_KEY` (a Fernet key) or, if you do not set it, a file `.local\secret.key` created on first use: keep that file private, and set `APP_SECRET_KEY` instead when several servers share one database. Without a database the console keeps settings and keys in `.local\appstore.json`.

## A real phone call (needs outside services)

Everything here is written and checked against the libraries' own interfaces, but **no real call has run yet**. What you need, and how to check each piece, is in `docs/DECISIONS-NEEDED.md`; the first real calls are scripted in `docs/telephony-test.md`. In order:

1. **A LiveKit server**: enter its URL, key and secret on **Integrations** (then restart the agent worker). Outbound calls from the **Dialer** page are refused with a plain message until this is set.
2. **A speech service.** Run `python -m tools.bakeoff.run` on your own recordings to compare vendors for Bangla, then in the config set `speech.stt_provider` and `speech.tts_provider`, add that vendor's key on Integrations, and `pip install -r requirements-speech.txt`. The agent refuses to start with a message naming what is missing.
3. **Phone lines**, on **Numbers and routing** (administrators): add an **inbound line** (the numbers your carrier delivers to you and the carrier addresses allowed to send them) and an **outbound line** for each carrier (caller ID, carrier address, login and password, priority). **Apply to LiveKit** shows exactly what it will create or update, then creates the SIP trunks and the rule that sends inbound calls to the agent; **Check against LiveKit** compares what the console has with what LiveKit has. Several outbound lines with the same caller ID back each other up: the lowest priority number is tried first and the next takes over if it fails. **Take out of service** is real: outbound calls skip the line (or are refused if no other line has that caller ID); for an inbound line the agent stops answering on it. A banner shows any line that is out of service or failing (three line errors in a row; a customer who is busy or does not answer does not count against a line). Carrier passwords are stored encrypted and never shown again. The older `python -m tools.sip_setup` and the `sip:` / `dialer.trunks` config still work as a fallback.
4. **An SMS gateway** for the verification codes: `sms.adapter: http` in the config (see `agent/sms.py`) and its token on Integrations. Until then no code reaches a caller.
5. **A hand-off number**: `handoff.transfer_to` in the config, so a transfer rings your team.
6. **Production config and sign-in**: copy `config/prod.example.yaml`, replace every CHANGE, set `TENANT_CONFIG`; use an identity provider (`auth.mode: oidc`, checked with `python scripts/oidc_check.py`) so each person signs in as themselves.

Processes a deployment runs (Python 3.12):

| Process | Command |
|---|---|
| API and console | `uvicorn api.main:app --port 8080` (any number of copies with `crm.adapter: builtin_pg`) |
| Agent worker | `python -m agent.main start` (reads the same saved keys and live settings at the start of every call) |
| Call-log retry worker (if `crm.retry_queue: true`) | `python -m agent.crm.retry` |
| Retention job, daily | `python -m agent.retention` |
| Sync worker (only if Frappe or Salesforce are switched on, later) | `python -m agent.sync` |

The **Live calls** page shows calls in progress while the agent worker is handling them, with what is being said (QA and above) and controls for supervisors: **Listen in** (silent, one-way), **Take over** (the agent stops and your microphone joins; **Hand back** returns the call) and **Send note to agent** (read before its next reply, never heard by the caller). These use LiveKit room control and need LiveKit set up on Integrations; they were checked against the library but never run against a live server. **Recording** (Agent settings, Recording and survey, plus a storage bucket on Integrations) saves each call's audio to your bucket; the call page then has a player with a waveform that follows the transcript. **Survey** makes the agent ask each caller for a 1 to 5 rating at the end (never on a handed-over call). **Costs** (Agent settings) takes your providers' unit prices and the Dashboard, Analytics and each call then show an *estimated* cost per call from what the call used; with no prices entered no cost is shown. **Numbers and routing** shows per-line statistics for the last 24 hours and the routing rules, which follow your saved settings. Calls can be added to a **test set** (Review queue, Test set tab) and exported as scenarios; **Calls**, **Analytics** and the **Dashboard** are computed from the call log, so they stay empty until calls happen.

## Tests

    .\.venv\Scripts\pip install -r requirements-dev.lock
    pytest                                          # about 380 tests; the Postgres ones skip without TEST_PG_DSN
    $env:TEST_PG_DSN = "postgresql://USER:PASSWORD@localhost:5432/DBNAME"; pytest   # each run uses a throwaway schema and drops it
    cd tests\web; npm ci; cd ..\..; pytest tests/web    # the console in a browser engine (needs Node)


## With Docker
`docker compose up --build` starts Postgres, the console and API (http://localhost:8080/) and the agent worker. Set `POSTGRES_PASSWORD` and `APP_SECRET_KEY` first (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` makes a key). This was written without Docker available, so it has not been started: expect to adjust it on the first run.
