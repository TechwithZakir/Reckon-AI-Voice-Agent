"""Console sign-in end to end in jsdom: a fake identity provider, an API in OIDC mode, and tests/web/signin.js as the browser.
Skipped when Node or the test package is not installed (cd tests/web && npm ci)."""
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
import yaml
from cryptography.fernet import Fernet

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(not NODE or not (HERE / "node_modules" / "jsdom").exists(), reason="needs Node and `npm ci` in tests/web")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_up(url: str, proc: subprocess.Popen) -> None:
    for _ in range(100):
        try:
            urllib.request.urlopen(url, timeout=1)
            return
        except OSError:
            if proc.poll() is not None:
                pytest.fail("a server did not start: " + proc.stderr.read().decode()[-600:])
            time.sleep(0.2)
    pytest.fail(f"{url} did not answer in time")


def test_signing_in_with_an_identity_provider_works_in_the_console(tmp_path):
    api_port, idp_port = free_port(), free_port()
    idp_base, api_base = f"http://127.0.0.1:{idp_port}", f"http://127.0.0.1:{api_port}"
    cfg = yaml.safe_load((ROOT / "config" / "demo-co.yaml").read_text(encoding="utf-8"))
    cfg["auth"] = {"mode": "oidc", "oidc": {
        "issuer": idp_base, "audience": "voice-agent-api", "jwks_url": idp_base + "/jwks.json", "role_claim": "roles",
        "role_map": {"voice-admin": "admin", "voice-viewer": "viewer"},
        "client_id": "console", "authorize_url": idp_base + "/authorize", "token_url": idp_base + "/token", "scope": "openid email profile", "use_token": "access_token"}}
    cfg_file = tmp_path / "tenant.yaml"
    cfg_file.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "API_TOKENS")}
    idp = subprocess.Popen([sys.executable, "-m", "uvicorn", "tests.web.fake_idp:app", "--port", str(idp_port)], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           env={**env, "IDP_BASE": idp_base, "IDP_AUDIENCE": "voice-agent-api", "IDP_CLIENT_ID": "console", "IDP_REDIRECT": api_base + "/"})
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "api.main:app", "--port", str(api_port)], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           env={**env, "TENANT_CONFIG": str(cfg_file), "VOICE_AGENT_SEED": "1", "APP_STORE_PATH": str(tmp_path / "store.json"), "APP_SECRET_KEY": Fernet.generate_key().decode()})
    try:
        wait_up(idp_base + "/jwks.json", idp)
        wait_up(api_base + "/healthz", api)
        run = subprocess.run([NODE, "signin.js", api_base], cwd=HERE, capture_output=True, text=True, timeout=180)
        assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-1000:]
        assert "0 failed" in run.stdout
    finally:
        for p in (api, idp):
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
