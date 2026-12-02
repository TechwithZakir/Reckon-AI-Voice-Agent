# Deploy on Ubuntu

The production layout. Written and syntax-checked on Windows; **not yet run on an Ubuntu server**, so treat the first install as a test.

| Piece | How |
|---|---|
| Console and API | systemd `voice-agent-api` (uvicorn on 127.0.0.1:8080) behind Caddy for HTTPS |
| Agent worker | systemd `voice-agent-worker` |
| Postgres | apt package |
| LiveKit, SIP, Egress, Redis | Docker, host networking |
| Speech server (GPU) | systemd service from the same code, on a machine with an NVIDIA GPU |

```bash
sudo bash deploy/ubuntu/install.sh
```
It installs the packages, creates a `voiceagent` user, the database and a Python 3.12 environment, generates the LiveKit key and secret and the master key (`/etc/voice-agent.env`, mode 600), downloads the turn-detection model, starts LiveKit and the services, and sets the firewall. Then install Caddy with your two DNS names and set LiveKit's address on the Integrations page.

Open: TCP 80 and 443, TCP 7881 and UDP 50000-60000 (LiveKit media), UDP and TCP 5060 and UDP 10000-20000 (SIP). Allow only the carrier's addresses on the SIP ports where you can.

**Size and GPU.** Start with 4 vCPU and 8 GB RAM, plus an NVIDIA GPU with at least 8 GB for the open-source speech (a T4 or L4 in the cloud, or an RTX 3060 or better). In the cloud, choose a region near your callers: for Bangladesh that is Mumbai. A GPU server costs money all day, so compare it with per-minute cloud speech APIs once you know your call volume.

Back up the database and `/etc/voice-agent.env` (losing the master key makes saved integration keys unreadable). Full guide: `docs/UBUNTU.md`.
