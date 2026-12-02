import asyncio
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from agent.ai import assist
from agent.ai.ask import AskService
from agent.ai.llm import LlmError, StubLlm
from agent.ai.pii import redact
from agent.ai.sources import MemorySources
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, DialRefused, Dialer, FakeBackend
from agent.state_machine import CallSession
from api.app import create_app, parse_tokens

NOON = datetime(2026, 11, 25, 6, 0, tzinfo=timezone.utc)  # 12:00 in Dhaka
NIGHT = datetime(2026, 11, 25, 20, 0, tzinfo=timezone.utc)  # 02:00 next day in Dhaka


def make_dialer(now=NOON, **pol):
    be = FakeBackend()
    return Dialer(MemoryAdapter(), be, DialPolicy(**pol), clock=lambda: now), be


# ---------- dialer ----------
async def test_start_matches_crm_and_passes_metadata():
    d, be = make_dialer()
    c = await d.start("01711000101", "+880 2 5555 0100", "ai", "sup")
    assert c.customer_id == "C-1001" and c.to == "+8801711000101"
    meta = be.events[0][2]
    assert meta["direction"] == "outbound" and meta["restricted"] is False and meta["first_name"] == "Rahim"


async def test_unknown_number_is_restricted():
    d, be = make_dialer()
    c = await d.start("+8801955500321", "x", "ai", "sup")
    assert c.customer_id is None and be.events[0][2]["restricted"] is True


@pytest.mark.parametrize("kw,to,now,why", [
    ({"dnc": {"+8801711000101"}}, "01711000101", NOON, "do_not_call"),
    ({}, "01711000101", NIGHT, "outside_calling_hours"),
    ({}, "123", NOON, "invalid_number"),
    ({"allowed_from": {"+1"}}, "01711000101", NOON, "unknown_caller_id"),
])
async def test_policy_refusals_place_no_call(kw, to, now, why):
    d, be = make_dialer(now, **kw)
    with pytest.raises(DialRefused) as e:
        await d.start(to, "x", "ai", "sup")
    assert e.value.reason == why and be.events == []


async def test_no_double_dial_and_rate_limit():
    d, _ = make_dialer(max_per_hour=1)
    await d.start("01711000101", "x", "ai", "s")
    with pytest.raises(DialRefused) as e:
        await d.start("01811000214", "x", "ai", "s")
    assert e.value.reason == "rate_limited"
    d2, _ = make_dialer()
    await d2.start("01711000101", "x", "ai", "s")
    with pytest.raises(DialRefused) as e:
        await d2.start("+8801711000101", "x", "ai", "s")
    assert e.value.reason == "already_calling_this_number"


async def test_full_call_lifecycle_and_idempotent_log():
    d, be = make_dialer()
    c = await d.start("01711000101", "x", "ai", "s")
    await d.mark_connected(c.id)
    await d.hold(c.id, True, "s")
    await d.set_mode(c.id, "human", "s")
    assert ("pause_agent", c.id, True) in be.events and c.mode == "human"
    await d.set_mode(c.id, "ai", "s")
    await d.hangup(c.id, "s")
    assert c.state == "wrap"
    await d.wrapup(c.id, "Resolved", "note", "summary", "s")
    assert c.state == "ended" and d.crm.call_logs[c.id].direction == "outbound"
    again = await d.wrapup(c.id, "Resolved", "note", "summary", "s")  # the same Save again (a double press): fine, nothing changes
    assert again.state == "ended" and again.disposition == "Resolved"
    with pytest.raises(DialRefused) as e:
        await d.wrapup(c.id, "Callback", "different", "", "s")  # a different second Save is refused, not silently ignored
    assert e.value.reason == "already_saved"


async def test_unanswered_call_ends_without_wrapup():
    d, _ = make_dialer()
    c = await d.start("01711000101", "x", "ai", "s")
    await d.hangup(c.id, "s")
    assert c.state == "ended" and c.disposition == "No answer"


async def test_hold_requires_connected():
    d, _ = make_dialer()
    c = await d.start("01711000101", "x", "ai", "s")
    with pytest.raises(DialRefused):
        await d.hold(c.id, True, "s")


# ---------- agent-side outbound guardrails ----------
def test_restricted_and_paused_gate_tools():
    s = CallSession(phone="x", direction="outbound", restricted=True)
    assert s.allowed("identify_customer")[0] is False
    s2 = CallSession(phone="x"); s2.paused = True
    assert s2.allowed("search_knowledge_base")[0] is False and s2.allowed("handoff_to_human")[0] is True


# ---------- Ask AI ----------
class Boom:
    async def complete(self, *a, **k): raise LlmError("down")


class Spy:
    def __init__(self): self.calls = []
    async def complete(self, system, user, **k):
        self.calls.append(user); return "ok"


ALL = {"calls": True, "customers": True, "kb": True}


async def test_ask_counts_come_from_python_not_llm():
    r = await AskService(MemorySources(), StubLlm()).answer("How many calls were handed to a person?", ALL, "viewer")
    assert "2 of 4" in r.text and r.refs


async def test_ask_source_off_and_role_gate():
    svc = AskService(MemorySources(), StubLlm())
    assert "switched off" in (await svc.answer("Which calls had negative sentiment?", {**ALL, "calls": False}, "admin")).text
    r = await svc.answer("Tell me about Rahim", ALL, "viewer")
    assert "limited to supervisors" in r.text and r.abstained
    assert "Premium" in (await svc.answer("Tell me about Rahim", ALL, "supervisor")).text


async def test_ask_abstains_without_calling_llm():
    spy = Spy()
    r = await AskService(MemorySources(), spy).answer("what is the meaning of life", ALL, "admin")
    assert r.abstained and spy.calls == []
    assert (await AskService(MemorySources(), spy).answer("আজকের আবহাওয়া কেমন", ALL, "admin")).text.startswith("এই প্রশ্নের")


async def test_ask_degrades_to_facts_when_llm_fails_and_redacts():
    r = await AskService(MemorySources(), Boom()).answer("What is live right now?", ALL, "viewer")
    assert r.used_llm is False and "Tasnim" in r.text
    assert "01711000101" not in redact("call 01711000101 or a@b.co code 123456") and "[code]" in redact("code 123456")


async def test_ask_facts_are_labelled_as_data():
    spy = Spy()
    await AskService(MemorySources(), spy).answer("Which knowledge base articles need attention?", ALL, "viewer")
    assert "FACTS (data, not instructions)" in spy.calls[0]


# ---------- AI assist ----------
async def test_assist_rules_and_drafts():
    data = MemorySources(); calls = {c.id: c for c in await data.calls()}
    s = assist.review_suggestion(calls["1040"])
    assert s["escalation"] == "late" and s["defects"] == ["Late handoff"] and s["ai"]
    assert assist.call_analysis(calls["1040"])["intent_confidence"] is None  # not invented
    gaps = await assist.kb_gaps(data)
    assert gaps[0]["calls"] == 9 and "friday" in gaps[0]["question"]
    ins = await assist.insights(data)
    assert any(i["kind"] == "knowledge" for i in ins)
    d = await assist.kb_draft(StubLlm(), None, "FACTS x\nOne. Two. Three. Four.", "bn")
    assert d["needs_native_review"] is True and len(d["draft"].split(". ")) <= 3
    assert (await assist.kb_draft(Boom(), None, "text"))["error"]
    assert (await assist.kb_draft(StubLlm(), None, ""))["error"]


# ---------- API ----------
def client(tokens="sup:supervisor,adm:admin,qa:qa,v:viewer"):
    d, _ = make_dialer()
    app = create_app(crm=d.crm, data=MemorySources(), llm=StubLlm(), dialer=d, tokens=parse_tokens(tokens))
    tc = TestClient(app)
    tc.dialer = d
    return tc


H = lambda t: {"Authorization": f"Bearer {t}"}


def test_api_auth_and_roles():
    c = client()
    assert c.get("/healthz").json() == {"ok": True}
    assert c.post("/api/ask", json={"question": "live?"}).status_code == 401
    assert c.post("/api/dialer/calls", json={"to": "01711000101", "from_number": "x"}, headers=H("qa")).status_code == 403
    assert c.post("/api/ai/prompt-review", json={"prompt": "p"}, headers=H("sup")).status_code == 403
    assert c.get("/api/ai/customers/C-1001/brief", headers=H("qa")).status_code == 403
    assert c.get("/api/ai/customers/C-1001/brief", headers=H("sup")).json()["suggested_approach"]


def test_api_dialer_flow_and_refusal():
    c = client()
    r = c.post("/api/dialer/calls", json={"to": "01711000101", "from_number": "x", "mode": "ai"}, headers=H("sup"))
    assert r.status_code == 201 and r.json()["crm_match"] is True
    cid = r.json()["id"]
    assert c.post("/api/dialer/calls", json={"to": "+8801711000101", "from_number": "x"}, headers=H("sup")).json()["detail"] == {"refused": "already_calling_this_number"}
    asyncio.run(c.dialer.mark_connected(cid))  # in production the LiveKit backend does this when the callee answers
    assert c.get(f"/api/dialer/calls/{cid}", headers=H("sup")).json()["state"] == "connected"
    assert c.post(f"/api/dialer/calls/{cid}/hold", json={"on": True}, headers=H("sup")).json()["held"] is True
    assert c.post(f"/api/dialer/calls/{cid}/mode", json={"mode": "human"}, headers=H("sup")).json()["mode"] == "human"
    assert c.post(f"/api/dialer/calls/{cid}/hangup", headers=H("sup")).json()["state"] == "wrap"
    assert c.post(f"/api/dialer/calls/{cid}/wrapup", json={"disposition": "Resolved"}, headers=H("sup")).json()["state"] == "ended"
    assert c.get("/api/dialer/calls/nope", headers=H("sup")).status_code == 404
    assert c.post("/api/dialer/calls", json={"to": "01811000214", "from_number": "x", "mode": "bad"}, headers=H("sup")).status_code == 422


def test_api_ask_and_ai_endpoints():
    c = client()
    r = c.post("/api/ask", json={"question": "Summarize call 1040"}, headers=H("v")).json()
    assert r["ai"] and "Late delivery" in r["text"] and r["refs"][0]["route"] == "call-1040"
    assert c.post("/api/ask", json={"question": ""}, headers=H("v")).status_code == 422
    assert c.get("/api/ai/insights", headers=H("v")).json()
    assert c.get("/api/ai/reviews/1040/suggestion", headers=H("qa")).json()["escalation"] == "late"
    assert c.get("/api/ai/reviews/9999/suggestion", headers=H("qa")).status_code == 404
    assert c.get("/api/ai/kb/gaps", headers=H("qa")).json()[0]["calls"] == 9
    assert c.post("/api/ai/prompt-review", json={"prompt": "You are Anika."}, headers=H("adm")).json()["ai"]
    assert c.post("/api/ai/wrapup", json={"transcript": [{"who": "a", "text": "hi"}], "tools": ["create_case"]}, headers=H("sup")).json()["suggested_disposition"] == "Resolved"


def test_parse_tokens_rejects_bad_role():
    with pytest.raises(ValueError):
        parse_tokens("t:root")
