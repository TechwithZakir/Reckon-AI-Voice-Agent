"""Phone lines managed from the console: validation, applying to LiveKit, failover and out-of-service behaviour, health, and the endpoints."""
import asyncio
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from conftest import DSN, pg_schema
from cryptography.fernet import Fernet

from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.appstore import MemoryAppStore
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, DialRefused, FakeBackend, LazyLiveKitBackend, LiveKitBackend, OutboundCall
from agent.integrations import SecretBox
from agent.lines import FAIL_STREAK, LineError, LineSecrets, LineService, MemoryLineStore, PgLineStore, classify, clean
from api.app import create_app, parse_tokens

H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = "v:viewer,qa:qa,sup:supervisor,adm:admin"
OUT = {"kind": "outbound", "name": "Local carrier", "caller_id": "+880 2 5555 0100", "address": "sip.local.example:5060", "username": "acct", "priority": 1, "numbers": []}
IN = {"kind": "inbound", "name": "Main line", "numbers": ["+8802555500100"], "allowed_addresses": ["203.0.113.10"]}


# ---------- a stand-in for LiveKit ----------
class FakeSip:
    def __init__(self):
        self.log, self.n, self.fail_on, self.trunks, self.rules = [], 0, set(), {}, {}

    def _id(self, p):
        self.n += 1
        return f"{p}_{self.n}"

    async def create_sip_outbound_trunk(self, req):
        if req.trunk.name in self.fail_on:
            raise RuntimeError("refused")
        i = self._id("ST_out")
        self.trunks[i] = req.trunk
        self.log.append(("create_out", i, req.trunk.name, list(req.trunk.numbers), req.trunk.auth_password))
        return SimpleNamespace(sip_trunk_id=i)

    async def create_sip_inbound_trunk(self, req):
        i = self._id("ST_in")
        self.trunks[i] = req.trunk
        self.log.append(("create_in", i, req.trunk.name, list(req.trunk.numbers), list(req.trunk.allowed_addresses)))
        return SimpleNamespace(sip_trunk_id=i)

    async def update_sip_outbound_trunk(self, tid, info):
        if tid not in self.trunks:
            raise RuntimeError("not found")
        self.trunks[tid] = info
        self.log.append(("update_out", tid, info.name))

    update_sip_inbound_trunk = update_sip_outbound_trunk

    async def create_sip_dispatch_rule(self, req):
        i = self._id("SDR")
        self.rules[i] = req.dispatch_rule
        self.log.append(("create_rule", i, list(req.dispatch_rule.trunk_ids)))
        return SimpleNamespace(sip_dispatch_rule_id=i)

    async def update_sip_dispatch_rule(self, rid, rule):
        if rid not in self.rules:
            raise RuntimeError("not found")
        self.log.append(("update_rule", rid))

    async def delete_sip_dispatch_rule(self, req):
        self.rules.pop(req.sip_dispatch_rule_id, None)
        self.log.append(("delete_rule", req.sip_dispatch_rule_id))

    async def delete_sip_trunk(self, req):
        self.trunks.pop(req.sip_trunk_id, None)
        self.log.append(("delete_trunk", req.sip_trunk_id))

    async def list_sip_outbound_trunk(self, req):
        return SimpleNamespace(items=[SimpleNamespace(sip_trunk_id=i) for i, t in self.trunks.items() if i.startswith("ST_out")])

    async def list_sip_inbound_trunk(self, req):
        return SimpleNamespace(items=[SimpleNamespace(sip_trunk_id=i) for i in self.trunks if i.startswith("ST_in")])

    async def list_sip_dispatch_rule(self, req):
        return SimpleNamespace(items=[SimpleNamespace(sip_dispatch_rule_id=i) for i in self.rules])


class FakeLk:
    def __init__(self, sip):
        self.sip = sip

    async def aclose(self):
        pass


class Clock:
    def __init__(self):
        self.now = datetime.now(timezone.utc)  # a fixed date goes stale: the 24-hour health window is measured against the real clock in Postgres

    def __call__(self):
        return self.now


def service(configured=True, store=None):
    sip = FakeSip()
    clock = Clock()
    box = SecretBox(key=Fernet.generate_key())
    app_store = MemoryAppStore()
    svc = LineService(store or MemoryLineStore(), LineSecrets(app_store, box), lambda: FakeLk(sip), clock, configured=lambda: configured)
    svc.sip, svc.clock_obj, svc.app_store = sip, clock, app_store
    return svc


# ---------- validation ----------
def test_a_good_outbound_and_inbound_line_are_accepted_and_tidied():
    o = clean({**OUT, "numbers": ["+880 2 5555 0101", "+880 2 5555 0101"], "name": "  Local carrier "})
    assert o["name"] == "Local carrier" and o["numbers"] == ["+880 2 5555 0101"] and o["priority"] == 1 and o["allowed_addresses"] == []
    i = clean(IN)
    assert i["numbers"] == ["+8802555500100"] and i["caller_id"] == "" and i["address"] == ""


@pytest.mark.parametrize("bad", [{"caller_id": "call me"}, {"caller_id": "1"}, {"address": "sip carrier.com"}, {"address": "x"}, {"priority": 0}, {"priority": 12}, {"priority": "high"}, {"name": ""},
                                 {"numbers": ["abc"]}, {"name": "x" * 70}])
def test_bad_outbound_values_are_refused_with_a_reason(bad):
    with pytest.raises(LineError) as e:
        clean({**OUT, **bad})
    assert e.value.status == 422 and e.value.message


@pytest.mark.parametrize("bad", [{"numbers": []}, {"numbers": ["+88"]}, {"allowed_addresses": ["not an ip!"]}])
def test_bad_inbound_values_are_refused(bad):
    with pytest.raises(LineError):
        clean({**IN, **bad})
    with pytest.raises(LineError):
        clean({"kind": "sideways", "name": "x"})


def test_a_sip_busy_or_no_answer_is_the_customers_side_and_anything_else_is_the_line():
    assert classify("twirp error unknown: sip status: 486 Busy Here") == "unanswered"
    assert classify("sip status 603") == "unanswered" and classify("SIP status: 480") == "unanswered"
    assert classify("sip status: 503 service unavailable") == "line" and classify("connection refused") == "line" and classify("") == "line"


# ---------- apply to LiveKit ----------
async def test_apply_creates_the_trunks_and_the_rule_sends_the_password_but_never_previews_it_and_remembers_the_ids():
    s = service()
    out = await s.create(OUT, "adm", "carrier-secret")
    inb = await s.create(IN, "adm")
    plan = await s.preview()
    first_out = next(p for p in plan if p["kind"] == "outbound")
    assert first_out["action"] == "create the LiveKit outbound trunk" and "carrier-secret" not in str(plan) and first_out["details"]["password_saved"] is True
    report = await s.apply("adm")
    assert all(r["ok"] for r in report)
    created = {x[0]: x for x in s.sip.log}
    assert created["create_out"][3] == ["+88025555010" + "0"] and created["create_out"][4] == "carrier-secret"  # the caller ID is sent in international form
    assert created["create_in"][3] == ["+8802555500100"] and created["create_in"][4] == ["203.0.113.10"]
    out2, in2 = await s.store.get(out.id), await s.store.get(inb.id)
    assert out2.trunk_id.startswith("ST_out") and in2.trunk_id.startswith("ST_in") and in2.rule_id.startswith("SDR")
    assert ("create_rule", in2.rule_id, [in2.trunk_id]) in s.sip.log
    assert all(p["action"].startswith("update") for p in await s.preview() if "trunk" in p["action"])


async def test_applying_again_updates_what_exists_and_recreates_what_livekit_lost():
    s = service()
    out = await s.create(OUT, "adm")
    await s.apply("adm")
    tid = (await s.store.get(out.id)).trunk_id
    await s.update(out.id, {"address": "sip.other.example"}, "adm")
    await s.apply("adm")
    assert ("update_out", tid, "Local carrier") in s.sip.log and s.sip.trunks[tid].address == "sip.other.example"
    s.sip.trunks.clear()  # someone deleted it in LiveKit
    r = await s.apply("adm")
    new = (await s.store.get(out.id)).trunk_id
    assert r[0]["ok"] and new != tid and "Created" in r[0]["message"]


async def test_one_line_refused_by_livekit_is_reported_and_the_others_still_go_through():
    s = service()
    await s.create({**OUT, "name": "Bad carrier"}, "adm")
    await s.create({**OUT, "name": "Good carrier", "priority": 2}, "adm")
    s.sip.fail_on = {"Bad carrier"}
    r = await s.apply("adm")
    assert [(x["name"], x["ok"]) for x in r] == [("Bad carrier", False), ("Good carrier", True)] and "refused this line" in r[0]["message"]


async def test_an_inbound_line_open_to_any_address_needs_an_explicit_yes_and_livekit_must_be_set_up():
    s = service()
    await s.create({**IN, "allowed_addresses": []}, "adm")
    with pytest.raises(LineError) as e:
        await s.apply("adm")
    assert e.value.status == 409 and "any address" in e.value.message
    assert all(r["ok"] for r in await s.apply("adm", allow_open_inbound=True))
    with pytest.raises(LineError) as e:
        await service(configured=False).apply("adm")
    assert e.value.status == 503 and "Integrations" in e.value.message


async def test_passwords_are_encrypted_at_rest_and_never_part_of_the_public_view():
    s = service()
    ln = await s.create(OUT, "adm", "carrier-secret")
    stored = (await s.app_store.secrets())[LineSecrets.name(ln.id)]
    assert "carrier-secret" not in stored and await s.secrets.get(ln.id) == "carrier-secret"
    pub = (await s.public())[0]
    assert pub["has_password"] is True and "carrier-secret" not in str(pub) and "password" not in {k for k in pub if k != "has_password"}
    await s.set_password(ln.id, "", "adm")
    assert (await s.public())[0]["has_password"] is False


# ---------- failover order and out of service ----------
async def applied(s, **extra):
    ln = await s.create({**OUT, **extra}, "adm")
    await s.apply("adm")
    return await s.store.get(ln.id)


async def test_lines_with_the_same_caller_id_are_tried_in_priority_order_and_disabled_ones_are_skipped():
    s = service()
    a = await applied(s, name="Backup", priority=2)
    b = await applied(s, name="Primary", priority=1)
    trunks, down = await s.trunk_state()
    assert trunks == {"+880 2 5555 0100": [b.trunk_id, a.trunk_id]} and down == set()
    await s.set_service(b.id, False, "adm")
    trunks, down = await s.trunk_state()
    assert trunks == {"+880 2 5555 0100": [a.trunk_id]}
    await s.set_service(a.id, False, "adm")
    trunks, down = await s.trunk_state()
    assert trunks == {} and down == {"+880 2 5555 0100"}


async def test_the_config_file_trunks_fill_in_but_a_console_line_for_the_same_caller_id_wins():
    s = service()
    ln = await applied(s)
    yaml = {"+880 2 5555 0100": "ST_old", "+880 9 9999 9999": ["ST_a", "ST_b"], "+880 1 1111 1111": "ST_replace_me"}
    trunks, down = await s.trunk_state(yaml)
    assert trunks == {"+880 2 5555 0100": [ln.trunk_id], "+880 9 9999 9999": ["ST_a", "ST_b"]}


async def test_taking_an_outbound_line_out_of_service_says_who_covers_for_it():
    s = service()
    a = await applied(s, name="Primary")
    b = await applied(s, name="Backup", priority=2)
    _, note = await s.set_service(a.id, False, "adm")
    assert "Backup" in note and not (await s.store.get(a.id)).enabled
    _, note = await s.set_service(b.id, False, "adm")
    assert "refused" in note
    ln, note = await s.set_service(a.id, True, "adm")
    assert ln.enabled and note == ""


async def test_taking_an_inbound_line_out_of_service_removes_its_rule_and_bringing_it_back_restores_it():
    s = service()
    ln = await s.create(IN, "adm")
    await s.apply("adm")
    rule = (await s.store.get(ln.id)).rule_id
    _, note = await s.set_service(ln.id, False, "adm")
    assert ("delete_rule", rule) in s.sip.log and (await s.store.get(ln.id)).rule_id == "" and "no longer answers" in note
    _, note = await s.set_service(ln.id, True, "adm")
    assert (await s.store.get(ln.id)).rule_id != "" and "answers on this line again" in note
    s2 = service(configured=False)
    other = await s2.create(IN, "adm")
    _, note = await s2.set_service(other.id, False, "adm")
    assert "LiveKit is not set up" in note


async def test_deleting_a_line_removes_it_from_livekit_and_its_password_and_says_so_when_livekit_cannot():
    s = service()
    ln = await applied(s)
    await s.secrets.put(ln.id, "pw", "adm")
    notes = await s.delete(ln.id, "adm")
    assert ("delete_trunk", ln.trunk_id) in s.sip.log and "LiveKit too" in notes[0] and await s.store.get(ln.id) is None and not await s.secrets.has(ln.id)
    s2 = service()
    keep = await applied(s2)

    async def boom(req):
        raise RuntimeError("down")
    s2.sip.delete_sip_trunk = boom
    assert "by hand" in (await s2.delete(keep.id, "adm"))[0] and await s2.store.get(keep.id) is None


async def test_verify_compares_the_console_with_livekit():
    s = service()
    ln = await applied(s)
    inb = await s.create(IN, "adm")
    before = {r["name"]: r for r in await s.verify()}
    assert before["Main line"]["ok"] is False and "Not applied" in before["Main line"]["message"] and before["Local carrier"]["ok"] is True
    await s.apply("adm")
    r = {x["name"]: x for x in await s.verify()}
    assert r["Local carrier"]["ok"] and r["Main line"]["ok"]
    s.sip.rules.clear()
    assert "rule that sends calls" in {x["name"]: x for x in await s.verify()}["Main line"]["message"]
    s.sip.trunks.pop(ln.trunk_id)
    assert "does not have this trunk" in {x["name"]: x for x in await s.verify()}["Local carrier"]["message"]
    assert inb.id


# ---------- health ----------
async def test_three_line_errors_in_a_row_mark_a_line_failing_but_customers_not_answering_do_not():
    s = service()
    ln = await applied(s)
    for _ in range(5):
        await s.record_attempt(ln.trunk_id, False, "sip status: 486 busy")
    h = (await s.public())[0]["health"]
    assert h["unanswered"] == 5 and h["line_errors"] == 0 and not h["failing"]
    for _ in range(FAIL_STREAK):
        await s.record_attempt(ln.trunk_id, False, "sip status: 503 unavailable")
    h = (await s.public())[0]["health"]
    assert h["failing"] and h["line_errors"] == FAIL_STREAK and "503" in h["last_error"]
    down = await s.down_summary()
    assert down[0]["state"] == "failing" and down[0]["name"] == "Local carrier"
    await s.record_attempt(ln.trunk_id, True)
    assert not (await s.public())[0]["health"]["failing"] and await s.down_summary() == []


async def test_a_failure_streak_older_than_half_an_hour_no_longer_counts():
    s = service()
    ln = await applied(s)
    for _ in range(FAIL_STREAK):
        await s.record_attempt(ln.trunk_id, False, "sip status: 503")
    s.clock_obj.now += timedelta(minutes=31)
    assert not (await s.public())[0]["health"]["failing"]


async def test_out_of_service_lines_appear_in_the_banner_summary_with_their_cover():
    s = service()
    a = await applied(s, name="Primary")
    await applied(s, name="Backup", priority=2)
    await s.set_service(a.id, False, "adm")
    d = await s.down_summary()
    assert d == [{"id": a.id, "name": "Primary", "kind": "outbound", "caller_id": "+880 2 5555 0100", "state": "out_of_service", "covered_by": ["Backup"]}]


# ---------- the dialer ----------
async def test_a_call_from_a_caller_id_whose_lines_are_all_out_of_service_is_refused_plainly(monkeypatch):
    monkeypatch.setenv("LIVEKIT_URL", "wss://x")
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    s = service()
    ln = await applied(s)
    await s.set_service(ln.id, False, "adm")
    backend = LazyLiveKitBackend(lambda: s.trunk_state({}))
    call = OutboundCall("out-1", "+8801711000101", "+880 2 5555 0100", "ai", None, datetime.now(timezone.utc))
    with pytest.raises(DialRefused) as e:
        await backend.start(call, {})
    assert e.value.reason == "line_out_of_service"
    other = OutboundCall("out-2", "+8801711000101", "+880 9 0000 0000", "ai", None, datetime.now(timezone.utc))
    with pytest.raises(DialRefused) as e:
        await backend.start(other, {})
    assert e.value.reason == "no_trunk_for_caller_id"


async def test_a_failed_first_line_fails_over_to_the_next_and_every_attempt_is_recorded(monkeypatch):
    import livekit.api as lkapi
    tried = []

    class Sip:
        async def create_sip_participant(self, req):
            tried.append(req.sip_trunk_id)
            if req.sip_trunk_id == "ST_primary":
                raise RuntimeError("sip status: 503 unavailable")
    monkeypatch.setattr(lkapi, "LiveKitAPI", lambda *a, **k: SimpleNamespace(sip=Sip(), aclose=_noop))
    attempts, answered = [], []

    async def on_attempt(trunk, ok, err):
        attempts.append((trunk, ok, classify(err) if not ok else ""))
    b = LiveKitBackend("wss://x", "k", "s", {"+880 2": ["ST_primary", "ST_backup"]}, on_attempt=on_attempt)
    b.bind(lambda cid: answered.append(cid), lambda cid: None)
    call = OutboundCall("out-1", "+8801711000101", "+880 2", "ai", None, datetime.now(timezone.utc))
    call.room = "out-1"
    await b._dial(call, ["ST_primary", "ST_backup"])
    assert tried == ["ST_primary", "ST_backup"] and answered == ["out-1"] and attempts == [("ST_primary", False, "line"), ("ST_backup", True, "")]


async def _noop():
    return None


# ---------- endpoints ----------
def make(configured=False, keys=None):
    store = MemoryAppStore()
    box = SecretBox(key=Fernet.generate_key())
    sip = FakeSip()
    svc = LineService(MemoryLineStore(), LineSecrets(store, box), lambda: FakeLk(sip), configured=lambda: configured)
    crm = MemoryAdapter()
    policy = DialPolicy(window=(time(0, 0), time(23, 59, 59)))
    app = create_app(crm=crm, data=MemorySources(seed=False), llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), policy), tokens=parse_tokens(TOKENS), appstore=store, lines=svc,
                     config={"dialer": {"trunks": {"+880 9 YAML": "ST_yaml"}}})
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t"), svc, policy, sip


async def test_lines_can_be_read_by_a_supervisor_but_only_an_admin_changes_them():
    c, _, _, _ = make()
    assert (await c.get("/api/lines", headers=H("qa"))).status_code == 403 and (await c.get("/api/lines", headers=H("sup"))).status_code == 200
    for method, path, body in (("post", "/api/lines", OUT), ("post", "/api/lines/apply", {}), ("get", "/api/lines/preview", None), ("post", "/api/lines/verify", None)):
        r = await getattr(c, method)(path, headers=H("sup"), **({"json": body} if body is not None else {}))
        assert r.status_code == 403, path
    assert (await c.post("/api/lines", json=OUT, headers=H("adm"))).status_code == 201


async def test_creating_editing_and_deleting_a_line_over_the_api_never_returns_or_logs_the_password_and_keeps_the_dialer_policy_current():
    c, _, policy, _ = make()
    r = await c.post("/api/lines", json={**OUT, "password": "SUPERSECRET"}, headers=H("adm"))
    lid = r.json()["id"]
    assert r.json()["has_password"] is True and "SUPERSECRET" not in r.text
    assert "+880 2 5555 0100" in policy.allowed_from and "+880 9 YAML" in policy.allowed_from
    assert (await c.put(f"/api/lines/{lid}", json={**OUT, "name": "Renamed"}, headers=H("adm"))).json()["name"] == "Renamed"
    assert "SUPERSECRET" not in (await c.get("/api/lines", headers=H("sup"))).text
    assert (await c.put(f"/api/lines/{lid}/password", json={"password": "NEWSECRET"}, headers=H("adm"))).status_code == 200
    assert (await c.post("/api/lines", json={**OUT, "caller_id": "nope"}, headers=H("adm"))).status_code == 422
    assert (await c.put("/api/lines/999", json=OUT, headers=H("adm"))).status_code == 404
    audit = str((await c.get("/api/audit", headers=H("adm"))).json())
    assert "lines.create" in audit and "SUPERSECRET" not in audit and "NEWSECRET" not in audit
    assert (await c.delete(f"/api/lines/{lid}", headers=H("adm"))).status_code == 200
    assert "+880 2 5555 0100" not in policy.allowed_from


async def test_apply_and_verify_say_plainly_when_livekit_is_not_set_up_and_work_when_it_is():
    c, _, _, sip = make(configured=False)
    await c.post("/api/lines", json=OUT, headers=H("adm"))
    for path in ("/api/lines/apply", "/api/lines/verify"):
        r = await c.post(path, json={}, headers=H("adm"))
        assert r.status_code == 503 and "Integrations" in r.json()["detail"]
    c2, _, _, sip2 = make(configured=True)
    await c2.post("/api/lines", json=OUT, headers=H("adm"))
    assert [x["ok"] for x in (await c2.post("/api/lines/apply", json={}, headers=H("adm"))).json()["report"]] == [True]
    assert (await c2.post("/api/lines/verify", headers=H("adm"))).json()["report"][0]["ok"] is True
    assert any(x[0] == "create_out" for x in sip2.log)
    await c2.post("/api/lines", json={**IN, "allowed_addresses": []}, headers=H("adm"))
    assert (await c2.post("/api/lines/apply", json={}, headers=H("adm"))).status_code == 409
    assert (await c2.post("/api/lines/apply", json={"allow_open_inbound": True}, headers=H("adm"))).status_code == 200


async def test_taking_a_line_out_of_service_is_audited_reaches_the_numbers_page_and_the_banner_summary():
    c, svc, _, _ = make(configured=True)
    a = (await c.post("/api/lines", json={**OUT, "name": "Primary"}, headers=H("adm"))).json()["id"]
    await c.post("/api/lines", json={**OUT, "name": "Backup", "priority": 2}, headers=H("adm"))
    await c.post("/api/lines/apply", json={}, headers=H("adm"))
    r = (await c.post(f"/api/lines/{a}/service", json={"enabled": False}, headers=H("adm"))).json()
    assert r["line"]["enabled"] is False and "Backup" in r["note"]
    nums = (await c.get("/api/ops/numbers", headers=H("sup"))).json()
    assert [x["caller_id"] for x in nums["caller_ids"]] == ["+880 2 5555 0100", "+880 9 YAML"] and nums["caller_ids_down"] == []  # Backup still covers
    status = (await c.get("/api/lines/status", headers=H("sup"))).json()
    assert status[0]["state"] == "out_of_service" and status[0]["covered_by"] == ["Backup"]
    assert any(x["action"] == "lines.out_of_service" for x in (await c.get("/api/audit", headers=H("adm"))).json())
    b = next(x for x in await svc.store.list() if x.name == "Backup")
    await c.post(f"/api/lines/{b.id}/service", json={"enabled": False}, headers=H("adm"))
    assert (await c.get("/api/ops/numbers", headers=H("sup"))).json()["caller_ids_down"] == ["+880 2 5555 0100"]


async def test_readiness_counts_an_enabled_inbound_line_as_phone_numbers_set_up():
    c, _, _, _ = make()
    item = lambda r: next(i for i in r.json()["items"] if i["id"] == "numbers")
    assert not item(await c.get("/api/ops/readiness", headers=H("v")))["ok"]
    await c.post("/api/lines", json=IN, headers=H("adm"))
    assert item(await c.get("/api/ops/readiness", headers=H("v")))["ok"]


async def test_other_servers_without_managed_lines_answer_not_implemented():
    crm = MemoryAdapter()
    app = create_app(crm=crm, data=MemorySources(), llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens(TOKENS))
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    assert (await c.get("/api/lines", headers=H("sup"))).status_code == 501 and (await c.get("/api/lines/status", headers=H("sup"))).json() == []


# ---------- Postgres ----------
async def test_lines_and_dial_attempts_round_trip_through_postgres():
    if not DSN:
        pytest.skip("set TEST_PG_DSN")
    async with pg_schema() as pool:
        s = service(store=PgLineStore(pool))
        a = await s.create(OUT, "adm", "pw")
        await s.create(IN, "adm")
        await s.apply("adm")
        got = await s.store.get(a.id)
        assert got.trunk_id.startswith("ST_out") and got.numbers == [] and got.priority == 1 and got.enabled
        await s.set_service(a.id, False, "adm")
        assert not (await s.store.get(a.id)).enabled
        for _ in range(FAIL_STREAK):
            await s.record_attempt(got.trunk_id, False, "sip status: 503")
        s.clock_obj.now = datetime.now(timezone.utc)
        assert [x["health"]["line_errors"] for x in await s.public() if x["kind"] == "outbound"] == [FAIL_STREAK]
        trunks, down = await s.trunk_state()
        assert trunks == {} and down == {"+880 2 5555 0100"}
        await s.delete(a.id, "adm")
        assert [ln.kind for ln in await s.store.list()] == ["inbound"]
    await asyncio.sleep(0)
