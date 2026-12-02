"""Outbound calls kept in Postgres: the same store contract as memory, then two API processes sharing one database."""
import asyncio
from datetime import datetime, time as dtime, timedelta, timezone

import httpx
import pytest
from conftest import DSN, pg_schema

from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, DialRefused, Dialer, FakeBackend
from agent.dialer_store import CONNECTED_TIMEOUT_S, DIALING_TIMEOUT_S, AlreadyActive, MemoryCallStore, OutboundCall, PgCallStore
from api.app import create_app, parse_tokens

NOW = datetime(2026, 11, 25, 6, 0, tzinfo=timezone.utc)
H = lambda t: {"Authorization": f"Bearer {t}"}
WIDE = dict(window=(dtime(0, 0), dtime(23, 59, 59)))


def call(i="out-1", to="+8801711000101", **kw):
    return OutboundCall(i, to, "+880 2 5555 0100", "ai", None, kw.pop("started_at", NOW), **kw)


@pytest.fixture(params=["memory", "postgres"])
async def store(request):
    if request.param == "memory":
        yield MemoryCallStore()
    elif not DSN:
        pytest.skip("set TEST_PG_DSN to run the Postgres variant")
    else:
        async with pg_schema() as pool:
            yield PgCallStore(pool)


async def test_store_contract_create_get_update_remove_recent(store):
    await store.create(call("a", "+8801711000101", started_at=NOW))
    await store.create(call("b", "+8801811000214", started_at=NOW + timedelta(minutes=1)))
    assert (await store.get("a")).to == "+8801711000101" and await store.exists("a") and not await store.exists("zzz")
    with pytest.raises(KeyError):
        await store.get("zzz")
    assert [c.id for c in await store.recent(5)] == ["b", "a"] and await store.count_since(NOW + timedelta(seconds=30)) == 1
    with pytest.raises(AlreadyActive):  # one active call per number
        await store.create(call("c", "+8801711000101"))
    up = await store.update("a", ("dialing",), state="connected", connected_at=NOW)
    assert up.state == "connected" and up.connected_at == NOW
    assert await store.update("a", ("dialing",), state="wrap") is None  # not dialing any more: nothing changes
    assert (await store.get("a")).state == "connected"
    with pytest.raises(ValueError):
        await store.update("a", None, to="+880000")  # only the editable fields can change
    await store.update("a", ("connected",), state="ended")
    await store.create(call("c", "+8801711000101"))  # an ended call frees its number
    await store.remove("c")
    await store.remove("c")  # removing twice is fine
    assert not await store.exists("c")


async def test_two_creates_for_one_number_at_once_only_one_wins(store):
    res = await asyncio.gather(store.create(call("r1")), store.create(call("r2")), return_exceptions=True)
    assert sum(isinstance(r, AlreadyActive) for r in res) == 1


async def test_two_hangups_at_once_only_one_moves_the_call_on(store):
    await store.create(call("a"))
    await store.update("a", None, state="connected", connected_at=NOW)
    res = await asyncio.gather(store.update("a", ("dialing", "connected"), state="wrap"), store.update("a", ("dialing", "connected"), state="wrap"))
    assert sum(r is not None for r in res) == 1


async def test_calls_that_never_finished_are_closed_so_their_number_can_be_dialed_again(store):
    await store.create(call("stuck-dial", "+8801711000101", started_at=NOW))
    await store.create(call("stuck-live", "+8801811000214", started_at=NOW))
    await store.update("stuck-live", None, state="connected", connected_at=NOW)
    await store.create(call("fine", "+8801911000077", started_at=NOW + timedelta(seconds=DIALING_TIMEOUT_S)))
    later = NOW + timedelta(seconds=CONNECTED_TIMEOUT_S + 1)
    await store.update("fine", None, state="connected", connected_at=later - timedelta(minutes=5))
    assert await store.expire_stale(later) == 2
    a, b, f = await store.get("stuck-dial"), await store.get("stuck-live"), await store.get("fine")
    assert (a.state, a.disposition) == ("ended", "No answer") and (b.state, b.disposition) == ("ended", "Timed out") and f.state == "connected"
    await store.create(call("again", "+8801711000101", started_at=later))


# ---------------------------------------------------------------- the Dialer on the store
def dialer(store, backend=None, now=NOW, **pol):
    return Dialer(MemoryAdapter(), backend or FakeBackend(), DialPolicy(**WIDE, **pol), clock=lambda: now, store=store)


async def test_a_second_dialer_sees_and_finishes_calls_the_first_one_started(store):
    a, b = dialer(store), dialer(store)  # two API processes
    c = await a.start("01711000101", "x", "ai", "sup")
    assert (await b.get(c.id)).state == "dialing" and [x["id"] for x in await b.recent()] == [c.id]
    await b.mark_connected(c.id)
    assert (await a.get(c.id)).state == "connected"
    assert (await a.hold(c.id, True, "sup")).held is True and (await b.set_mode(c.id, "human", "sup")).mode == "human"
    assert (await b.hangup(c.id, "sup")).state == "wrap"
    assert (await a.hangup(c.id, "sup")).state == "wrap"  # the second hang-up changes nothing
    done = await a.wrapup(c.id, "Resolved", "note", "summary", "sup")
    again = await b.wrapup(c.id, "Resolved", "note", "summary", "sup")  # the same Save pressed again on another process
    assert done.state == again.state == "ended" and again.disposition == "Resolved"
    with pytest.raises(DialRefused) as e:
        await b.wrapup(c.id, "Callback", "other", "other", "sup")  # a different one is refused, the first stands
    assert e.value.reason == "already_saved" and (await a.get(c.id)).disposition == "Resolved"
    with pytest.raises(DialRefused):
        await b.hold(c.id, True, "sup")


async def test_the_same_number_cannot_be_dialed_by_two_processes_at_once(store):
    a, b = dialer(store), dialer(store)
    res = await asyncio.gather(a.start("01711000101", "x", "ai", "s1"), b.start("01711000101", "x", "ai", "s2"), return_exceptions=True)
    assert sum(isinstance(r, DialRefused) and r.reason == "already_calling_this_number" for r in res) == 1 and sum(isinstance(r, OutboundCall) for r in res) == 1


async def test_a_restart_forgets_nothing_and_the_hourly_limit_counts_every_process(store):
    a = dialer(store, max_per_hour=2)
    c = await a.start("01711000101", "x", "ai", "sup")
    restarted = dialer(store, max_per_hour=2)  # a new process: no memory of its own
    assert (await restarted.get(c.id)).id == c.id
    await restarted.start("01811000214", "x", "ai", "sup")
    with pytest.raises(DialRefused) as e:
        await a.start("01911000077", "x", "ai", "sup")
    assert e.value.reason == "rate_limited"


async def test_a_call_that_could_not_be_placed_leaves_no_trace_and_frees_the_number(store):
    class Broken(FakeBackend):
        async def start(self, call, metadata): raise DialRefused("no_trunk_for_caller_id")
    d = dialer(store, backend=Broken())
    with pytest.raises(DialRefused):
        await d.start("01711000101", "x", "ai", "sup")
    assert await d.recent() == []
    assert (await dialer(store).start("01711000101", "x", "ai", "sup")).state == "dialing"


async def test_a_lost_hangup_signal_does_not_block_the_number_for_ever(store):
    old = dialer(store, now=NOW)
    await old.start("01711000101", "x", "ai", "sup")
    later = dialer(store, now=NOW + timedelta(seconds=DIALING_TIMEOUT_S + 5))
    fresh = await later.start("01711000101", "x", "ai", "sup")  # the earlier attempt is closed as "no answer", not left blocking
    assert fresh.state == "dialing" and sorted(c["state"] for c in await later.recent(5)) == ["dialing", "ended"]


# ---------------------------------------------------------------- two API processes, one database
@pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN")
async def test_the_console_can_talk_to_a_different_api_process_on_every_request():
    async with pg_schema() as pool:
        def process():
            crm = MemoryAdapter()
            d = Dialer(crm, FakeBackend(), DialPolicy(**WIDE), clock=lambda: NOW, store=PgCallStore(pool))
            app = create_app(crm=crm, data=MemorySources(), llm=StubLlm(), dialer=d, tokens=parse_tokens("sup:supervisor,adm:admin"))
            return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t"), d
        (one, _), (two, d2) = process(), process()
        started = await one.post("/api/dialer/calls", json={"to": "01711000101", "from_number": "x", "mode": "ai"}, headers=H("sup"))
        cid = started.json()["id"]
        assert (await two.get(f"/api/dialer/calls/{cid}", headers=H("sup"))).json()["state"] == "dialing"  # process two knows a call process one placed
        await d2.mark_connected(cid)  # the telephony callback landed on process two
        assert (await one.get(f"/api/dialer/calls/{cid}", headers=H("sup"))).json()["state"] == "connected"
        assert (await two.post(f"/api/dialer/calls/{cid}/hold", json={"on": True}, headers=H("sup"))).json()["held"] is True
        assert (await one.post(f"/api/dialer/calls/{cid}/hangup", headers=H("sup"))).json()["state"] == "wrap"
        assert (await two.post(f"/api/dialer/calls/{cid}/wrapup", json={"disposition": "Resolved"}, headers=H("sup"))).json()["state"] == "ended"
        dup = await two.post("/api/dialer/calls", json={"to": "01811000214", "from_number": "x", "mode": "ai"}, headers=H("sup"))
        assert dup.status_code == 201 and dup.json()["id"] in [c["id"] for c in (await one.get("/api/dialer/calls", headers=H("sup"))).json()]
        await one.aclose(); await two.aclose()


@pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN")
async def test_old_finished_calls_are_purged_with_the_other_personal_data():
    from agent.retention import purge
    async with pg_schema() as pool:
        st = PgCallStore(pool)
        await st.create(call("old", "+8801711000101", started_at=datetime.now(timezone.utc) - timedelta(days=400), state="ended"))
        await st.create(call("recent", "+8801811000214", started_at=datetime.now(timezone.utc) - timedelta(days=5), state="ended"))
        await st.create(call("live-but-old", "+8801911000077", started_at=datetime.now(timezone.utc) - timedelta(days=400)))  # still active: never purged
        assert (await purge(pool, transcripts_days=365, dry_run=True))["dialer_calls_would_delete"] == 1
        assert (await purge(pool, transcripts_days=365))["dialer_calls_deleted"] == 1
        assert [c.id for c in await st.recent(10)] == ["recent", "live-but-old"]
