"""Runs tests/web/smoke.js (jsdom) against a real API process. Skipped when Node or the test package is not installed:
    cd tests/web && npm ci
"""
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(not NODE or not (HERE / "node_modules" / "jsdom").exists(), reason="needs Node and `npm ci` in tests/web")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_every_screen_renders_and_the_main_flows_work_in_a_browser_engine(tmp_path):
    port = free_port()
    env = {**os.environ, "API_TOKENS": "smoketoken:admin", "TENANT_CONFIG": str(ROOT / "config" / "demo-co.yaml"), "VOICE_AGENT_SEED": "1",
           "APP_STORE_PATH": str(tmp_path / "store.json"), "APP_SECRET_KEY": Fernet.generate_key().decode()}
    env.pop("ANTHROPIC_API_KEY", None)  # without a key the Try-the-agent page must say so
    env.pop("DATABASE_URL", None)  # the shipped config uses the in-memory CRM, so no database is touched
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "api.main:app", "--port", str(port)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
                break
            except OSError:
                if server.poll() is not None:
                    pytest.fail("the API did not start: " + server.stderr.read().decode()[-500:])
                time.sleep(0.2)
        else:
            pytest.fail("the API did not answer in time")
        run = subprocess.run([NODE, "smoke.js", f"http://127.0.0.1:{port}", "smoketoken"], cwd=HERE, capture_output=True, text=True, timeout=180)
        assert run.returncode == 0, run.stdout[-2500:] + run.stderr[-1000:]
        assert "0 failed" in run.stdout
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
