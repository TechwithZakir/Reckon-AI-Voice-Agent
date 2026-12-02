"""Business hours and routing, live call controls, the test set, carrier statistics and analytics extras. Memory always; Postgres where it matters and TEST_PG_DSN is set."""
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import httpx
import jwt
import pytest
from conftest import DSN, pg_schema

from agent.ai.analytics import build_extras
from agent.ai.llm import StubLlm
from agent.ai.sources import LiveRow, MemorySources
from agent.appsettings import DEFAULTS, SettingsInvalid, closed_message, closed_now, hours_summary, merge, prompt_extras, validate
from agent.chat import ChatFactory
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, FakeBackend
from agent.roomcontrol import NotConfigured, RoomControl
from api.app import create_app, parse_tokens

H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = "v:viewer,qa:qa,sup:supervisor,adm:admin"
BASE = validate(DEFAULTS)
DHAKA = ZoneInfo("Asia/Dhaka")


# ---------- business hours ----------
def test_hours_are_off_by_default_so_a_new_system_answers_at_any_time():
    assert BASE["hours"]["enabled"] is False and closed_now(BASE, datetime(2026, 11, 27, 3, 0, tzinfo=DHAKA)) is False


def test_closed_outside_the_hours_and_on_a_closed_day_in_dhaka_time():
    s = merge(BASE, {"hours": {"enabled": True}})
    assert closed_now(s, datetime(2026, 11, 29, 10, 0, tzinfo=DHAKA)) is False      # Sunday morning
    assert closed_now(s, datetime(2026, 11, 29, 18, 0, tzinfo=DHAKA)) is True       # closes at 18:00 sharp
    assert closed_now(s, datetime(2026, 11, 29, 8, 59, tzinfo=DHAKA)) is True
    assert closed_now(s, datetime(2026, 11, 27, 12, 0, tzinfo=DHAKA)) is True       # Friday
    assert closed_now(s, datetime(2026, 11, 29, 5, 0, tzinfo=timezone.utc)) is False  # 11:00 in Dhaka, given in UTC


@pytest.mark.parametrize("change", [{"hours": {"after_hours": "ignore"}}, {"hours": {"days": {"monday": {"open": True, "from": "18:00", "to": "09:00"}}}},
                                    {"hours": {"days": {"monday": {"open": True, "from": "9am", "to": "17:00"}}}}, {"routing": {"max_concurrent": -1}}, {"routing": {"max_call_minutes": 999}},
                                    {"routing": {"max_concurrent": "many"}}, {"hours": {"closed_message_en": "x" * 500}}])
def test_bad_hours_and_routing_values_are_refused(change):
    with pytest.raises(SettingsInvalid):
        merge(BASE, change)


def test_after_hours_callback_changes_the_prompt_and_the_other_policies_do_not():
    s = merge(BASE, {"hours": {"enabled": True, "after_hours": "callback"}})
    assert "closed right now" in prompt_extras(s, closed=True) and "Do not transfer" in prompt_extras(s, closed=True)
    assert "closed right now" not in prompt_extras(s, closed=False)
    assert "closed right now" not in prompt_extras(merge(s, {"hours": {"after_hours": "message"}}), closed=True)
    assert "Sunday 09:00-18:00" in hours_summary(s) and "Friday" not in hours_summary(s)


def test_the_closing_message_can_be_customised_and_has_a_standard_fallback():
    s = merge(BASE, {"hours": {"closed_message_en": "Back at nine."}})
    assert closed_message(s, "en") == "Back at nine."
    assert closed_message(BASE, "en").startswith("We are closed") and closed_message(BASE, "bn")


ALWAYS_CLOSED = {"hours": {"enabled": True, "days": {d: {"open": False} for d in ("saturday", "sunday", "monday", "tuesday", "wednesday", "thursday", "friday")}}}


class Scripted:
    def __init__(self):
        self.calls = 0

    async def step(self, system, messages, tools):
        from agent.chat import ModelReply
        self.calls += 1
        self.system = system
        return ModelReply("hello", [], [{"type": "text", "text": "hello"}])


def factory(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    f = ChatFactory({"company": "Acme"}, MemoryAdapter())
    return f


async def test_try_the_agent_follows_the_after_hours_message_policy_without_the_model(monkeypatch):
    f = factory(monkeypatch)
    s = merge(BASE, {**ALWAYS_CLOSED, "hours": {**ALWAYS_CLOSED["hours"], "after_hours": "message", "closed_message_en": "We open at nine."}, "default_language": "en"})
    a = f("01711000101", settings=s)
    a.model = Scripted()
    t = await a.start()
    assert t.reply == "We open at nine." and t.ended and a.model.calls == 0
    assert (await a.say("hello?")).ended


async def test_try_the_agent_after_hours_handoff_transfers_before_the_model(monkeypatch):
    f = factory(monkeypatch)
    a = f("01711000101", settings=merge(BASE, {**ALWAYS_CLOSED, "hours": {**ALWAYS_CLOSED["hours"], "after_hours": "handoff"}, "default_language": "en"}))
    a.model = Scripted()
    t = await a.start()
    assert t.handed_off and "colleague" in t.reply and a.model.calls == 0 and a.cs.handoff_reason == "after_hours"


async def test_try_the_agent_after_hours_callback_lets_the_model_answer_with_the_closed_instruction(monkeypatch):
    f = factory(monkeypatch)
    a = f("01711000101", settings=merge(BASE, {**ALWAYS_CLOSED, "hours": {**ALWAYS_CLOSED["hours"], "after_hours": "callback"}}))
    a.model = Scripted()
    t = await a.start()
    assert t.reply == "hello" and a.model.calls == 1 and "closed right now" in a.model.system
    b = f("01711000101", settings=BASE)  # hours off: no such instruction
    b.model = Scripted()
    await b.start()
    assert "closed right now" not in b.model.system


def test_the_voice_chosen_on_the_console_is_passed_to_the_right_plugin_parameter(monkeypatch):
    from agent.speech import tts
    seen = {}

    class Plug:
        def TTS(self, **kw):
            seen.update(kw)
            return object()
    monkeypatch.setattr(tts, "plugin", lambda name: Plug())
    monkeypatch.setenv("AZURE_SPEECH_KEY", "k")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "r")
    tts.build_tts({"tts_provider": "azure", "tts_voice": "bn-BD-PradeepNeural"})
    assert seen["voice"] == "bn-BD-PradeepNeural"
    monkeypatch.setenv("ELEVEN_API_KEY", "k")
    seen.clear()
    tts.build_tts({"tts_provider": "elevenlabs", "tts_voice": "abc123"})
    assert seen["voice_id"] == "abc123"


# ---------- live call controls ----------
class FakeRooms:
    def __init__(self, configured=True, boom=False):
        self.sent, self._configured, self.boom = [], configured, boom

    def configured(self):
        return self._configured

    async def send(self, room, payload):
        if not self._configured:
            raise NotConfigured("LiveKit is not set up. Add its URL, key and secret on the Integrations page.")
        if self.boom:
            raise RuntimeError("boom")
        self.sent.append((room, payload))

    def token(self, room, identity, name, *, speak):
        if not self._configured:
            raise NotConfigured("LiveKit is not set up. Add its URL, key and secret on the Integrations page.")
        return {"url": "wss://x", "token": f"tok:{room}:{identity}:{'speak' if speak else 'listen'}"}


def make(rooms=None, live=None, dialer_backend=None, seed=False):
    crm, data = MemoryAdapter(), MemorySources(seed=seed)
    data._live = live if live is not None else [LiveRow("c1", "Rahim", "Complaint", -0.7, False, "2026-11-29T10:00:00+00:00", [], "room-1"), LiveRow("c2", "No Room", "x", 0.0, False, "", [], "")]
    d = Dialer(crm, dialer_backend or FakeBackend(), DialPolicy(window=(time(0, 0), time(23, 59, 59))))
    app = create_app(crm=crm, data=data, llm=StubLlm(), dialer=d, tokens=parse_tokens(TOKENS), room_control=rooms or FakeRooms())
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t"), data, d


async def test_a_supervisor_can_send_a_note_take_over_hand_back_and_listen_and_the_agent_is_told_in_the_right_room():
    rooms = FakeRooms()
    c, _, _ = make(rooms)
    assert (await c.post("/api/live/c1/note", json={"note": "offer a callback"}, headers=H("sup"))).status_code == 200
    r = (await c.post("/api/live/c1/takeover", headers=H("sup"))).json()
    assert r["token"].endswith(":speak") and r["url"] == "wss://x"
    assert (await c.post("/api/live/c1/resume", headers=H("sup"))).status_code == 200
    assert (await c.post("/api/live/c1/listen", headers=H("sup"))).json()["token"].endswith(":listen")
    assert rooms.sent == [("room-1", {"cmd": "whisper", "text": "offer a callback"}), ("room-1", {"cmd": "pause_agent"}), ("room-1", {"cmd": "resume_agent"})]


async def test_live_controls_are_for_supervisors_only_and_never_expose_the_room():
    c, _, _ = make()
    for path, body in (("note", {"note": "x"}), ("takeover", None), ("resume", None), ("listen", None)):
        for tok in ("v", "qa"):
            assert (await c.post(f"/api/live/c1/{path}", json=body, headers=H(tok))).status_code == 403
    assert (await c.post("/api/live/c1/listen")).status_code == 401
    assert all("room" not in row for row in (await c.get("/api/live", headers=H("adm"))).json())


async def test_controls_say_plainly_when_the_call_is_gone_has_no_room_or_livekit_is_missing():
    c, _, _ = make()
    assert (await c.post("/api/live/nope/takeover", headers=H("sup"))).status_code == 404
    assert (await c.post("/api/live/c2/takeover", headers=H("sup"))).status_code == 409
    c2, _, _ = make(FakeRooms(configured=False))
    r = await c2.post("/api/live/c1/takeover", headers=H("sup"))
    assert r.status_code == 503 and "Integrations" in r.json()["detail"]
    c3, _, _ = make(FakeRooms(boom=True))
    assert (await c3.post("/api/live/c1/note", json={"note": "x"}, headers=H("sup"))).status_code == 502


async def test_the_audit_log_records_the_control_but_never_the_note_text():
    c, _, _ = make()
    await c.post("/api/live/c1/note", json={"note": "SECRET-NOTE-TEXT"}, headers=H("sup"))
    await c.post("/api/live/c1/takeover", headers=H("sup"))
    rows = (await c.get("/api/audit", headers=H("adm"))).json()
    assert {"live.note", "live.takeover"} <= {r["action"] for r in rows} and "SECRET-NOTE-TEXT" not in str(rows)


def test_the_tokens_really_grant_listen_only_or_speaking(monkeypatch):
    rc = RoomControl({"LIVEKIT_URL": "wss://x.livekit.cloud", "LIVEKIT_API_KEY": "devkey", "LIVEKIT_API_SECRET": "s" * 40})
    listen = jwt.decode(rc.token("room-1", "listen-ann", "Ann", speak=False)["token"], "s" * 40, algorithms=["HS256"], options={"verify_aud": False})
    speak = jwt.decode(rc.token("room-1", "staff-ann", "Ann", speak=True)["token"], "s" * 40, algorithms=["HS256"], options={"verify_aud": False})
    assert listen["video"]["room"] == "room-1" and listen["video"]["canPublish"] is False and listen["video"].get("hidden") is True
    assert speak["video"]["canPublish"] is True and not speak["video"].get("hidden")
    assert RoomControl({}).configured() is False
    with pytest.raises(NotConfigured):
        RoomControl({}).token("r", "i", "n", speak=True)


async def test_the_live_row_keeps_the_room_and_counts_other_calls_in_postgres():
    if not DSN:
        pytest.skip("set TEST_PG_DSN")
    from agent.ai.sources_pg import PgSources
    from agent.live import PgLive
    async with pg_schema() as pool:
        live, src = PgLive(pool), PgSources(pool)
        base = await live.count()
        await live.upsert("a1", "Ann", "x", 0.0, False, [], "room-a")
        await live.upsert("a1", "Ann", "y", 0.1, False, [], "")  # a refresh without a room keeps the one already known
        await live.upsert("b1", "Bob", "x", 0.0, False, [], "room-b")
        assert next(r for r in await src.live() if r.id == "a1").room == "room-a"
        assert await live.count() == base + 2 and await live.count(exclude="a1") == base + 1


# ---------- test set ----------
@pytest.fixture(params=["memory", "postgres"])
async def testset_api(request):
    crm = MemoryAdapter()
    if request.param == "memory":
        data = MemorySources()
        ctx = None
    elif not DSN:
        pytest.skip("set TEST_PG_DSN")
    else:
        from agent.ai.sources_pg import PgSources
        ctx = pg_schema()
        data = PgSources(await ctx.__aenter__())
    app = create_app(crm=crm, data=data, llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens(TOKENS), room_control=FakeRooms())
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    first = (await c.get("/api/calls", headers=H("v"))).json()[0]["id"]
    yield c, first
    if ctx:
        await ctx.__aexit__(None, None, None)


async def test_marking_calls_for_the_test_set_lists_removes_and_exports_them(testset_api):
    c, call_id = testset_api
    assert (await c.put(f"/api/testset/{call_id}", json={"note": "good handoff"}, headers=H("v"))).status_code == 403
    assert (await c.put("/api/testset/no-such-call", json={}, headers=H("qa"))).status_code == 404
    assert (await c.put(f"/api/testset/{call_id}", json={"note": "good handoff"}, headers=H("qa"))).status_code == 200
    rows = (await c.get("/api/testset", headers=H("qa"))).json()
    assert [r["call_id"] for r in rows] == [call_id] and rows[0]["note"] == "good handoff" and rows[0]["added_by"]
    ex = (await c.get("/api/testset/export", headers=H("qa"))).json()["scenarios"]
    assert ex[0]["call_id"] == call_id and "transcript" in ex[0] and ex[0]["note"] == "good handoff"
    assert (await c.delete(f"/api/testset/{call_id}", headers=H("qa"))).status_code == 200
    assert (await c.get("/api/testset", headers=H("qa"))).json() == []


# ---------- carriers ----------
async def test_carrier_statistics_count_placed_answered_and_unanswered_calls_per_line():
    c, _, d = make()
    for num in ("01711000101", "01711000102", "01711000103"):
        await d.start(num, "+880 2 5555 0100", "ai", "sup")
    calls = await d.store.recent(10)
    await d.mark_connected(calls[0].id)
    await d.mark_remote_hangup(calls[1].id)  # never answered, then ended
    r = (await c.get("/api/ops/carriers", headers=H("sup"))).json()
    line = r["lines"][0]
    assert line["caller_id"] == "+880 2 5555 0100" and line["placed"] == 3 and line["answered"] == 1 and line["unanswered"] == 1 and line["answer_rate"] == 33.3
    assert r["livekit"] is True and "inbound_24h" in r
    assert (await c.get("/api/ops/carriers", headers=H("qa"))).status_code == 403


# ---------- analytics extras ----------
def test_speech_quality_and_failure_reasons_are_counted_from_reviews_and_call_errors():
    rows = [{"lang": "bn", "p50": 1.0, "reviewed": True, "defects": ["Speech recognition error"], "crm_errors": 0, "speech_errors": 0},
            {"lang": "bn", "p50": 0.8, "reviewed": True, "defects": [], "crm_errors": 1, "speech_errors": 0},
            {"lang": "bn", "p50": None, "reviewed": False, "defects": [], "crm_errors": 0, "speech_errors": 2},
            {"lang": "en", "p50": 0.9, "reviewed": False, "defects": [], "crm_errors": 0, "speech_errors": 0}]
    x = build_extras(rows, unanswered=3)
    bn = next(q for q in x["quality"] if q["lang"] == "bn")
    assert bn["calls"] == 3 and bn["share"] == 75.0 and bn["reviewed"] == 2 and bn["asr_error_pct"] == 50.0 and bn["latency_p50_s"] == 0.9
    assert next(q for q in x["quality"] if q["lang"] == "en")["asr_error_pct"] is None  # nothing reviewed: unknown, not 0 %
    assert {f["reason"]: f["count"] for f in x["failures"]} == {"The knowledge base had no answer": 3, "Speech recognition error": 1, "The CRM did not answer": 1, "A speech service failed during the call": 1}
    assert build_extras([])["quality"] == [] and build_extras([])["failures"] == []


async def test_the_analytics_endpoint_includes_the_extras_and_the_postgres_query_agrees():
    c, _, _ = make(seed=True)
    a = (await c.get("/api/analytics?days=7", headers=H("v"))).json()
    assert "quality" in a and "failures" in a and a["quality"][0]["calls"] >= 1
    if not DSN:
        return
    from agent.ai.sources_pg import PgSources
    async with pg_schema() as pool:
        async with pool.guard() as con:
            await con.execute("INSERT INTO reviews (call_id, accuracy, tone, escalation, defects, reviewer) SELECT call_id, 3, 3, 'ok', ARRAY['Speech recognition error'], 'x' FROM calls LIMIT 1")
        x = await PgSources(pool).analytics_extras(30)
        assert x["quality"] and any(f["reason"] == "Speech recognition error" for f in x["failures"])
