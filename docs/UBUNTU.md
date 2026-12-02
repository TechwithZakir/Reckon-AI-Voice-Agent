# Running on an Ubuntu server (self-hosted LiveKit)

Reckon AI Voice Agent, developed by Reckon Technologies Ltd. This is the production layout. Everything here was written and checked on Windows; **it has not been run on an Ubuntu server yet**, so treat the first install as a test.

## What runs where
| Piece | How | Notes |
|---|---|---|
| Console and API | systemd `voice-agent-api` (uvicorn, 127.0.0.1:8080) | behind Caddy for HTTPS |
| Agent worker | systemd `voice-agent-worker` (`python -m agent.main start`) | answers every call; reads keys from the database |
| Postgres | apt package | holds customers, calls, settings, encrypted keys |
| LiveKit server | Docker, host networking | WebRTC rooms; signalling on 127.0.0.1:7880 behind Caddy (`wss://`) |
| LiveKit SIP | Docker, host networking | the bridge to your carrier; needs Redis |
| LiveKit Egress | Docker, host networking | recording; only if recording is on |
| Redis | Docker | used by LiveKit, SIP and Egress |

## Server size and network
- Start with 4 vCPU and 8 GB RAM for a handful of simultaneous calls; the speech and turn-detection models load per worker process. Measure with the 30-call load test in `docs/telephony-test.md` before promising a number.
- A public IPv4 address, and DNS names for the console and for LiveKit (for example `console.example.com`, `livekit.example.com`).
- Open: TCP 80 and 443; TCP 7881 and UDP 50000-60000 (LiveKit media); UDP and TCP 5060 and UDP 10000-20000 (SIP and its audio). Where the carrier gives fixed source addresses, allow only those on the SIP ports.
- Callers on networks that block UDP need TURN: see the commented `turn:` block in `deploy/ubuntu/livekit.yaml` (it needs a certificate).

## Install
1. Copy the project to the server (`git clone` or `scp`), then:
   `sudo bash deploy/ubuntu/install.sh`
   It installs the packages, creates the `voiceagent` user, the database and a Python 3.12 environment, makes the LiveKit key and secret and the master key (`/etc/voice-agent.env`, mode 600), downloads the turn-detection model, starts LiveKit, SIP, Egress and Redis in Docker, and starts the two services.
2. Install Caddy, copy `deploy/ubuntu/Caddyfile` with your two names, restart it.
3. Open the console, create the administrator, then on **Integrations** set LiveKit to `wss://<livekit name>` plus the key and secret from `/etc/voice-agent.env`, and add the language-model and speech keys.
4. **Numbers and routing**: add the carrier line and apply it to LiveKit. Then run the test calls in `docs/telephony-test.md`.
5. Try it without a phone line first: **Try the agent → Voice test from this browser**.

## Back up
- The database (`pg_dump voice_agent`) and `/etc/voice-agent.env`. Losing `APP_SECRET_KEY` makes the saved integration keys unreadable (you would enter them again).
- Recordings kept on this server are in `/var/lib/voice-agent/recordings`; the console's "Folder" setting must point there, and the same path is mounted into the Egress container.

## Update
`git pull` (or copy the new files) and run `sudo bash deploy/ubuntu/install.sh` again: it keeps your keys and passwords, refreshes the code, applies database changes (`agent.dbinit`) and restarts nothing by itself, so then `sudo systemctl restart voice-agent-api voice-agent-worker`.

## Local testing on Windows (what was done here)
The LiveKit server for Windows runs on its own (no Docker): it was unpacked under `.local/livekit/`, started with a generated key and secret, accepted by the console's Test connection, and the agent worker registered with it and received the job when a browser joined a voice-test room. A real spoken test needs a language-model key and speech providers. Windows has no SIP or Egress: those are Ubuntu-only parts of this setup.
