"""Durable retry for CRM call logs, so a CRM outage never touches a live call.

RetryingCrm wraps any adapter. log_call is tried once; on failure the record goes to a queue (keyed on the call id, so a
double enqueue is a no-op) and a worker (`python -m agent.crm.retry`) replays it with exponential backoff. Replays are
safe because every adapter's log_call is idempotent on the call id. Other methods pass straight through.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Protocol

from .base import CallRecord, CrmAdapter

log = logging.getLogger("crm.retry")
MAX_ATTEMPTS = 12
LEASE_S = 60


def backoff_s(attempts: int) -> int:
    """30 s, 60 s, 120 s ... capped at one hour."""
    return min(30 * 2 ** attempts, 3600)


@dataclass
class Item:
    id: int
    kind: str
    key: str
    payload: dict[str, Any]
    attempts: int


class RetryQueue(Protocol):
    async def enqueue(self, kind: str, key: str, payload: dict[str, Any]) -> None: ...
    async def claim_due(self, limit: int = 20) -> list[Item]: ...
    async def done(self, item_id: int) -> None: ...
    async def failed(self, item: Item, error: str) -> None: ...


class MemoryRetryQueue:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.clock, self.rows, self._n = clock, {}, 0

    async def enqueue(self, kind, key, payload):
        if any(r["kind"] == kind and r["key"] == key for r in self.rows.values()):
            return
        self._n += 1
        self.rows[self._n] = {"id": self._n, "kind": kind, "key": key, "payload": payload, "status": "pending", "attempts": 0,
                              "next": self.clock(), "error": None}

    async def claim_due(self, limit=20):
        now, out = self.clock(), []
        for r in self.rows.values():
            if r["status"] == "pending" and r["next"] <= now and len(out) < limit:
                r["next"] = now + timedelta(seconds=LEASE_S)
                out.append(Item(r["id"], r["kind"], r["key"], r["payload"], r["attempts"]))
        return out

    async def done(self, item_id):
        self.rows[item_id]["status"] = "done"

    async def failed(self, item, error):
        r = self.rows[item.id]
        r["attempts"], r["error"] = item.attempts + 1, error
        if r["attempts"] >= MAX_ATTEMPTS:
            r["status"] = "dead"
        else:
            r["next"] = self.clock() + timedelta(seconds=backoff_s(item.attempts))


class PgRetryQueue:
    def __init__(self, pool) -> None:
        self.pool = pool

    async def enqueue(self, kind, key, payload):
        import json
        async with self.pool.guard() as con:
            await con.execute("INSERT INTO retry_queue (kind, idempotency_key, payload) VALUES ($1, $2, $3::jsonb) ON CONFLICT DO NOTHING",
                              kind, key, json.dumps(payload, ensure_ascii=False))

    async def claim_due(self, limit=20):
        import json
        async with self.pool.guard() as con:
            rows = await con.fetch(
                """UPDATE retry_queue SET next_attempt_at = now() + make_interval(secs => $2)
                   WHERE id IN (SELECT id FROM retry_queue WHERE status = 'pending' AND next_attempt_at <= now()
                                ORDER BY next_attempt_at LIMIT $1 FOR UPDATE SKIP LOCKED)
                   RETURNING id, kind, idempotency_key, payload, attempts""", limit, float(LEASE_S))
        return [Item(r["id"], r["kind"], r["idempotency_key"], json.loads(r["payload"]) if isinstance(r["payload"], str) else r["payload"], r["attempts"]) for r in rows]

    async def done(self, item_id):
        async with self.pool.guard() as con:
            await con.execute("UPDATE retry_queue SET status = 'done', last_error = NULL WHERE id = $1", item_id)

    async def failed(self, item, error):
        attempts = item.attempts + 1
        async with self.pool.guard() as con:
            await con.execute(
                "UPDATE retry_queue SET attempts = $2, last_error = $3, status = $4, next_attempt_at = now() + make_interval(secs => $5) WHERE id = $1",
                item.id, attempts, error[:500], "dead" if attempts >= MAX_ATTEMPTS else "pending", float(backoff_s(item.attempts)))


class RetryingCrm:
    def __init__(self, inner: CrmAdapter, queue: RetryQueue) -> None:
        self.inner, self.queue = inner, queue

    def __getattr__(self, name):  # every other adapter method is untouched
        return getattr(self.inner, name)

    async def log_call(self, record: CallRecord) -> None:
        try:
            await self.inner.log_call(record)
        except Exception as e:  # noqa: BLE001 - a CRM or queue failure must never reach the call
            log.warning("log_call for %s failed (%s); queued for retry", record.call_id, type(e).__name__)
            try:
                await self.queue.enqueue("log_call", record.call_id, record.to_dict())
            except Exception:  # noqa: BLE001
                log.exception("could not queue call log %s; it is lost unless the caller retries", record.call_id)


async def run_once(queue: RetryQueue, crm: CrmAdapter, limit: int = 20) -> dict[str, int]:
    stats = {"done": 0, "failed": 0}
    for item in await queue.claim_due(limit):
        try:
            if item.kind != "log_call":
                raise ValueError(f"unknown kind {item.kind}")
            await crm.log_call(CallRecord.from_dict(item.payload))
            await queue.done(item.id)
            stats["done"] += 1
        except Exception as e:  # noqa: BLE001
            await queue.failed(item, f"{type(e).__name__}: {e}")
            stats["failed"] += 1
    return stats


async def run_forever(queue: RetryQueue, crm: CrmAdapter, every_s: float = 15) -> None:
    while True:
        try:
            s = await run_once(queue, crm)
            if s["done"] or s["failed"]:
                log.info("retry run: %s", s)
        except Exception:  # noqa: BLE001 - keep the worker alive through a database blip
            log.exception("retry run failed")
        await asyncio.sleep(every_s)


def main() -> None:  # python -m agent.crm.retry


    from ..db import PgPool
    from ..config import load_config
    from . import build_adapter

    logging.basicConfig(level=logging.INFO)
    cfg = load_config()
    crm = build_adapter({**cfg["crm"], "retry_queue": False})  # the worker replays into the real adapter, never into the queue
    asyncio.run(run_forever(PgRetryQueue(PgPool()), crm))


if __name__ == "__main__":
    main()
