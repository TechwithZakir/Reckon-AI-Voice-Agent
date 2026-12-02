# Getting started (on your own computer)

These steps were done on Windows 11 with Python 3.12 and a local Postgres. Everything is saved in your own database; nothing is sent anywhere until you add a key.

## 1. Install
```powershell
py -3.12 -m venv .venv312
.\.venv312\Scripts\pip install -r requirements.lock
createdb voice_agent        # or create an empty database in pgAdmin
$env:DATABASE_URL = 'postgresql://user:password@localhost:5432/voice_agent'
```

## 2. Start the console
```powershell
.\scripts\start.ps1
```
Open <http://localhost:8080/>. The first time, you create the administrator account; after that you sign in. There is no sample data on this path. To look around with sample customers, calls and articles use `.\scripts\start-demo.ps1` instead.

![Sign in](../screenshots/landing.png)

## 3. Add the keys (Integrations page)
The page shows a tile per outside service. Required ones are highlighted. Click a tile to open its setup pane; keys are stored encrypted and never shown again.

![Integrations](../screenshots/integrations.png)

You need at least a language-model key (Anthropic, or any OpenAI-compatible service), LiveKit, and an SMS gateway (verification codes). For speech, either a cloud provider's key or the self-hosted route in [Speech: open source](Speech-open-source).

## 4. Try the agent
**Try the agent** talks to the agent in text, with the same instructions, tools and safety rules as a phone call, and a dry-run switch so nothing is saved. It also has a **voice test** from the browser's microphone once LiveKit, the agent worker and speech are running.

![Try the agent](../screenshots/try-the-agent.png)

## 5. Run the pieces
| Piece | Command |
|---|---|
| Console and API | `.\scripts\start.ps1` |
| Self-hosted LiveKit (testing) | `.\scripts\start-livekit-local.ps1` |
| Open-source speech server | `.\scripts\start-speech-server.ps1` |
| Agent worker | `python -m agent.main start` |

Tests: `pytest` (set `TEST_PG_DSN` for the Postgres tests) and the browser suites in `tests/web`.
