"""A voice test from the browser: a room, the agent dispatched into it, and a token for the person testing. No phone line is involved."""
import json

import httpx
import jwt

from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.appstore import MemoryAppStore
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, FakeBackend
from api.app import create_app, parse_tokens

H = lambda t: {"Authorization": f"Bearer {t}"}  # noqa: E731


def client():
    crm = MemoryAdapter()
    app = create_app(crm=crm, data=MemorySources(seed=False), llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens("v:viewer,sup:supervisor"), appstore=MemoryAppStore())
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_it_needs_livekit_and_a_supervisor(monkeypatch):
    for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.delenv(k, raising=False)
    c = client()
    assert (await c.post("/api/voicetest", json={}, headers=H("v"))).status_code == 403
    r = await c.post("/api/voicetest", json={}, headers=H("sup"))
    assert r.status_code == 503 and "LiveKit is not set up" in r.json()["detail"]


async def test_the_token_joins_one_new_room_and_dispatches_the_agent_with_the_test_details(monkeypatch):
    monkeypatch.setenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    monkeypatch.setenv("LIVEKIT_API_KEY", "APIkey")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 40)
    c = client()
    r = await c.post("/api/voicetest", json={"phone": "01711-000101", "dry_run": True}, headers=H("sup"))
    assert r.status_code == 201
    j = r.json()
    assert j["url"] == "ws://127.0.0.1:7880" and j["room"].startswith("voicetest-")
    claims = jwt.decode(j["token"], "s" * 40, algorithms=["HS256"], options={"verify_aud": False})
    assert claims["video"]["room"] == j["room"] and claims["video"]["roomJoin"] is True and claims["iss"] == "APIkey"
    dispatch = claims["roomConfig"]["agents"][0]
    assert dispatch["agentName"] == "voice-agent"
    meta = json.loads(dispatch["metadata"])
    assert meta["test"] is True and meta["dry_run"] is True and meta["direction"] == "inbound" and meta["phone"].endswith("1711000101") and meta["call_id"].startswith("test-")
    again = (await c.post("/api/voicetest", json={}, headers=H("sup"))).json()
    assert again["room"] != j["room"]
    off = jwt.decode((await c.post("/api/voicetest", json={"dry_run": False}, headers=H("sup"))).json()["token"], "s" * 40, algorithms=["HS256"], options={"verify_aud": False})
    assert json.loads(off["roomConfig"]["agents"][0]["metadata"])["dry_run"] is False
