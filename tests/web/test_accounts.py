"""Console accounts end to end in jsdom: a server in auth.mode: local with no account yet, and tests/web/accounts.js as the browser.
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


def test_accounts_setup_sign_in_roles_and_sign_out_work_in_the_console(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = yaml.safe_load((ROOT / "config" / "demo-co.yaml").read_text(encoding="utf-8"))
    cfg["auth"] = {"mode": "local"}
    cfg_file = tmp_path / "tenant.yaml"
    cfg_file.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "API_TOKENS", "ANTHROPIC_API_KEY")}
    env.update(TENANT_CONFIG=str(cfg_file), APP_STORE_PATH=str(tmp_path / "store.json"), APP_SECRET_KEY=Fernet.generate_key().decode())
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "api.main:app", "--port", str(port)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
                break
            except OSError:
                if server.poll() is not None:
                    pytest.fail("the API did not start: " + server.stderr.read().decode()[-600:])
                time.sleep(0.2)
        run = subprocess.run([NODE, "accounts.js", f"http://127.0.0.1:{port}"], cwd=HERE, capture_output=True, text=True, timeout=180)
        assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-1000:]
        assert "0 failed" in run.stdout
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
