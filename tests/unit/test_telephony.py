"""Telephony wiring without a LiveKit server: real livekit-api request and signature classes, fake network."""
import asyncio
import base64
import hashlib
import json
from datetime import datetime, time, timezone

import httpx
import pytest
from livekit import api

from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, DialRefused, Dialer, LiveKitBackend
from api.app import create_app, parse_tokens

KEY, SECRET = "devkey", "s" * 40
NOON = datetime(2026, 11, 25, 6, 0, tzinfo=timezone.utc)


class FakeLK:
    """Stands in for livekit.api.LiveKitAPI and records the real protobuf requests it is given."""
    sent: list = []
    fail_trunks: set = set()
    answer_delay = 0.0

    def __init__(self, *a):
        class Dispatch:
            async def create_dispatch(self, req): FakeLK.sent.append(("dispatch", req))
        class Sip:
            async def create_sip_participant(self, req):
                FakeLK.sent.append(("sip", req))
                await asyncio.sleep(FakeLK.answer_delay)
                if req.sip_trunk_id in FakeLK.fail_trunks:
                    raise RuntimeError("carrier said no")
        class Room:
            async def delete_room(self, req): FakeLK.sent.append(("delete_room", req))
            async def send_data(self, req): FakeLK.sent.append(("send_data", req))
        self.agent_dispatch, self.sip, self.room = Dispatch(), Sip(), Room()

    async def aclose(self): pass


@pytest.fixture
def lk(monkeypatch):
    FakeLK.sent, FakeLK.fail_trunks, FakeLK.answer_delay = [], set(), 0.0
    monkeypatch.setattr(api, "LiveKitAPI", FakeLK)
    return FakeLK


def make(trunks, mode="ai"):
    be = LiveKitBackend("ws://lk", KEY, SECRET, trunks)
    d = Dialer(MemoryAdapter(), be, DialPolicy(window=(time(0, 0), time(23, 59, 59))), clock=lambda: NOON)
    return d, be


async def settle(be):
    await asyncio.gather(*be._tasks)


async def test_answered_call_is_marked_connected_and_the_agent_is_dispatched(lk):
    d, be = make({"+880 2 5555 0100": "ST_local"})
    c = await d.start("01711000101", "+880 2 5555 0100", "ai", "sup")
    assert c.state == "dialing"  # start() returns at once; the call is dialed in the background
    await settle(be)
    assert c.state == "connected" and c.connected_at
    kinds = [k for k, _ in lk.sent]
    assert kinds == ["dispatch", "sip"]
    disp, sip = lk.sent[0][1], lk.sent[1][1]
    assert disp.agent_name == "voice-agent" and disp.room == c.id and json.loads(disp.metadata)["call_id"] == c.id
    assert sip.sip_trunk_id == "ST_local" and sip.sip_call_to == "+8801711000101" and sip.room_name == c.id
    assert sip.wait_until_answered and sip.participant_identity == f"callee-{c.id}" and sip.ringing_timeout.seconds == 40


async def test_human_mode_dials_without_dispatching_the_agent(lk):
    d, be = make({"x": "ST_local"})
    await d.start("01711000101", "x", "human", "sup")
    await settle(be)
    assert [k for k, _ in lk.sent] == ["sip"]


async def test_failover_tries_the_next_trunk_and_stops_at_the_first_that_answers(lk):
    d, be = make({"x": ["ST_local", "ST_twilio"]})
    lk.fail_trunks = {"ST_local"}
    c = await d.start("01711000101", "x", "ai", "sup")
    await settle(be)
    assert [r.sip_trunk_id for k, r in lk.sent if k == "sip"] == ["ST_local", "ST_twilio"] and c.state == "connected"


async def test_every_trunk_failing_ends_the_call_as_no_answer(lk):
    d, be = make({"x": ["ST_local", "ST_twilio"]})
    lk.fail_trunks = {"ST_local", "ST_twilio"}
    c = await d.start("01711000101", "x", "ai", "sup")
    await settle(be)
    assert c.state == "ended" and c.disposition == "No answer"


async def test_unknown_caller_id_is_refused_before_anything_is_sent(lk):
    d, be = make({"x": "ST_local"})
    d.policy.allowed_from = set()
    with pytest.raises(DialRefused) as e:
        await d.start("01711000101", "not-configured", "ai", "sup")
    assert e.value.reason == "no_trunk_for_caller_id" and lk.sent == []


async def test_hangup_and_control_use_the_real_request_types(lk):
    d, be = make({"x": "ST_local"})
    c = await d.start("01711000101", "x", "ai", "sup")
    await settle(be)
    await d.set_mode(c.id, "human", "sup")
    await d.hangup(c.id, "sup")
    data = next(r for k, r in lk.sent if k == "send_data")
    assert data.topic == "control" and json.loads(data.data) == {"cmd": "pause_agent", "value": True}
    assert any(k == "delete_room" and r.room == c.id for k, r in lk.sent) and c.state == "wrap"


# ---------- signed webhook ----------
def signed(body: str, secret=SECRET) -> str:
    return api.AccessToken(KEY, secret).with_sha256(base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()).to_jwt()


def event(name, room, identity=""):
    return json.dumps({"event": name, "room": {"name": room}, "participant": {"identity": identity}, "id": "EV_1", "createdAt": 1})


@pytest.fixture
async def hook():
    d = Dialer(MemoryAdapter(), type("B", (), {"start": lambda s, c, m: asyncio.sleep(0), "hangup": None, "control": None})(),
               DialPolicy(window=(time(0, 0), time(23, 59, 59))), clock=lambda: NOON)
    rx = api.WebhookReceiver(api.TokenVerifier(KEY, SECRET))

    def verify(body, auth):
        e = rx.receive(body, auth)
        return {"event": e.event, "room": e.room.name, "identity": e.participant.identity}
    app = create_app(crm=d.crm, data=MemorySources(), llm=StubLlm(), dialer=d, tokens=parse_tokens("t:admin"), webhook_verifier=verify)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        c.dialer = d
        yield c


async def post(c, body, auth):
    return await c.post("/webhooks/livekit", content=body, headers={"Authorization": auth, "Content-Type": "application/webhook+json"})


async def test_webhook_rejects_missing_forged_and_tampered_signatures(hook):
    call = await hook.dialer.start("01711000101", "x", "ai", "sup")
    body = event("room_finished", call.id)
    assert (await post(hook, body, "")).status_code == 401
    assert (await post(hook, body, signed(body, secret="w" * 40))).status_code == 401  # signed with another secret
    assert (await post(hook, body.replace(call.id, "other"), signed(body))).status_code == 401  # body changed after signing
    assert (await hook.dialer.get(call.id)).state == "dialing"
    assert (await post(hook, body, signed(body))).status_code == 200 and (await hook.dialer.get(call.id)).state == "ended"


async def test_webhook_is_off_until_a_verifier_is_configured():
    d = Dialer(MemoryAdapter(), type("B", (), {"start": lambda s, c, m: asyncio.sleep(0)})(), DialPolicy(), clock=lambda: NOON)
    app = create_app(crm=d.crm, data=MemorySources(), llm=StubLlm(), dialer=d, tokens={})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.post("/webhooks/livekit", content="{}")).status_code == 503


async def test_callee_leaving_a_connected_call_moves_it_to_wrapup_but_the_agent_leaving_does_not(hook):
    call = await hook.dialer.start("01711000101", "x", "ai", "sup")
    await hook.dialer.mark_connected(call.id)
    left_agent = event("participant_left", call.id, "agent-AJ_x")
    assert (await post(hook, left_agent, signed(left_agent))).status_code == 200 and (await hook.dialer.get(call.id)).state == "connected"
    left_callee = event("participant_left", call.id, f"callee-{call.id}")
    await post(hook, left_callee, signed(left_callee))
    assert (await hook.dialer.get(call.id)).state == "wrap"


async def test_events_for_unknown_rooms_are_ignored(hook):
    body = event("room_finished", "some-inbound-room")
    assert (await post(hook, body, signed(body))).status_code == 200
