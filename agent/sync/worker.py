"""Deliver outbox events to the outside CRMs (sinks), one sink at a time, one entity in order.

- Each event is delivered to each sink separately, so a Salesforce outage does not hold back Frappe.
- Events about one entity (one case, one appointment, one call) are delivered in the order they happened: while an earlier event of
  that entity is waiting, later ones wait too.
- A failure is retried with growing delays (30 s, 60 s ... up to an hour) and gives up as `dead` after 12 attempts. Dead events stay in
  the table for a person to read (`GET /api/ops/sync`) and can be retried (`POST /api/ops/sync/{id}/{sink}/retry`).
- A sink raises Skip when an event should deliberately not be synced (for example no matching contact), Defer when something it
  depends on has not been delivered yet (for example the case a note belongs to).
Run: `python -m agent.sync`.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Protocol

from ..crm.retry import MAX_ATTEMPTS, backoff_s

log = logging.getLogger("sync")
LEASE_S = 120
DEFER_S = 30
DEFER_GIVE_UP_S = 3600


class Skip(Exception):
    """Deliberately not synced. The event is marked done with this reason as its note."""


class Defer(Exception):
    """Something this event depends on has not been delivered yet; try again soon without counting an attempt."""


class Links:
    """Which record in the outside system matches ours, for one sink. '' means deliberately not synced."""

    def __init__(self, pool, sink: str) -> None:
        self.pool, self.sink = pool, sink

    async def get(self, entity: str) -> str | None:
        async with self.pool.guard() as con:
            return await con.fetchval("SELECT external_id FROM sync_links WHERE sink = $1 AND entity = $2", self.sink, entity)

    async def set(self, entity: str, external_id: str) -> None:
        async with self.pool.guard() as con:
            await con.execute("INSERT INTO sync_links (sink, entity, external_id) VALUES ($1, $2, $3) "
                              "ON CONFLICT (sink, entity) DO UPDATE SET external_id = EXCLUDED.external_id", self.sink, entity, external_id)


class Local:
    """Read access to our own records, for sinks that need a phone number or an owner."""

    def __init__(self, pool) -> None:
        self.pool = pool

    async def customer(self, customer_id: str) -> dict | None:
        async with self.pool.guard() as con:
            r = await con.fetchrow("SELECT id, name, phone, email FROM customers WHERE id = $1", customer_id)
        return dict(r) if r else None

    async def case_customer_id(self, case_id: str) -> str | None:
        async with self.pool.guard() as con:
            return await con.fetchval("SELECT customer_id FROM cases WHERE id = $1", case_id)


class Sink(Protocol):
    name: str
    kinds: frozenset[str]

    async def deliver(self, kind: str, payload: dict, outbox_id: int, links: Links, local: Local) -> str | None: ...


async def seed(pool, sink_names: list[str]) -> None:
    async with pool.guard() as con:
        for name in sink_names:
            await con.execute("INSERT INTO sync_deliveries (outbox_id, sink) SELECT id, $1 FROM sync_outbox ON CONFLICT DO NOTHING", name)


async def _claim(pool, sink: str, limit: int) -> list[dict]:
    async with pool.guard() as con:
        rows = await con.fetch(
            """UPDATE sync_deliveries SET next_attempt_at = now() + make_interval(secs => $3)
               WHERE (outbox_id, sink) IN (
                   SELECT d.outbox_id, d.sink FROM sync_deliveries d JOIN sync_outbox o ON o.id = d.outbox_id
                   WHERE d.sink = $1 AND d.status = 'pending' AND d.next_attempt_at <= now()
                     AND NOT EXISTS (SELECT 1 FROM sync_deliveries d2 JOIN sync_outbox o2 ON o2.id = d2.outbox_id
                                     WHERE d2.sink = d.sink AND o2.entity = o.entity AND o2.id < o.id AND d2.status = 'pending')
                   ORDER BY d.outbox_id LIMIT $2 FOR UPDATE OF d SKIP LOCKED)
               RETURNING outbox_id, attempts,
                         (SELECT kind FROM sync_outbox WHERE id = outbox_id) AS kind,
                         (SELECT payload FROM sync_outbox WHERE id = outbox_id) AS payload,
                         (SELECT created_at < now() - make_interval(secs => $4) FROM sync_outbox WHERE id = outbox_id) AS stale""",
            sink, limit, float(LEASE_S), float(DEFER_GIVE_UP_S))
    return sorted(rows, key=lambda r: r["outbox_id"])


async def _finish(pool, sink: str, oid: int, status: str, *, attempts: int | None = None, error: str | None = None, note: str | None = None, delay_s: float = 0) -> None:
    async with pool.guard() as con:
        await con.execute(
            """UPDATE sync_deliveries SET status = $3, attempts = coalesce($4, attempts), last_error = $5, note = coalesce($6, note),
                      next_attempt_at = now() + make_interval(secs => $7), delivered_at = CASE WHEN $3 = 'done' THEN now() ELSE delivered_at END
               WHERE outbox_id = $1 AND sink = $2""", oid, sink, status, attempts, error, note, float(delay_s))


async def run_once(pool, sinks: list[Sink], limit: int = 50) -> dict[str, int]:
    """One pass over every sink. Returns counts of done, skipped, deferred, retried and dead deliveries."""
    stats = {"done": 0, "skipped": 0, "deferred": 0, "retried": 0, "dead": 0}
    await seed(pool, [s.name for s in sinks])
    local = Local(pool)
    for sink in sinks:
        links = Links(pool, sink.name)
        for row in await _claim(pool, sink.name, limit):
            oid, kind = row["outbox_id"], row["kind"]
            payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
            if kind not in sink.kinds:
                await _finish(pool, sink.name, oid, "done", note=f"skipped: {sink.name} does not take {kind}")
                stats["skipped"] += 1
                continue
            try:
                note = await sink.deliver(kind, payload, oid, links, local)
            except Skip as e:
                await _finish(pool, sink.name, oid, "done", note=f"skipped: {e}")
                stats["skipped"] += 1
            except Defer as e:
                if row["stale"]:
                    await _finish(pool, sink.name, oid, "dead", error=f"a prerequisite was never delivered: {e}")
                    stats["dead"] += 1
                else:
                    await _finish(pool, sink.name, oid, "pending", note=f"waiting: {e}", delay_s=DEFER_S)
                    stats["deferred"] += 1
            except Exception as e:  # noqa: BLE001 - any failure of an outside system is retried, never raised into a call
                attempts = row["attempts"] + 1
                msg = f"{type(e).__name__}: {str(e)[:300]}"
                if attempts >= MAX_ATTEMPTS:
                    await _finish(pool, sink.name, oid, "dead", attempts=attempts, error=msg)
                    stats["dead"] += 1
                else:
                    await _finish(pool, sink.name, oid, "pending", attempts=attempts, error=msg, delay_s=backoff_s(row["attempts"]))
                    stats["retried"] += 1
                log.warning("sync %s event %s failed (%s), attempt %d", sink.name, oid, type(e).__name__, attempts)
            else:
                await _finish(pool, sink.name, oid, "done", note=note or "")
                stats["done"] += 1
    return stats


async def prune(pool, days: int = 30) -> int:
    """Forget delivered events older than `days`. Events with a pending or dead delivery are kept."""
    async with pool.guard() as con:
        return int(await con.fetchval(
            """WITH gone AS (DELETE FROM sync_outbox o WHERE o.created_at < now() - make_interval(days => $1)
                              AND NOT EXISTS (SELECT 1 FROM sync_deliveries d WHERE d.outbox_id = o.id AND d.status <> 'done') RETURNING 1)
               SELECT count(*) FROM gone""", days))


async def status(pool) -> dict[str, Any]:
    async with pool.guard() as con:
        counts = await con.fetch("SELECT sink, status, count(*) n FROM sync_deliveries GROUP BY 1, 2")
        problems = await con.fetch(
            """SELECT d.outbox_id, d.sink, d.status, d.attempts, d.last_error, d.note, o.kind, o.entity, o.created_at
               FROM sync_deliveries d JOIN sync_outbox o ON o.id = d.outbox_id
               WHERE d.status = 'dead' OR (d.status = 'pending' AND d.attempts > 0) ORDER BY d.outbox_id DESC LIMIT 25""")
    by: dict[str, dict[str, int]] = {}
    for r in counts:
        by.setdefault(r["sink"], {})[r["status"]] = r["n"]
    return {"sinks": by, "problems": [{**dict(r), "created_at": r["created_at"].isoformat()} for r in problems]}


async def retry(pool, outbox_id: int, sink: str) -> bool:
    async with pool.guard() as con:
        return bool(await con.fetchval(
            "UPDATE sync_deliveries SET status = 'pending', attempts = 0, next_attempt_at = now(), last_error = NULL "
            "WHERE outbox_id = $1 AND sink = $2 AND status = 'dead' RETURNING 1", outbox_id, sink))


async def run_forever(pool, sinks: list[Sink], every_s: float = 5) -> None:
    ticks = 0
    while True:
        try:
            s = await run_once(pool, sinks)
            if any(s.values()):
                log.info("sync pass: %s", s)
            ticks += 1
            if ticks % 720 == 0:  # about hourly
                await prune(pool)
        except Exception:  # noqa: BLE001 - keep the worker alive through a database blip
            log.exception("sync pass failed")
        await asyncio.sleep(every_s)
