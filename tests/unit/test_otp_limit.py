"""Verification codes per phone number and for the whole system, across calls and processes."""
import asyncio

import httpx
import pytest
from conftest import DSN, pg_schema

from agent.crm.base import CrmError
from agent.crm.memory import MemoryAdapter
from agent.otp_limit import DEFAULT_GLOBAL_LIMITS, DEFAULT_LIMITS, Denied, MemoryOtpLimiter, PgOtpLimiter, build_otp_limiter
from agent.sms import SmsError
from agent.state_machine import CallSession
from agent.tools.core import Tools

NO_GLOBAL = ((86400, 10_000),)


@pytest.fixture(params=["memory", "postgres"])
async def limiter(request):
    """A factory for limiters with chosen limits."""
    if request.param == "memory":
        now = [1000.0]
        yield lambda limits=DEFAULT_LIMITS, glob=NO_GLOBAL: MemoryOtpLimiter(limits, glob, clock=lambda: now[0])
    elif not DSN:
        pytest.skip("set TEST_PG_DSN to run the Postgres variant")
    else:
        async with pg_schema() as pool:
            yield lambda limits=DEFAULT_LIMITS, glob=NO_GLOBAL: PgOtpLimiter(pool, limits, glob)


async def test_a_number_gets_its_allowance_and_then_no_more(limiter):
    lim = limiter(((3600, 3), (86400, 10)))
    tickets = [await lim.acquire("+8801711000101") for _ in range(3)]
    assert all(tickets)
    refused = await lim.acquire("+8801711000101")
    assert not refused and isinstance(refused, Denied) and refused.scope == "number"
    assert await lim.acquire("+8801811000214")  # another number is unaffected


async def test_every_way_of_writing_a_number_counts_against_the_same_allowance(limiter):
    lim = limiter(((3600, 2), (86400, 10)))
    assert await lim.acquire("01711000101") and await lim.acquire("+880 1711-000101")
    assert not await lim.acquire("008801711000101") and not await lim.acquire("1711000101")


async def test_a_slot_given_back_can_be_used_again(limiter):
    lim = limiter(((3600, 1), (86400, 10)))
    t = await lim.acquire("01711000101")
    assert not await lim.acquire("01711000101")
    await lim.release(t)
    await lim.release(t)  # giving back twice is harmless
    assert await lim.acquire("01711000101")


async def test_the_daily_limit_applies_even_when_the_hourly_one_has_room(limiter):
    lim = limiter(((3600, 100), (86400, 2)))
    assert await lim.acquire("01711000101") and await lim.acquire("01711000101") and not await lim.acquire("01711000101")


async def test_ten_calls_at_once_cannot_take_more_than_the_allowance(limiter):
    lim = limiter(((3600, 4), (86400, 10)))
    got = await asyncio.gather(*[lim.acquire("01711000101") for _ in range(10)])
    assert sum(bool(g) for g in got) == 4


async def test_the_whole_system_has_a_cap_however_many_different_numbers_are_used(limiter):
    lim = limiter(((3600, 5), (86400, 50)), ((3600, 3), (86400, 100)))
    spoofed = [f"0171100{i:04d}" for i in range(6)]  # six different numbers, each far below its own allowance
    got = [await lim.acquire(n) for n in spoofed]
    assert [bool(g) for g in got] == [True, True, True, False, False, False]
    assert all(isinstance(g, Denied) and g.scope == "global" for g in got[3:])
    await lim.release(got[0])
    assert await lim.acquire("01999999999")  # a slot given back is available to anyone


async def test_ten_calls_from_ten_numbers_at_once_cannot_pass_the_system_cap(limiter):
    lim = limiter(((3600, 5), (86400, 50)), ((3600, 4), (86400, 100)))
    got = await asyncio.gather(*[lim.acquire(f"0171100{i:04d}") for i in range(10)])
    assert sum(bool(g) for g in got) == 4


async def test_the_allowance_comes_back_as_time_passes():
    now = [1000.0]
    lim = MemoryOtpLimiter(((3600, 2), (86400, 10)), ((3600, 100),), clock=lambda: now[0])
    await lim.acquire("01711000101"); await lim.acquire("01711000101")
    assert not await lim.acquire("01711000101")
    now[0] += 3601
    assert await lim.acquire("01711000101")


@pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN")
async def test_two_processes_share_one_allowance_old_rows_are_cleared_and_refusals_are_recorded():
    async with pg_schema() as pool:
        a, b = PgOtpLimiter(pool, ((3600, 3), (86400, 10)), ((3600, 100),)), PgOtpLimiter(pool, ((3600, 3), (86400, 10)), ((3600, 100),))
        assert await a.acquire("01711000101") and await b.acquire("01711000101") and await a.acquire("01711000101")
        assert not await b.acquire("01711000101")  # three used across two processes
        async with pool.guard() as con:
            row = await con.fetchrow("SELECT actor, target, detail FROM audit_log WHERE action = 'otp.limited'")
        assert row["actor"] == "agent" and row["target"] == "number" and '"number_ending": "101"' in str(row["detail"]) and "01711000101" not in str(row["detail"])
        async with pool.guard() as con:
            await con.execute("UPDATE otp_sends SET sent_at = now() - interval '4 days'")
        assert await b.acquire("01711000101")
        async with pool.guard() as con:
            assert await con.fetchval("SELECT count(*) FROM otp_sends") == 1  # the four-day-old rows were deleted


# ---------------------------------------------------------------- in the agent's tools
def call(limiter, sms=None, phone="01711000101"):
    sent = []

    async def ok(to, text): sent.append(to)
    t = Tools(MemoryAdapter(), CallSession(phone=phone), sms or ok, otp_limiter=limiter)
    return t, sent


async def test_the_limit_holds_across_separate_calls_to_the_same_number():
    lim = MemoryOtpLimiter(((3600, 2), (86400, 10)), NO_GLOBAL)
    results = []
    for _ in range(3):  # three different calls from the same account holder's number
        t, sent = call(lim)
        await t.identify_customer()
        results.append(await t.send_otp())
    assert [r["ok"] for r in results] == [True, True, False]
    assert "human agent" in results[2]["error"] and "recently" in results[2]["error"]


async def test_when_the_system_cap_stops_a_code_the_agent_is_told_it_is_temporary_not_blamed_on_the_caller():
    lim = MemoryOtpLimiter(DEFAULT_LIMITS, ((3600, 1), (86400, 10)))
    first, _ = call(lim, phone="01711000101")
    await first.identify_customer()
    assert (await first.send_otp())["ok"] is True
    second, sent = call(lim, phone="01811000214")  # a different customer, well within their own allowance
    await second.identify_customer()
    r = await second.send_otp()
    assert r["ok"] is False and "temporarily unavailable" in r["error"] and "human agent" in r["error"] and sent == []


async def test_a_text_that_could_not_be_sent_does_not_use_up_the_allowance():
    lim = MemoryOtpLimiter(((3600, 1), (86400, 10)), ((3600, 1), (86400, 10)))

    async def down(to, text): raise SmsError("sms gateway returned 503")
    t, _ = call(lim, sms=down)
    await t.identify_customer()
    assert (await t.send_otp())["ok"] is False
    t2, sent = call(lim)
    await t2.identify_customer()
    assert (await t2.send_otp())["ok"] is True and len(sent) == 1  # both the number's and the system's slot were given back


async def test_the_limit_follows_the_number_on_file_not_the_way_the_caller_id_is_written():
    lim = MemoryOtpLimiter(((3600, 1), (86400, 10)), NO_GLOBAL)
    t, sent = call(lim, phone="01711000101")
    await t.identify_customer()
    await t.send_otp()
    t2, sent2 = call(lim, phone="+880 1711 000101")
    await t2.identify_customer()
    assert (await t2.send_otp())["ok"] is False and sent2 == []


async def test_a_limiter_outage_is_a_failed_tool_not_a_crashed_call_and_nothing_is_sent():
    class Down:
        async def acquire(self, n): raise CrmError("database down")
        async def release(self, t): pass
    t, sent = call(Down())
    await t.identify_customer()
    r = await t.send_otp()
    assert r == {"ok": False, "error": "crm_unavailable"} and sent == [] and t.s.tool_failures == 1  # no code goes out without a working limit


async def test_a_limiter_that_just_says_none_is_still_a_refusal():
    class Plain:
        async def acquire(self, n): return None
        async def release(self, t): pass
    t, sent = call(Plain())
    await t.identify_customer()
    assert (await t.send_otp())["ok"] is False and sent == []


async def test_without_a_limiter_only_the_per_call_limit_applies():
    t, sent = call(None)
    await t.identify_customer()
    assert [(await t.send_otp())["ok"] for _ in range(4)] == [True, True, True, False] and len(sent) == 3


def test_config_chooses_the_limiter_and_its_limits():
    assert isinstance(build_otp_limiter({}), MemoryOtpLimiter)
    lim = build_otp_limiter({"otp": {"limits": [[60, 1]], "global_limits": [[60, 7]]}})
    assert lim.limits == ((60, 1),) and lim.global_limits == ((60, 7),)
    pg = build_otp_limiter({"data": {"source": "postgres"}}, pool=object())
    assert isinstance(pg, PgOtpLimiter) and pg.limits == DEFAULT_LIMITS and pg.global_limits == DEFAULT_GLOBAL_LIMITS


# ---------------------------------------------------------------- operations: the numbers an operator watches
@pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN")
async def test_sends_and_refusals_show_in_metrics_and_the_alerts_use_real_metric_names():
    from agent.ai.llm import StubLlm
    from agent.ai.sources_pg import PgSources
    from agent.dialer import DialPolicy, Dialer, FakeBackend
    from api.app import create_app
    async with pg_schema() as pool:
        lim = PgOtpLimiter(pool, ((3600, 2), (86400, 10)), ((3600, 3), (86400, 100)))
        for n in ("01711000101", "01711000101", "01711000101", "01811000214", "01911000077", "01955000111"):
            await lim.acquire(n)  # two sent to one number, a third refused (number), the fourth number is the third text sent, then the cap stops the last two
        crm = MemoryAdapter()
        app = create_app(crm=crm, data=PgSources(pool), llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens={}, metrics_token="scrape")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            text = (await c.get("/metrics", headers={"Authorization": "Bearer scrape"})).text
        assert "voice_otp_sends_1h 3" in text and 'voice_otp_limited_1h{scope="number"} 1' in text and 'voice_otp_limited_1h{scope="global"} 2' in text
