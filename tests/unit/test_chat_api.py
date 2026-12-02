"""The /api/agent/chat endpoints: who may use them, what is audited, and what happens without a model key."""

import httpx

from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.chat import ChatAgent, ChatModelError, ChatSessions, ModelReply
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, FakeBackend
from agent.nlu import build_nlu
from api.app import create_app, parse_tokens

H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = "v:viewer,qa:qa,sup:supervisor,adm:admin"


class Model:
    def __init__(self, steps):
        self.steps = list(steps)

    async def step(self, system, messages, tools):
        s = self.steps.pop(0) if self.steps else "ok"
        if isinstance(s, Exception):
            raise s
        text, calls = (s, []) if isinstance(s, str) else s
        raw = ([{"type": "text", "text": text}] if text else []) + [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.args} for c in calls]
        return ModelReply(text, list(calls), raw)


def make_client(steps=None, with_factory=True, sessions=None):
    crm, data = MemoryAdapter(), MemorySources()
    made = []

    def factory(phone, dry_run=True, outbound=False):
        a = ChatAgent(crm, Model(steps if steps is not None else ["hello"]), phone=phone, dry_run=dry_run, outbound=outbound, nlu=build_nlu({}))
        made.append(a)
        return a
    app = create_app(crm=crm, data=data, llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens(TOKENS),
                     chat_factory=factory if with_factory else None, chat_sessions=sessions)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t"), data, made


async def test_without_a_model_key_the_page_is_told_what_to_do_and_start_is_503():
    c, _, _ = make_client(with_factory=False)
    info = (await c.get("/api/agent/chat", headers=H("sup"))).json()
    assert info["available"] is False and "Integrations" in info["message"]
    r = await c.post("/api/agent/chat", json={"phone": "01711000101"}, headers=H("sup"))
    assert r.status_code == 503 and "Integrations" in r.json()["detail"]


async def test_only_supervisors_and_up_may_talk_to_the_agent():
    c, _, _ = make_client()
    for t in ("v", "qa"):
        assert (await c.post("/api/agent/chat", json={"phone": "01711000101"}, headers=H(t))).status_code == 403
    assert (await c.post("/api/agent/chat", json={"phone": "01711000101"})).status_code == 401
    assert (await c.post("/api/agent/chat", json={"phone": "01711000101"}, headers=H("sup"))).status_code == 200


async def test_start_say_and_end_a_conversation():
    c, _, made = make_client(["Hello, how can I help?", "Of course."])
    r = (await c.post("/api/agent/chat", json={"phone": "01711000101"}, headers=H("sup"))).json()
    assert r["reply"].startswith("Hello") and r["state"]["dry_run"] is True and r["id"]
    s = await c.post(f"/api/agent/chat/{r['id']}", json={"text": "I need help"}, headers=H("sup"))
    assert s.status_code == 200 and s.json()["reply"] == "Of course."
    assert (await c.delete(f"/api/agent/chat/{r['id']}", headers=H("sup"))).status_code == 200
    assert (await c.post(f"/api/agent/chat/{r['id']}", json={"text": "hi"}, headers=H("sup"))).status_code == 404


async def test_a_conversation_that_writes_for_real_needs_an_admin():
    c, _, _ = make_client()
    body = {"phone": "01711000101", "dry_run": False}
    assert (await c.post("/api/agent/chat", json=body, headers=H("sup"))).status_code == 403
    r = await c.post("/api/agent/chat", json=body, headers=H("adm"))
    assert r.status_code == 200 and r.json()["state"]["dry_run"] is False


async def test_starting_is_audited_with_the_number_masked_and_ending_by_handoff_too():
    c, data, _ = make_client(["hello"])
    r = (await c.post("/api/agent/chat", json={"phone": "+8801711000101"}, headers=H("sup"))).json()
    await c.post(f"/api/agent/chat/{r['id']}", json={"text": "I will sue you and call my lawyer"}, headers=H("sup"))
    rows = (await c.get("/api/audit", headers=H("adm"))).json()
    actions = [x["action"] for x in rows]
    assert "chat.start" in actions and "chat.end" in actions
    assert "1711000101" not in str(rows)  # the full number is never written


async def test_model_trouble_is_a_502_with_a_plain_message_and_leaves_no_open_conversation():
    sessions = ChatSessions()
    c, _, _ = make_client([ChatModelError("the model service answered 401 (check ANTHROPIC_API_KEY)")], sessions=sessions)
    r = await c.post("/api/agent/chat", json={"phone": "01711000101"}, headers=H("sup"))
    assert r.status_code == 502 and "401" in r.json()["detail"] and not sessions._s


async def test_too_many_open_conversations_is_a_429():
    c, _, _ = make_client(["hi"] * 5, sessions=ChatSessions(limit=1))
    assert (await c.post("/api/agent/chat", json={"phone": "01711000101"}, headers=H("sup"))).status_code == 200
    assert (await c.post("/api/agent/chat", json={"phone": "01711000102"}, headers=H("sup"))).status_code == 429


async def test_bad_input_is_rejected():
    c, _, _ = make_client()
    assert (await c.post("/api/agent/chat", json={"phone": ""}, headers=H("sup"))).status_code == 422
    r = (await c.post("/api/agent/chat", json={"phone": "01711000101"}, headers=H("sup"))).json()
    assert (await c.post(f"/api/agent/chat/{r['id']}", json={"text": "x" * 3000}, headers=H("sup"))).status_code == 422
