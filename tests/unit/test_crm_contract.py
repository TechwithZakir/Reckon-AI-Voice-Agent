"""CRM adapter contract, run against `memory` always and `builtin_pg` when TEST_PG_DSN is set.

TEST_PG_DSN must point at a database you can create schemas in. Each test run builds a throwaway schema (t_<hex>) from
db/schema.sql + db/seed_demo.sql and drops it afterwards, so no existing table is touched.
"""
from datetime import date, datetime, timezone

import pytest

from agent.crm.base import CallRecord, CrmNotFound
from agent.crm.memory import MemoryAdapter
from conftest import DSN, pg_schema

PG_SKIP = pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN to run the Postgres adapter tests")


@pytest.fixture
async def pg():
    if not DSN:
        pytest.skip("set TEST_PG_DSN")
    async with pg_schema() as pool:
        yield pool


@pytest.fixture(params=["memory", "builtin_pg"])
async def crm(request):
    if request.param == "memory":
        yield MemoryAdapter()
    elif not DSN:
        pytest.skip("set TEST_PG_DSN to run the Postgres adapter tests")
    else:
        from agent.crm.builtin_pg import PgAdapter
        async with pg_schema() as pool:
            yield PgAdapter(pool)


D = date(2026, 11, 29)


async def test_find_customer_by_phone_formats(crm):
    for raw in ("01711000101", "+8801711000101", "008801711000101", "+880 1711-000101"):
        c = await crm.find_customer_by_phone(raw)
        assert c and c.id == "C-1001"
    assert await crm.find_customer_by_phone("+8801999999999") is None


async def test_summary_and_unknown_customer(crm):
    s = await crm.get_customer_summary("C-1001")
    assert s.customer.name == "Rahim Uddin" and [k.number for k in s.open_cases] == ["00003341"] and s.upcoming == []
    with pytest.raises(CrmNotFound):
        await crm.get_customer_summary("C-9999")


async def test_order_and_case_lookup_respects_owner(crm):
    o = await crm.get_order_or_case("C-1001", "50218")
    assert o and o.kind == "order" and o.status == "Shipped"
    assert await crm.get_order_or_case("C-1002", "50218") is None  # another customer's order
    for ref in ("00003341", "3341", None):
        k = await crm.get_order_or_case("C-1001", ref)
        assert k and k.kind == "case" and k.reference == "00003341"


async def test_create_case_is_idempotent_per_call(crm):
    a = await crm.create_case("C-1002", "Damaged parcel", "box crushed", "call-1")
    b = await crm.create_case("C-1002", "Damaged parcel", "box crushed", "call-1")
    c = await crm.create_case("C-1002", "Late delivery", "late", "call-2")
    assert a.id == b.id and a.id != c.id and a.status == "New"
    assert len((await crm.get_customer_summary("C-1002")).open_cases) == 2


async def test_case_note_ownership_and_replay(crm):
    await crm.add_case_note("K-1", "caller asked for update", "call-9", "C-1001")
    await crm.add_case_note("K-1", "caller asked for update", "call-9", "C-1001")  # replay is a no-op
    with pytest.raises(CrmNotFound):
        await crm.add_case_note("K-1", "x", "call-9", "C-1002")  # not their case


async def test_booking_reschedule_cancel_and_slot_release(crm):
    assert [s.id for s in await crm.list_slots("consultation", D, D)] == ["S-1", "S-2"]
    a = await crm.book_appointment("C-1001", "book", "call-b1", slot_id="S-1")
    assert a.status == "booked" and a.start.hour == 10
    assert (await crm.book_appointment("C-1001", "book", "call-b1", slot_id="S-1")).id == a.id  # replay
    assert [s.id for s in await crm.list_slots("consultation", D, D)] == ["S-2"]
    with pytest.raises(CrmNotFound):
        await crm.book_appointment("C-1002", "book", "call-b2", slot_id="S-1")  # already taken
    moved = await crm.book_appointment("C-1001", "reschedule", "call-b3", slot_id="S-2", appointment_id=a.id)
    assert moved.id == a.id and moved.start.hour == 11
    assert [s.id for s in await crm.list_slots("consultation", D, D)] == ["S-1"]  # old slot released
    with pytest.raises(CrmNotFound):
        await crm.book_appointment("C-1002", "cancel", "call-b4", appointment_id=a.id)  # not theirs
    await crm.book_appointment("C-1001", "cancel", "call-b5", appointment_id=a.id)
    assert (await crm.get_customer_summary("C-1001")).upcoming == []
    assert [s.id for s in await crm.list_slots("consultation", D, D)] == ["S-1", "S-2"]


def _rec(summary="first"):
    return CallRecord("call-L1", datetime(2026, 11, 28, 8, 0, tzinfo=timezone.utc), 61, "+8801711000101", "C-1001", "bn", "resolved",
                      summary=summary, intent="Order or case status", transcript=[{"who": "caller", "text": "আমার অর্ডার কোথায়?"}], tools_used=["identify_customer"])


async def test_log_call_is_an_upsert(crm):
    await crm.log_call(_rec("first"))
    await crm.log_call(_rec("second"))  # a replay or retry never fails and never duplicates


# ---------- Postgres only ----------
@PG_SKIP
async def test_pg_log_call_stores_one_row_and_transcript(pg):
    from agent.crm.builtin_pg import PgAdapter
    a = PgAdapter(pg)
    await a.log_call(_rec("first"))
    await a.log_call(_rec("second"))
    async with pg.guard() as con:
        assert await con.fetchval("SELECT count(*) FROM calls WHERE call_id = 'call-L1'") == 1
        assert await con.fetchval("SELECT summary FROM calls WHERE call_id = 'call-L1'") == "second"
        assert "অর্ডার" in await con.fetchval("SELECT turns::text FROM transcripts WHERE call_id = 'call-L1'")


@PG_SKIP
async def test_pg_two_customers_one_slot_only_one_wins(pg):
    import asyncio
    from agent.crm.builtin_pg import PgAdapter
    a = PgAdapter(pg)
    res = await asyncio.gather(a.book_appointment("C-1001", "book", "race-1", slot_id="S-1"),
                               a.book_appointment("C-1002", "book", "race-2", slot_id="S-1"), return_exceptions=True)
    assert sum(isinstance(r, CrmNotFound) for r in res) == 1 and sum(not isinstance(r, Exception) for r in res) == 1


@PG_SKIP
async def test_pg_sources_match_memory_sources(pg):
    from agent.ai.sources import MemorySources
    from agent.ai.sources_pg import PgSources
    s, m = PgSources(pg), MemorySources()
    assert {c.id for c in await s.calls()} == {c.id for c in await m.calls()}
    one = next(c for c in await s.calls() if c.id == "1040")
    assert one.customer == "Tasnim Akter" and one.outcome == "Handoff" and one.sent == pytest.approx(-0.78)
    assert next(c for c in await s.calls() if c.id == "1038").customer == "Unknown caller"
    assert {k.id: k.status for k in await s.kb()} == {k.id: k.status for k in await m.kb()}
    cust = {c.id: c for c in await s.customers()}
    assert cust["C-1001"].cases[0]["id"] == "K-1" and cust["C-1001"].call_ids == ["1042"]
    assert len(await s.unanswered()) == 20 and len(await s.live()) == 2
