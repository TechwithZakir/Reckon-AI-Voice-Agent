from datetime import datetime, timedelta, timezone

from agent.crm.base import CallRecord, CrmError
from agent.crm.memory import MemoryAdapter
from agent.crm.retry import MAX_ATTEMPTS, MemoryRetryQueue, RetryingCrm, backoff_s, run_once


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t


class Flaky(MemoryAdapter):
    def __init__(self):
        super().__init__()
        self.down = True

    async def log_call(self, record):
        if self.down:
            raise CrmError("crm is down")
        await super().log_call(record)


def rec(cid="c1"):
    return CallRecord(cid, datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc), 30, "+8801711000101", "C-1001", "bn", "resolved", summary="s")


def test_backoff_grows_and_is_capped():
    assert [backoff_s(i) for i in range(4)] == [30, 60, 120, 240] and backoff_s(20) == 3600


async def test_outage_never_raises_and_replay_succeeds_once():
    clock, flaky = Clock(), Flaky()
    q = MemoryRetryQueue(clock)
    crm = RetryingCrm(flaky, q)
    await crm.log_call(rec())  # CRM is down: no exception reaches the call
    await crm.log_call(rec())  # double enqueue is a no-op
    assert len(q.rows) == 1
    assert await run_once(q, flaky) == {"done": 0, "failed": 1}  # still down: backs off
    assert await run_once(q, flaky) == {"done": 0, "failed": 0}  # not due yet
    flaky.down = False
    clock.t += timedelta(seconds=31)
    assert await run_once(q, flaky) == {"done": 1, "failed": 0}
    assert "c1" in flaky.call_logs
    clock.t += timedelta(hours=2)
    assert await run_once(q, flaky) == {"done": 0, "failed": 0}  # done items are not replayed


async def test_gives_up_after_max_attempts():
    clock, flaky = Clock(), Flaky()
    q = MemoryRetryQueue(clock)
    await RetryingCrm(flaky, q).log_call(rec())
    for _ in range(MAX_ATTEMPTS):
        clock.t += timedelta(hours=2)
        await run_once(q, flaky)
    assert q.rows[1]["status"] == "dead"


async def test_other_methods_pass_through():
    crm = RetryingCrm(MemoryAdapter(), MemoryRetryQueue())
    assert (await crm.find_customer_by_phone("01711000101")).id == "C-1001"
