"""Where outbound calls are kept while the console is working with them.

MemoryCallStore keeps them in the API process (development, tests). PgCallStore keeps them in Postgres, so any number of API processes can serve the
same calls and a restart forgets nothing. Every change is a compare-and-set on the call's state ("move to wrap-up, but only if it is still connected"),
so two processes acting at once cannot both win, and a number can have only one active call at a time (a unique index in Postgres).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

ACTIVE = ("dialing", "connected")
EDITABLE = {"state", "held", "connected_at", "ended_at", "disposition", "note", "mode"}
DIALING_TIMEOUT_S = 600      # a call still "dialing" after ten minutes never got a result: it is closed as no answer
CONNECTED_TIMEOUT_S = 14400  # a call "connected" for four hours lost its hang-up signal: it is closed as timed out


@dataclass
class OutboundCall:
    id: str
    to: str
    from_number: str
    mode: str  # ai | human
    customer_id: str | None
    started_at: datetime
    state: str = "dialing"  # dialing | connected | wrap | ended
    held: bool = False
    connected_at: datetime | None = None
    ended_at: datetime | None = None
    disposition: str | None = None
    note: str = ""
    actor: str = ""
    room: str = ""

    def public(self) -> dict:
        return {"id": self.id, "to": self.to, "from": self.from_number, "mode": self.mode, "customer_id": self.customer_id,
                "state": self.state, "held": self.held, "started_at": self.started_at.isoformat(), "disposition": self.disposition,
                "crm_match": self.customer_id is not None}


class AlreadyActive(Exception):
    """This number already has a call that is dialing or connected."""


class CallStore(Protocol):
    async def create(self, call: OutboundCall) -> None: ...
    async def get(self, call_id: str) -> OutboundCall: ...  # raises KeyError
    async def exists(self, call_id: str) -> bool: ...
    async def update(self, call_id: str, expect: tuple[str, ...] | None, **fields) -> OutboundCall | None: ...  # None: the state was not as expected
    async def remove(self, call_id: str) -> None: ...
    async def recent(self, limit: int) -> list[OutboundCall]: ...
    async def count_since(self, since: datetime) -> int: ...
    async def expire_stale(self, now: datetime) -> int: ...


def _stale_fields(c: OutboundCall, now: datetime) -> dict | None:
    if c.state == "dialing" and (now - c.started_at).total_seconds() > DIALING_TIMEOUT_S:
        return {"state": "ended", "ended_at": now, "disposition": "No answer"}
    if c.state == "connected" and c.connected_at and (now - c.connected_at).total_seconds() > CONNECTED_TIMEOUT_S:
        return {"state": "ended", "ended_at": now, "disposition": "Timed out"}
    return None


class MemoryCallStore:
    def __init__(self) -> None:
        self.calls: dict[str, OutboundCall] = {}

    async def create(self, call: OutboundCall) -> None:
        if any(c.to == call.to and c.state in ACTIVE for c in self.calls.values()):
            raise AlreadyActive(call.to)
        self.calls[call.id] = call

    async def get(self, call_id: str) -> OutboundCall:
        return self.calls[call_id]

    async def exists(self, call_id: str) -> bool:
        return call_id in self.calls

    async def update(self, call_id, expect, **fields):
        bad = set(fields) - EDITABLE
        if bad:
            raise ValueError(f"cannot change {sorted(bad)}")
        c = self.calls[call_id]
        if expect is not None and c.state not in expect:
            return None
        for k, v in fields.items():
            setattr(c, k, v)
        return c

    async def remove(self, call_id: str) -> None:
        self.calls.pop(call_id, None)

    async def recent(self, limit: int) -> list[OutboundCall]:
        return sorted(self.calls.values(), key=lambda c: c.started_at, reverse=True)[:limit]

    async def count_since(self, since: datetime) -> int:
        return sum(1 for c in self.calls.values() if c.started_at >= since)

    async def expire_stale(self, now: datetime) -> int:
        n = 0
        for c in self.calls.values():
            f = _stale_fields(c, now)
            if f:
                for k, v in f.items():
                    setattr(c, k, v)
                n += 1
        return n


class PgCallStore:
    def __init__(self, pool) -> None:
        self.pool = pool

    @staticmethod
    def _row(r) -> OutboundCall:
        return OutboundCall(r["id"], r["to_number"], r["from_number"], r["mode"], r["customer_id"], r["started_at"], r["state"], r["held"], r["connected_at"],
                            r["ended_at"], r["disposition"], r["note"], r["actor"], r["room"])

    async def create(self, c: OutboundCall) -> None:
        import asyncpg
        try:
            async with self.pool.guard() as con:
                await con.execute(
                    """INSERT INTO dialer_calls (id, to_number, from_number, mode, customer_id, started_at, state, held, connected_at, ended_at, disposition, note, actor, room)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)""",
                    c.id, c.to, c.from_number, c.mode, c.customer_id, c.started_at, c.state, c.held, c.connected_at, c.ended_at, c.disposition, c.note, c.actor, c.room)
        except asyncpg.UniqueViolationError:
            raise AlreadyActive(c.to) from None

    async def get(self, call_id: str) -> OutboundCall:
        async with self.pool.guard() as con:
            r = await con.fetchrow("SELECT * FROM dialer_calls WHERE id = $1", call_id)
        if r is None:
            raise KeyError(call_id)
        return self._row(r)

    async def exists(self, call_id: str) -> bool:
        async with self.pool.guard() as con:
            return bool(await con.fetchval("SELECT 1 FROM dialer_calls WHERE id = $1", call_id))

    async def update(self, call_id, expect, **fields):
        bad = set(fields) - EDITABLE
        if bad:
            raise ValueError(f"cannot change {sorted(bad)}")
        if not fields:
            return await self.get(call_id)
        sets = ", ".join(f"{k} = ${i + 3}" for i, k in enumerate(fields))  # column names come from the EDITABLE whitelist, values are parameters
        async with self.pool.guard() as con:
            r = await con.fetchrow(f"UPDATE dialer_calls SET {sets} WHERE id = $1 AND ($2::text[] IS NULL OR state = ANY($2)) RETURNING *",  # noqa: S608
                                   call_id, list(expect) if expect is not None else None, *fields.values())
        return self._row(r) if r else None

    async def remove(self, call_id: str) -> None:
        async with self.pool.guard() as con:
            await con.execute("DELETE FROM dialer_calls WHERE id = $1", call_id)

    async def recent(self, limit: int) -> list[OutboundCall]:
        async with self.pool.guard() as con:
            return [self._row(r) for r in await con.fetch("SELECT * FROM dialer_calls ORDER BY started_at DESC LIMIT $1", limit)]

    async def count_since(self, since: datetime) -> int:
        async with self.pool.guard() as con:
            return int(await con.fetchval("SELECT count(*) FROM dialer_calls WHERE started_at >= $1", since))

    async def expire_stale(self, now: datetime) -> int:
        async with self.pool.guard() as con:
            rows = await con.fetch(
                """UPDATE dialer_calls SET state = 'ended', ended_at = $1::timestamptz,
                          disposition = CASE WHEN connected_at IS NULL THEN 'No answer' ELSE 'Timed out' END
                   WHERE (state = 'dialing' AND started_at < $1::timestamptz - make_interval(secs => $2::float8))
                      OR (state = 'connected' AND connected_at < $1::timestamptz - make_interval(secs => $3::float8)) RETURNING id""",
                now, float(DIALING_TIMEOUT_S), float(CONNECTED_TIMEOUT_S))
        return len(rows)


__all__ = ["OutboundCall", "AlreadyActive", "CallStore", "MemoryCallStore", "PgCallStore", "ACTIVE"]
