"""Staff-side CRM pages: the same checks on the memory CRM and on Postgres, plus the API roles. What staff create must be exactly what
the agent's adapter then reads and books."""
from datetime import date, datetime, time as dtime, timezone

import httpx
import pytest
from conftest import DSN, pg_schema

from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.crm.admin import AdminConflict, AdminInvalid, AdminNotFound, MemoryCrmAdmin, PgCrmAdmin
from agent.crm.base import CrmNotFound
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, FakeBackend
from api.app import create_app, parse_tokens

H = lambda t: {"Authorization": f"Bearer {t}"}
START = datetime(2026, 12, 6, 9, 0)
D = date(2026, 12, 6)


@pytest.fixture(params=["memory", "postgres"])
async def world(request):
    """(admin, adapter) over the same data."""
    if request.param == "memory":
        crm = MemoryAdapter()
        yield MemoryCrmAdmin(crm), crm
    elif not DSN:
        pytest.skip("set TEST_PG_DSN to run the Postgres variant")
    else:
        from agent.crm.builtin_pg import PgAdapter
        async with pg_schema() as pool:
            yield PgCrmAdmin(pool), PgAdapter(pool)


async def test_a_customer_staff_create_can_be_found_by_the_agent_and_phone_stays_unique(world):
    admin, crm = world
    c = await admin.save_customer(None, {"name": "  Mitu Rahman ", "phone": "01911222333", "email": "mitu@example.com", "tier": "Premium"})
    assert c["name"] == "Mitu Rahman" and c["phone"] == "+8801911222333" and c["tier"] == "Premium"
    assert (await crm.find_customer_by_phone("+8801911222333")).id == c["id"]
    with pytest.raises(AdminConflict):  # two customers on one number would make the agent refuse to guess
        await admin.save_customer(None, {"name": "Someone Else", "phone": "+880 1911-222333"})
    edited = await admin.save_customer(c["id"], {"name": "Mitu R.", "phone": "01911222333", "tier": "Standard"})
    assert edited["id"] == c["id"] and edited["name"] == "Mitu R." and edited["email"] is None
    with pytest.raises(AdminNotFound):
        await admin.save_customer("C-9999", {"name": "x", "phone": "01911222444"})
    for bad in ({"name": "", "phone": "01911222555"}, {"name": "A", "phone": "123"}, {"name": "A", "phone": "01911222555", "tier": "Gold"}):
        with pytest.raises(AdminInvalid):
            await admin.save_customer(None, bad)


async def test_orders_staff_enter_are_what_the_agent_reads_to_the_owner_only(world):
    admin, crm = world
    o = await admin.save_order("50999", {"customer_id": "C-1002", "status": "Shipped", "eta": "Tomorrow by 13:00"}, create=True)
    assert o["customer_name"] == "Nusrat Jahan"
    got = await crm.get_order_or_case("C-1002", "50999")
    assert got.kind == "order" and got.status == "Shipped"
    assert await crm.get_order_or_case("C-1001", "50999") is None  # someone else's order is invisible
    with pytest.raises(AdminConflict):
        await admin.save_order("50999", {"customer_id": "C-1002", "status": "Shipped"}, create=True)
    await admin.save_order("50999", {"customer_id": "C-1002", "status": "Delivered", "eta": ""}, create=False)
    assert (await crm.get_order_or_case("C-1002", "50999")).status == "Delivered"
    with pytest.raises(AdminNotFound):
        await admin.save_order("00000", {"customer_id": "C-1002", "status": "Shipped"}, create=False)
    with pytest.raises(AdminNotFound):
        await admin.save_order("51000", {"customer_id": "C-9999", "status": "Shipped"}, create=True)
    with pytest.raises(AdminInvalid):
        await admin.save_order("51000", {"customer_id": "C-1002", "status": "Lost"}, create=True)
    assert {x["ref"] for x in await admin.orders()} >= {"50218", "50999"}


async def test_cases_staff_open_show_up_for_the_agent_and_notes_are_kept(world):
    admin, crm = world
    k = await admin.create_case("C-1002", "Wrong item delivered", "Customer received a blue one, ordered red.")
    assert k["status"] == "New" and k["customer_name"] == "Nusrat Jahan"
    assert [x.number for x in (await crm.get_customer_summary("C-1002")).open_cases] == [k["number"]]
    full = await admin.add_case_note(k["id"], "Called the courier", "farzana")
    assert [n["note"] for n in full["notes"]] == ["Called the courier"]
    assert (await admin.set_case_status(k["id"], "Closed"))["status"] == "Closed"
    assert (await crm.get_customer_summary("C-1002")).open_cases == []  # closed cases are no longer "open" to the agent
    assert [x["id"] for x in await admin.cases("Closed")] == [k["id"]] and all(x["status"] == "New" for x in await admin.cases("New"))
    with pytest.raises(AdminInvalid):
        await admin.set_case_status(k["id"], "Lost")
    with pytest.raises(AdminNotFound):
        await admin.get_case("K-9999")
    with pytest.raises(AdminNotFound):
        await admin.create_case("C-9999", "x", "")


async def test_slots_staff_add_are_bookable_and_a_booked_slot_cannot_be_deleted(world):
    admin, crm = world
    made = await admin.add_slots("haircut", START, 45, 3)
    assert [s["start"][11:16] for s in made] == ["09:00", "09:45", "10:30"] and all(s["appointment_id"] is None for s in made)
    assert [s.id for s in await crm.list_slots("haircut", D, D)] == [s["id"] for s in made]
    appt = await crm.book_appointment("C-1001", "book", "call-adm-1", slot_id=made[0]["id"])
    held = {s["id"]: s for s in await admin.slots("haircut")}[made[0]["id"]]
    assert held["appointment_id"] == appt.id and held["customer_name"] == "Rahim Uddin"
    with pytest.raises(AdminConflict):
        await admin.delete_slot(made[0]["id"])
    await admin.delete_slot(made[2]["id"])  # a free one can go
    assert len(await admin.slots("haircut")) == 2
    listed = await admin.appointments("booked")
    assert [a["id"] for a in listed] == [appt.id] and listed[0]["customer_name"] == "Rahim Uddin"
    cancelled = await admin.cancel_appointment(appt.id)
    assert cancelled["status"] == "cancelled" and (await admin.appointments("booked")) == []
    assert made[0]["id"] in [s.id for s in await crm.list_slots("haircut", D, D)]  # the slot is free again for the agent
    with pytest.raises(CrmNotFound):  # a slot that does not exist cannot be booked
        await crm.book_appointment("C-1002", "book", "call-adm-2", slot_id="S-9999")
    for bad in (("", 30, 1), ("x", 2, 1), ("x", 30, 0), ("x", 30, 61)):
        with pytest.raises(AdminInvalid):
            await admin.add_slots(bad[0], START, bad[1], bad[2])
    with pytest.raises(AdminNotFound):
        await admin.delete_slot("S-9999")
    with pytest.raises(AdminNotFound):
        await admin.cancel_appointment("A-9999")


# ---------- API ----------
@pytest.fixture
async def api(world):
    admin, crm = world
    d = Dialer(crm, FakeBackend(), DialPolicy(window=(dtime(0, 0), dtime(23, 59, 59))), clock=lambda: datetime(2026, 11, 25, 6, 0, tzinfo=timezone.utc))
    app = create_app(crm=crm, data=MemorySources(), llm=StubLlm(), dialer=d, tokens=parse_tokens("v:viewer,qa:qa,sup:supervisor,adm:admin"), crm_admin=admin)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def test_api_crm_pages_need_supervisor_and_map_errors_to_status_codes(api):
    for method, url in (("get", "/api/crm/customers"), ("get", "/api/crm/orders"), ("get", "/api/crm/cases"), ("get", "/api/crm/slots"), ("get", "/api/crm/appointments")):
        assert (await getattr(api, method)(url, headers=H("qa"))).status_code == 403, url
        assert (await getattr(api, method)(url, headers=H("sup"))).status_code == 200, url
    body = {"name": "Karim Ali", "phone": "01955667788", "tier": "Standard"}
    assert (await api.post("/api/crm/customers", json=body, headers=H("qa"))).status_code == 403
    made = await api.post("/api/crm/customers", json=body, headers=H("sup"))
    assert made.status_code == 201 and made.json()["phone"] == "+8801955667788"
    assert (await api.post("/api/crm/customers", json=body, headers=H("sup"))).status_code == 409  # duplicate phone
    assert (await api.post("/api/crm/customers", json={**body, "phone": "12"}, headers=H("sup"))).status_code == 422
    assert (await api.put("/api/crm/customers/C-9999", json={**body, "phone": "01955000111"}, headers=H("sup"))).status_code == 404
    assert (await api.put(f"/api/crm/customers/{made.json()['id']}", json={**body, "name": "Karim A."}, headers=H("sup"))).json()["name"] == "Karim A."


async def test_api_full_staff_flow_is_audited_without_personal_text(api):
    o = await api.post("/api/crm/orders", json={"ref": "70001", "customer_id": "C-1001", "status": "Processing", "eta": "Friday"}, headers=H("sup"))
    assert o.status_code == 201 and (await api.put("/api/crm/orders/70001", json={"customer_id": "C-1001", "status": "Shipped"}, headers=H("sup"))).json()["status"] == "Shipped"
    assert (await api.put("/api/crm/orders/70001", json={"customer_id": "C-1001", "status": "Lost"}, headers=H("sup"))).status_code == 422
    k = (await api.post("/api/crm/cases", json={"customer_id": "C-1001", "subject": "Refund asked", "description": "very private detail"}, headers=H("sup"))).json()
    assert (await api.post(f"/api/crm/cases/{k['id']}/notes", json={"note": "secret note text"}, headers=H("sup"))).status_code == 201
    assert (await api.put(f"/api/crm/cases/{k['id']}/status", json={"status": "Escalated"}, headers=H("sup"))).json()["status"] == "Escalated"
    slots = (await api.post("/api/crm/slots", json={"service": "consultation", "start": "2026-12-07T10:00:00", "minutes": 30, "count": 2}, headers=H("sup"))).json()
    assert len(slots) == 2 and (await api.delete(f"/api/crm/slots/{slots[0]['id']}", headers=H("sup"))).status_code == 204
    assert (await api.delete("/api/crm/slots/S-9999", headers=H("sup"))).status_code == 404
    assert (await api.post("/api/crm/slots", json={"service": "x", "start": "2026-12-07T10:00:00", "count": 99}, headers=H("sup"))).status_code == 422
    rows = (await api.get("/api/audit", headers=H("adm"))).json()
    assert {"crm.order.create", "crm.order.update", "crm.case.create", "crm.case.note", "crm.case.status", "crm.slots.add", "crm.slots.delete"} <= {r["action"] for r in rows}
    assert "very private detail" not in str(rows) and "secret note text" not in str(rows)


async def test_the_pages_say_501_when_the_built_in_crm_is_not_the_active_adapter():
    crm = MemoryAdapter()
    d = Dialer(crm, FakeBackend(), DialPolicy())
    app = create_app(crm=crm, data=MemorySources(), llm=StubLlm(), dialer=d, tokens=parse_tokens("sup:supervisor"))  # no crm_admin
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/api/crm/orders", headers=H("sup"))).status_code == 501
