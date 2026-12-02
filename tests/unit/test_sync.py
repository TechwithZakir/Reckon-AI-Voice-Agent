"""Sync from the built-in CRM to Frappe and Salesforce. Needs Postgres (TEST_PG_DSN); the outside systems are fakes."""
import json
import re
from datetime import datetime, timezone

import httpx
import pytest
from conftest import DSN, pg_schema

from agent.crm.admin import PgCrmAdmin
from agent.crm.base import CallRecord, CrmAmbiguous, CrmError, Customer
from agent.crm.builtin_pg import PgAdapter
from agent.sync import worker
from agent.sync.frappe import FrappeSink
from agent.sync.salesforce import SalesforceSink
from agent.sync.worker import Defer, Skip

pytestmark = pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN to run the sync tests")
ALL = {"call.logged", "case.created", "case.status", "case.note", "appointment.booked", "appointment.changed", "appointment.cancelled", "customer.saved"}


@pytest.fixture
async def pool():
    async with pg_schema() as p:
        yield p


async def outbox(pool):
    async with pool.guard() as con:
        return [(r["kind"], r["entity"], json.loads(r["payload"])) for r in await con.fetch("SELECT kind, entity, payload FROM sync_outbox ORDER BY id")]


async def force_due(pool):
    async with pool.guard() as con:
        await con.execute("UPDATE sync_deliveries SET next_attempt_at = now() - interval '1 second' WHERE status = 'pending'")


# ---------------------------------------------------------------- events are written with the change
async def test_every_change_writes_exactly_one_event_and_replays_write_none(pool):
    crm, admin = PgAdapter(pool, sync_events=True), PgCrmAdmin(pool, sync_events=True)
    k = await crm.create_case("C-1001", "Billing", "overcharged", "call-s1")
    await crm.create_case("C-1001", "Billing", "overcharged", "call-s1")  # replay
    await crm.add_case_note(k.id, "caller upset", "call-s1", "C-1001")
    await crm.add_case_note(k.id, "caller upset", "call-s1", "C-1001")  # replay
    a = await crm.book_appointment("C-1001", "book", "call-s2", slot_id="S-1")
    await crm.book_appointment("C-1001", "book", "call-s2", slot_id="S-1")  # replay
    await crm.book_appointment("C-1001", "reschedule", "call-s3", slot_id="S-2", appointment_id=a.id)
    await crm.book_appointment("C-1001", "cancel", "call-s4", appointment_id=a.id)
    rec = CallRecord("call-s1", datetime.now(timezone.utc), 61, "+8801711000101", "C-1001", "bn", "resolved", summary="done", transcript=[{"who": "caller", "text": "secret words"}])
    await crm.log_call(rec)
    await crm.log_call(rec)  # a retried log is an update, not a new event
    await admin.save_customer("C-1002", {"name": "Nusrat Jahan", "phone": "+8801811000214", "tier": "Premium"})
    kinds = [e[0] for e in await outbox(pool)]
    assert kinds == ["case.created", "case.note", "appointment.booked", "appointment.changed", "appointment.cancelled", "call.logged", "customer.saved"]
    ev = {e[0]: e for e in await outbox(pool)}
    assert ev["case.created"][1] == f"case:{k.id}" and ev["case.created"][2]["call_id"] == "call-s1" and ev["appointment.booked"][1] == f"appt:{a.id}"
    assert "transcript" not in ev["call.logged"][2] and "secret words" not in str(await outbox(pool))  # transcripts never leave


async def test_staff_changes_write_events_and_sync_off_writes_none(pool):
    admin = PgCrmAdmin(pool, sync_events=True)
    k = await admin.create_case("C-1001", "Wrong item", "blue not red")
    await admin.set_case_status(k["id"], "Escalated")
    await admin.add_case_note(k["id"], "called courier", "farzana")
    await admin.add_slots("haircut", datetime(2026, 12, 8, 9, 0), 30, 1)
    assert [e[0] for e in await outbox(pool)] == ["case.created", "case.status", "case.note"]
    off = PgCrmAdmin(pool)
    await off.create_case("C-1001", "No sync", "")
    assert len(await outbox(pool)) == 3


# ---------------------------------------------------------------- delivery rules (fake sinks)
class Rec:
    def __init__(self, name, behave=None, kinds=ALL):
        self.name, self.kinds, self.log, self.behave = name, frozenset(kinds), [], behave

    async def deliver(self, kind, payload, oid, links, local):
        self.log.append((kind, oid))
        if self.behave:
            return await self.behave(kind, payload, oid, links, len([1 for _, o in self.log if o == oid]))
        return "ok"


async def seed_case_flow(pool):
    admin = PgCrmAdmin(pool, sync_events=True)
    k = await admin.create_case("C-1001", "Wrong item", "x")
    await admin.add_case_note(k["id"], "note one", "farzana")
    await admin.set_case_status(k["id"], "Closed")
    return k


async def deliveries(pool, sink):
    async with pool.guard() as con:
        return [(r["outbox_id"], r["status"], r["attempts"], r["note"]) for r in await con.fetch("SELECT * FROM sync_deliveries WHERE sink = $1 ORDER BY outbox_id", sink)]


async def test_events_of_one_case_arrive_in_order_even_when_the_first_one_fails(pool):
    await seed_case_flow(pool)

    async def flaky(kind, p, oid, links, n):
        if kind == "case.created" and n == 1:
            raise CrmError("outside system down")
    s = Rec("a", flaky)
    assert (await worker.run_once(pool, [s]))["retried"] == 1
    assert [k for k, _ in s.log] == ["case.created"]  # the note and the status change wait behind it
    await force_due(pool)
    await worker.run_once(pool, [s])
    await worker.run_once(pool, [s])
    await worker.run_once(pool, [s])
    assert [k for k, _ in s.log] == ["case.created", "case.created", "case.note", "case.status"]
    assert {d[1] for d in await deliveries(pool, "a")} == {"done"}


async def test_one_sink_failing_never_holds_back_the_other(pool):
    await seed_case_flow(pool)

    async def down(*a): raise CrmError("salesforce down")
    good, bad = Rec("good"), Rec("bad", down)
    await worker.run_once(pool, [good, bad])
    assert len(good.log) == 1 and len(bad.log) == 1  # same pass: the good sink delivered the case, the bad one is backing off
    await worker.run_once(pool, [good, bad])
    await worker.run_once(pool, [good, bad])
    assert [d[1] for d in await deliveries(pool, "good")] == ["done"] * 3 and {d[1] for d in await deliveries(pool, "bad")} == {"pending"}


async def test_gives_up_after_twelve_attempts_and_a_person_can_revive_it(pool):
    await PgCrmAdmin(pool, sync_events=True).create_case("C-1001", "x", "")

    async def down(*a): raise CrmError("nope")
    s = Rec("a", down)
    for _ in range(12):
        await worker.run_once(pool, [s])
        await force_due(pool)
    d = (await deliveries(pool, "a"))[0]
    assert d[1] == "dead" and d[2] == 12
    st = await worker.status(pool)
    assert st["sinks"]["a"]["dead"] == 1 and st["problems"][0]["last_error"].startswith("CrmError")
    assert await worker.retry(pool, d[0], "a") is True and await worker.retry(pool, d[0], "a") is False  # only a dead one can be revived
    s.behave = None
    await worker.run_once(pool, [s])
    assert (await deliveries(pool, "a"))[0][1] == "done"


async def test_skip_defer_and_unsupported_kinds(pool):
    admin = PgCrmAdmin(pool, sync_events=True)
    await admin.create_case("C-1001", "x", "")
    await admin.save_customer("C-1002", {"name": "Nusrat Jahan", "phone": "+8801811000214"})

    async def behave(kind, p, oid, links, n):
        raise Skip("no matching contact") if kind == "case.created" else Defer("not yet")
    s = Rec("a", behave, kinds={"case.created"})  # does not take customer.saved
    stats = await worker.run_once(pool, [s])
    assert stats["skipped"] == 2 and [k for k, _ in s.log] == ["case.created"]
    notes = [d[3] for d in await deliveries(pool, "a")]
    assert notes[0] == "skipped: no matching contact" and "does not take customer.saved" in notes[1]


async def test_a_prerequisite_that_never_arrives_eventually_fails_instead_of_waiting_forever(pool):
    admin = PgCrmAdmin(pool, sync_events=True)
    k = await admin.create_case("C-1001", "x", "")
    await admin.add_case_note(k["id"], "n", "farzana")

    async def behave(kind, p, oid, links, n):
        if kind == "case.created":
            raise Skip("never created")  # so a link never exists
        raise Defer("waiting for the case")
    s = Rec("a", behave)
    await worker.run_once(pool, [s])
    await worker.run_once(pool, [s])
    assert (await deliveries(pool, "a"))[1][1] == "pending"  # deferred, no attempt used
    async with pool.guard() as con:
        await con.execute("UPDATE sync_outbox SET created_at = now() - interval '2 hours'")
    await force_due(pool)
    await worker.run_once(pool, [s])
    assert (await deliveries(pool, "a"))[1][1] == "dead"


async def test_prune_keeps_what_is_not_delivered(pool):
    admin = PgCrmAdmin(pool, sync_events=True)
    await admin.create_case("C-1001", "done one", "")
    await admin.create_case("C-1001", "pending one", "")
    await worker.seed(pool, ["a"])
    async with pool.guard() as con:
        await con.execute("UPDATE sync_deliveries SET status = 'done' WHERE outbox_id = (SELECT min(id) FROM sync_outbox)")
        await con.execute("UPDATE sync_outbox SET created_at = now() - interval '40 days'")
    assert await worker.prune(pool, 30) == 1
    assert len(await outbox(pool)) == 1


# ---------------------------------------------------------------- Salesforce sink (fake adapter)
class FakeSf:
    def __init__(self):
        self.calls, self.contacts, self.ambiguous = [], {"+8801711000101": "003RAHIM"}, set()

    async def find_customer_by_phone(self, phone):
        if phone in self.ambiguous:
            raise CrmAmbiguous("two")
        cid = self.contacts.get(phone)
        return Customer(cid, "x", phone) if cid else None

    async def log_call(self, rec): self.calls.append(("log_call", rec.call_id, rec.customer_id, rec.direction))

    async def create_case(self, cid, subject, desc, key):
        self.calls.append(("create_case", cid, subject, key))
        from agent.crm.base import CaseInfo
        return CaseInfo("500SF1", "00001234", subject, "New")

    async def set_case_status(self, case_id, status): self.calls.append(("status", case_id, status))
    async def add_case_note(self, case_id, note, call_id, cid): self.calls.append(("note", case_id, note, call_id, cid))

    async def upsert_event(self, cid, key, subject, start, end):
        self.calls.append(("event", cid, key, start.isoformat(), end.isoformat() if end else None))
        return "00USF1"

    async def delete_event(self, key): self.calls.append(("delete_event", key))


async def run_all(pool, sink, passes=4):
    for _ in range(passes):
        await worker.run_once(pool, [sink])
        await force_due(pool)


async def test_salesforce_sink_matches_by_phone_and_sends_each_event_keyed(pool):
    crm, admin, sf = PgAdapter(pool, sync_events=True), PgCrmAdmin(pool, sync_events=True), FakeSf()
    k = await crm.create_case("C-1001", "Billing", "overcharged", "call-sf1")
    await crm.add_case_note(k.id, "caller upset", "call-sf1", "C-1001")
    await admin.set_case_status(k.id, "Escalated")
    a = await crm.book_appointment("C-1001", "book", "call-sf2", slot_id="S-1")  # S-1 is 2026-11-29 10:00 Dhaka time
    await crm.book_appointment("C-1001", "cancel", "call-sf3", appointment_id=a.id)
    await crm.log_call(CallRecord("call-sf1", datetime(2026, 11, 28, 8, 0, tzinfo=timezone.utc), 61, "+8801711000101", "C-1001", "bn", "resolved", summary="done"))
    await run_all(pool, SalesforceSink(sf))
    names = [c[0] for c in sf.calls]
    assert sorted(names) == sorted(["create_case", "note", "status", "event", "delete_event", "log_call"])
    assert names.index("create_case") < names.index("note") < names.index("status") and names.index("event") < names.index("delete_event")  # in order per entity
    by = {c[0]: c for c in sf.calls}
    assert by["create_case"][1:] == ("003RAHIM", "Billing", "call-sf1") and by["note"][1:3] == ("500SF1", "caller upset") and by["note"][4] == "003RAHIM"
    assert by["status"][2] == "Escalated" and by["event"][3] == "2026-11-29T04:00:00+00:00"  # 10:00 in Dhaka is 04:00 UTC
    assert by["event"][2] == f"appt-{a.id}" == by["delete_event"][1] and by["log_call"][2] == "003RAHIM"
    assert {d[1] for d in await deliveries(pool, "salesforce")} == {"done"}


async def test_salesforce_sink_never_guesses_a_contact_and_dependents_follow_the_skip(pool):
    crm, admin, sf = PgAdapter(pool, sync_events=True), PgCrmAdmin(pool, sync_events=True), FakeSf()
    # C-1002 has no Salesforce contact: the case, its note and its status change are all skipped, the call log still goes out
    k = await crm.create_case("C-1002", "Delivery", "late", "call-sf4")
    await crm.add_case_note(k.id, "n", "call-sf4", "C-1002")
    await admin.set_case_status(k.id, "Closed")
    await crm.log_call(CallRecord("call-sf4", datetime.now(timezone.utc), 30, "+8801811000214", "C-1002", "bn", "resolved"))
    await run_all(pool, SalesforceSink(sf))
    assert [c[0] for c in sf.calls] == ["log_call"] and sf.calls[0][2] is None
    notes = [d[3] for d in await deliveries(pool, "salesforce")]
    assert notes[0].startswith("skipped: no matching Salesforce contact") and all(n.startswith("skipped") or n.startswith("task") for n in notes)
    # two contacts share C-1001's number: remembered as "never", not retried every time
    sf2 = FakeSf(); sf2.ambiguous.add("+8801711000101")
    await PgCrmAdmin(pool, sync_events=True).create_case("C-1001", "Other", "")
    await run_all(pool, SalesforceSink(sf2))
    assert not [c for c in sf2.calls if c[0] == "create_case"]


# ---------------------------------------------------------------- Frappe sink (fake site)
CALL_STATUSES = {"Initiated", "Ringing", "In Progress", "Completed", "Failed", "Busy", "No Answer", "Queued", "Canceled"}   # from crm_call_log.json
TASK_STATUSES, PRIORITIES = {"Backlog", "Todo", "In Progress", "Done", "Canceled"}, {"Low", "Medium", "High"}               # from crm_task.json


class Site:
    """A tiny Frappe: documents by doctype, list filters (= and like), create, read, update."""

    def __init__(self, leads=None):
        self.docs = {"CRM Call Log": {}, "CRM Task": {}, "FCRM Note": {}, "Comment": {}, "Contact": {}, "CRM Lead": leads or {}, "CRM Deal": {}}
        self.auth, self.requests, self.n = [], [], 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.auth.append(req.headers.get("authorization"))
        self.requests.append((req.method, req.url.path))
        m = re.match(r"/api/resource/([^/]+)(?:/(.+))?$", req.url.path)
        dt, name = m[1], m[2]
        if req.method == "GET" and name is None:
            filters = json.loads(req.url.params.get("filters", "[]"))
            rows = [d for d in self.docs[dt].values() if all(self._match(d, *f[-3:]) for f in filters)]
            return httpx.Response(200, json={"data": [{"name": d["name"]} for d in rows][: int(req.url.params.get("limit_page_length", 20))]})
        if req.method == "GET":
            d = self.docs[dt].get(name)
            return httpx.Response(200, json={"data": d}) if d else httpx.Response(404, json={"exc_type": "DoesNotExistError"})
        body = json.loads(req.content) if req.content else {}
        if req.method == "POST":
            self.n += 1
            nm = body.get("id") if dt == "CRM Call Log" else str(self.n)
            if nm in self.docs[dt]:
                return httpx.Response(409, json={"exc_type": "DuplicateEntryError"})
            self.docs[dt][nm] = {"name": nm, **body}
            return httpx.Response(200, json={"data": self.docs[dt][nm]})
        if req.method == "PUT":
            self.docs[dt][name].update(body)
            return httpx.Response(200, json={"data": self.docs[dt][name]})
        return httpx.Response(405)

    @staticmethod
    def _match(doc, field, op, value):
        have = str(doc.get(field, ""))
        return have == value if op == "=" else value.strip("%") in have


def frappe(site, **kw):
    cli = httpx.AsyncClient(base_url="https://crm.test", transport=httpx.MockTransport(site), headers={"Authorization": "token k:s"})
    return FrappeSink("https://crm.test", "k", "s", company_number=kw.pop("company_number", "+8802555500100"), client=cli, **kw)


def two_status_ok(site):
    return all(d["status"] in CALL_STATUSES for d in site.docs["CRM Call Log"].values())


LEAD = {"L-1": {"name": "L-1", "mobile_no": "01711000101"}}


async def test_frappe_call_log_uses_real_field_values_and_is_created_once(pool):
    site = Site(LEAD)
    crm = PgAdapter(pool, sync_events=True)
    await crm.log_call(CallRecord("call-fr1", datetime(2026, 11, 28, 8, 0, tzinfo=timezone.utc), 90, "+8801711000101", "C-1001", "bn", "handoff", summary="Asked for a person"))
    await crm.log_call(CallRecord("call-fr2", datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc), 10, "+8801999999999", None, "bn", "abandoned"))
    sink = frappe(site)
    await run_all(pool, sink)
    one, two = site.docs["CRM Call Log"]["call-fr1"], site.docs["CRM Call Log"]["call-fr2"]
    assert one["type"] == "Incoming" and one["status"] == "Completed" and one["status"] in CALL_STATUSES and two_status_ok(site)
    assert (one["from"], one["to"]) == ("+8801711000101", "+8802555500100") and one["duration"] == 90
    assert one["start_time"] == "2026-11-28 14:00:00" and one["end_time"] == "2026-11-28 14:01:30"  # 08:00 UTC is 14:00 in Dhaka
    assert (one["reference_doctype"], one["reference_docname"]) == ("CRM Lead", "L-1")
    note = site.docs["FCRM Note"][one["note"]]
    assert note["reference_doctype"] == "CRM Lead" and "Asked for a person" in note["content"]
    assert two["status"] == "Canceled" and "reference_doctype" not in two  # unknown caller: logged without a link
    assert all(a == "token k:s" for a in site.auth)
    before = len(site.requests)
    await worker.seed(pool, ["frappe"])
    async with pool.guard() as con:
        await con.execute("UPDATE sync_deliveries SET status = 'pending', next_attempt_at = now() WHERE sink = 'frappe'")
    await worker.run_once(pool, [sink])  # delivering the same events again must not add records
    assert len(site.docs["CRM Call Log"]) == 2 and len(site.docs["FCRM Note"]) == 1 and len(site.requests) > before


async def test_frappe_case_becomes_a_task_with_status_and_comments(pool):
    site, admin = Site(LEAD), PgCrmAdmin(pool, sync_events=True)
    k = await admin.create_case("C-1001", "Wrong item delivered", "Got <b>blue</b>, ordered red")
    await admin.add_case_note(k["id"], "Called the courier & waiting", "farzana")
    await admin.set_case_status(k["id"], "Escalated")
    await admin.set_case_status(k["id"], "Closed")
    await run_all(pool, frappe(site), passes=6)
    (task,) = site.docs["CRM Task"].values()
    assert task["title"] == f"[{k['number']}] Wrong item delivered" and (task["reference_doctype"], task["reference_docname"]) == ("CRM Lead", "L-1")
    assert task["status"] == "Done" and task["status"] in TASK_STATUSES and task["priority"] in PRIORITIES  # the last status change won, in order
    assert "&lt;b&gt;blue" in task["description"] and f"[voice-agent case {k['id']}]" in task["description"]  # customer text is escaped
    (comment,) = site.docs["Comment"].values()
    assert comment["reference_doctype"] == "CRM Task" and comment["reference_name"] == task["name"] and "courier &amp; waiting" in comment["content"]


async def test_frappe_skips_what_it_cannot_link_or_log_and_never_guesses(pool):
    site = Site({"L-1": {"name": "L-1", "mobile_no": "01811000214"}, "L-2": {"name": "L-2", "mobile_no": "+880 1811000214"}})  # two leads, one number
    admin, crm = PgCrmAdmin(pool, sync_events=True), PgAdapter(pool, sync_events=True)
    k = await admin.create_case("C-1002", "Delivery", "late")
    await admin.add_case_note(k["id"], "n", "farzana")
    await crm.log_call(CallRecord("call-fr3", datetime.now(timezone.utc), 5, "+8801811000214", "C-1002", "bn", "resolved"))
    await run_all(pool, frappe(site))
    assert site.docs["CRM Task"] == {} and set(site.docs["Comment"]) == set()
    assert "reference_doctype" not in site.docs["CRM Call Log"]["call-fr3"]  # ambiguous: logged, not linked to a guess
    notes = [d[3] for d in await deliveries(pool, "frappe")]
    assert notes[0].startswith("skipped: no matching") and notes[1].startswith("skipped")
    no_number = frappe(Site(), company_number="")
    await crm.log_call(CallRecord("call-fr4", datetime.now(timezone.utc), 5, "+8801711000101", "C-1001", "bn", "resolved"))
    await worker.run_once(pool, [no_number])
    assert (await deliveries(pool, "frappe"))[-1][3].startswith("skipped: sync.frappe.company_number")


async def test_frappe_errors_do_not_copy_customer_text_into_the_error(pool):
    def boom(req): return httpx.Response(417, json={"exception": "ValidationError: Gul Ahmed said very private thing"})
    cli = httpx.AsyncClient(base_url="https://crm.test", transport=httpx.MockTransport(boom))
    s = FrappeSink("https://crm.test", "k", "s", company_number="+880", client=cli)
    await PgAdapter(pool, sync_events=True).log_call(CallRecord("call-fr5", datetime.now(timezone.utc), 5, "+8801711000101", None, "bn", "resolved"))
    await worker.run_once(pool, [s])
    err = (await worker.status(pool))["problems"][0]["last_error"]
    assert "417" in err and "private" not in err


# ---------------------------------------------------------------- the pieces together
async def test_ops_endpoint_lists_problems_and_retries_dead_events(pool):
    from agent.ai.llm import StubLlm
    from agent.ai.sources import MemorySources
    from agent.crm.memory import MemoryAdapter
    from agent.dialer import DialPolicy, Dialer, FakeBackend
    from api.app import create_app, parse_tokens
    await PgCrmAdmin(pool, sync_events=True).create_case("C-1001", "x", "")

    async def down(*a): raise CrmError("down")
    s = Rec("a", down)
    for _ in range(12):
        await worker.run_once(pool, [s])
        await force_due(pool)
    crm = MemoryAdapter()
    app = create_app(crm=crm, data=MemorySources(), llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens("sup:supervisor,adm:admin"), sync_pool=pool)
    H = lambda t: {"Authorization": f"Bearer {t}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/api/ops/sync", headers=H("sup"))).status_code == 403
        st = (await c.get("/api/ops/sync", headers=H("adm"))).json()
        assert st["enabled"] and st["sinks"]["a"]["dead"] == 1
        oid = st["problems"][0]["outbox_id"]
        assert (await c.post(f"/api/ops/sync/{oid}/a/retry", headers=H("adm"))).status_code == 200
        assert (await c.post(f"/api/ops/sync/{oid}/a/retry", headers=H("adm"))).status_code == 404
        off = create_app(crm=crm, data=MemorySources(), llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens("adm:admin"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=off), base_url="http://t") as c2:
        assert (await c2.get("/api/ops/sync", headers=H("adm"))).json()["enabled"] is False
