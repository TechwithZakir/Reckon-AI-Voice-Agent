"""Takes the screenshots in docs/screenshots from a running console, with Microsoft Edge or Chrome in headless mode.

    python -m tools.capture_screenshots <console address> <session token> [output folder]

Start a console with sample data first (scripts/start-demo.ps1, or a scratch database loaded with `python -m agent.dbinit --demo`), sign in once to get a token
(for local accounts: POST /api/auth/login) and pass it here. Uses only the standard library and `websockets`. Nothing is sent anywhere but the local console.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

BROWSERS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"]

# (file name, route, width, height, dark?, script to run after the page has loaded)
SHOTS = [
    ("dashboard", "dashboard", 1440, 900, False, ""),
    ("live-calls", "live-calls", 1440, 900, False, ""),
    ("calls", "calls", 1440, 900, False, ""),
    ("review-queue", "review-queue", 1440, 900, False, ""),
    ("analytics", "analytics", 1440, 1100, False, ""),
    ("dialer", "dialer", 1440, 900, False, ""),
    ("try-the-agent", "try-agent", 1440, 900, False, ""),
    ("customers", "customers", 1440, 900, False, ""),
    ("knowledge-base", "knowledge-base", 1440, 900, False, ""),
    ("agent-settings", "agent-settings", 1440, 1000, False, ""),
    ("numbers-and-routing", "numbers-routing", 1440, 1000, False, ""),
    ("integrations", "integrations", 1440, 900, False, ""),
    ("integration-pane", "integrations", 1440, 900, False, "document.querySelector('#ig-llm').click()"),
    ("users-and-access", "users-roles", 1440, 900, False, ""),
    ("dashboard-dark", "dashboard", 1440, 900, True, ""),
    ("dashboard-phone", "dashboard", 390, 844, False, ""),
]


class Cdp:
    def __init__(self, ws_url: str) -> None:
        from websockets.sync.client import connect
        self.ws, self.n = connect(ws_url, max_size=None), 0

    def call(self, method: str, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    def eval(self, js: str):
        return self.call("Runtime.evaluate", expression=js, returnByValue=True, awaitPromise=True).get("result", {}).get("value")


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    base, token = sys.argv[1].rstrip("/"), sys.argv[2]
    out = Path(sys.argv[3] if len(sys.argv) > 3 else "docs/screenshots")
    out.mkdir(parents=True, exist_ok=True)
    exe = next((b for b in BROWSERS if os.path.exists(b)), None)
    if not exe:
        print("No Edge or Chrome found.")
        return 1
    profile = tempfile.mkdtemp(prefix="shots-")
    proc = subprocess.Popen([exe, "--headless=new", "--remote-debugging-port=9223", f"--user-data-dir={profile}", "--hide-scrollbars", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(40):
            try:
                tabs = json.load(urllib.request.urlopen("http://127.0.0.1:9223/json", timeout=1))
                page = next(t for t in tabs if t["type"] == "page")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        else:
            print("The browser did not start.")
            return 1
        c = Cdp(page["webSocketDebuggerUrl"])
        c.call("Page.enable")
        c.call("Page.navigate", url=base + "/")
        time.sleep(2)
        c.call("Emulation.setDeviceMetricsOverride", width=1440, height=900, deviceScaleFactor=1, mobile=False)
        time.sleep(1)
        (out / "landing.png").write_bytes(base64.b64decode(c.call("Page.captureScreenshot", format="png")["data"]))  # the signed-out page, before any session exists
        print("saved", out / "landing.png")
        c.eval(f"sessionStorage.setItem('va-session', {json.dumps(token)}); localStorage.setItem('va-theme', 'light'); true")
        for name, route, w, h, dark, script in SHOTS:
            if os.environ.get("ONLY") and name not in os.environ["ONLY"].split(","):
                continue
            c.call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=w < 700)
            c.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "dark" if dark else "light"}])
            c.call("Page.navigate", url=f"{base}/?shot={name}#{route}")  # a new query makes a full page load: the stored session is picked up at start
            for _ in range(30):
                time.sleep(0.5)
                if c.eval("document.readyState === 'complete' && !document.body.classList.contains('signed-out') && !!document.querySelector('#view h1')"):
                    break
            time.sleep(3.5)  # data for the page arrives after the first paint
            if script:
                c.eval(script)
                time.sleep(1)
            shot = c.call("Page.captureScreenshot", format="png")
            (out / f"{name}.png").write_bytes(base64.b64decode(shot["data"]))
            print("saved", out / f"{name}.png")
        return 0
    finally:
        proc.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
