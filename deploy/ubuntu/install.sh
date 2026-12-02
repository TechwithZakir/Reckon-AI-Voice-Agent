#!/usr/bin/env bash
# Installs the Reckon AI Voice Agent on a fresh Ubuntu 22.04/24.04 server, as root:   sudo bash deploy/ubuntu/install.sh
# Run it from the project folder after copying the project to the server (git clone or scp). Safe to run again: it keeps existing keys and passwords.
# Written without an Ubuntu server at hand: read it first, and expect to fix a line on the first run.
set -euo pipefail

APP=/opt/voice-agent
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo bash $0"; exit 1; }

echo "== Packages"
apt-get update -y
apt-get install -y ca-certificates curl openssl postgresql postgresql-contrib docker.io docker-compose-v2 rsync ufw
if ! command -v python3.12 >/dev/null; then
  apt-get install -y software-properties-common
  add-apt-repository -y ppa:deadsnakes/ppa
  apt-get update -y
fi
apt-get install -y python3.12 python3.12-venv

echo "== User and folders"
id voiceagent >/dev/null 2>&1 || useradd --system --create-home --shell /usr/sbin/nologin voiceagent
mkdir -p "$APP" /var/lib/voice-agent/recordings
rsync -a --delete --exclude .venv --exclude .venv312 --exclude .local --exclude node_modules --exclude __pycache__ "$SRC"/ "$APP"/
chown -R voiceagent:voiceagent "$APP" /var/lib/voice-agent

echo "== Secrets (kept if already made)"
if [ ! -f /etc/voice-agent.env ]; then
  DBPW="$(openssl rand -hex 16)"; LKKEY="API$(openssl rand -hex 5)"; LKSEC="$(openssl rand -base64 36 | tr -d '/+=' | cut -c1-40)"
  APPKEY="$(python3.12 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')"
  sed -e "s|__DB_PASSWORD__|$DBPW|" -e "s|__APP_SECRET_KEY__|$APPKEY|" -e "s|__LIVEKIT_KEY__|$LKKEY|" -e "s|__LIVEKIT_SECRET__|$LKSEC|" "$SRC/deploy/ubuntu/voice-agent.env.example" > /etc/voice-agent.env
  chmod 600 /etc/voice-agent.env
  for f in livekit.yaml sip.yaml egress.yaml; do sed -e "s|__LIVEKIT_KEY__|$LKKEY|" -e "s|__LIVEKIT_SECRET__|$LKSEC|" "$SRC/deploy/ubuntu/$f" > "$APP/deploy/ubuntu/$f"; done
  chmod 600 "$APP"/deploy/ubuntu/*.yaml
  echo "Keys written to /etc/voice-agent.env. Keep APP_SECRET_KEY: without it the keys saved on the Integrations page cannot be read again."
  NEWDB=1
else
  NEWDB=0
fi
set -a; . /etc/voice-agent.env; set +a

echo "== Database"
DBPW_FROM_URL="$(echo "$DATABASE_URL" | sed -E 's|postgresql://voiceagent:([^@]*)@.*|\1|')"
sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='voiceagent'" | grep -q 1 || sudo -u postgres psql -c "CREATE ROLE voiceagent LOGIN PASSWORD '$DBPW_FROM_URL'"
sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='voice_agent'" | grep -q 1 || sudo -u postgres createdb -O voiceagent voice_agent

echo "== Python environment"
sudo -u voiceagent python3.12 -m venv "$APP/.venv"
sudo -u voiceagent "$APP/.venv/bin/pip" install --quiet -r "$APP/requirements.lock" -r "$APP/requirements-speech.txt"
sudo -u voiceagent env $(grep -v '^#' /etc/voice-agent.env | xargs) "$APP/.venv/bin/python" -m agent.dbinit
echo "== Model files the agent needs (turn detection): downloaded once from Hugging Face"
sudo -u voiceagent env $(grep -v '^#' /etc/voice-agent.env | xargs) "$APP/.venv/bin/python" -m agent.main download-files || echo "download-files failed: run it again once the server can reach huggingface.co"

echo "== LiveKit, SIP, Egress and Redis (Docker)"
(cd "$APP/deploy/ubuntu" && docker compose up -d)

echo "== Services"
install -m 644 "$SRC/deploy/ubuntu/voice-agent-api.service" "$SRC/deploy/ubuntu/voice-agent-worker.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now voice-agent-api voice-agent-worker

echo "== Firewall (ssh, web, LiveKit media, SIP). Adjust the SIP rules to your carrier's addresses if you can."
ufw allow OpenSSH; ufw allow 80,443/tcp; ufw allow 7881/tcp; ufw allow 50000:60000/udp; ufw allow 5060/udp; ufw allow 5060/tcp; ufw allow 10000:20000/udp
ufw --force enable

cat <<'EOF'

Done. Next:
 1. Point two DNS names at this server (console and LiveKit), install Caddy (https://caddyserver.com/docs/install#debian-ubuntu-raspbian), copy
    deploy/ubuntu/Caddyfile to /etc/caddy/Caddyfile with your names, and restart Caddy.
 2. Open https://<console name>/ and create the administrator.
 3. Integrations: set LiveKit to wss://<livekit name> with the key and secret from /etc/voice-agent.env, then add the language model and speech keys.
 4. Numbers and routing: add your carrier line and press Apply to LiveKit, then follow docs/telephony-test.md.
Logs:  journalctl -u voice-agent-api -u voice-agent-worker -f     docker compose -f /opt/voice-agent/deploy/ubuntu/docker-compose.yml logs -f
EOF
