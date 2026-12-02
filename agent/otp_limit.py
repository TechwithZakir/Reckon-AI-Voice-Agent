"""Limit how many verification codes get texted: per phone number and for the whole system, across calls and across processes.

Three layers, each cheaper to hit than the one before is to bypass:
- per call (CallSession.esc.max_otp_sends): one call cannot text an account holder over and over;
- per phone number (`limits`): someone who rings again and again cannot text the same account holder over and over (5 an hour, 10 a day by default);
- system-wide (`global_limits`): a caller who spoofs many different numbers gets each number its own allowance, so only a total cap bounds the
  texts (and the bill) sent in all. The default, 200 an hour and 1000 a day, is a placeholder: set it from your real volume.
A caller is identified by the number they ring from, and the code goes to that same number, so a separate "per caller ID" limit would count exactly what
the per-number limit already counts.
A send takes its slots before the text goes out and gives them back if the text could not be sent, so a gateway outage does not use up anyone's allowance.
Every refusal is written to the audit log (scope "number" or "global", last three digits only) and shows in /metrics.
Only the Postgres version holds across calls (each call runs in its own process); the in-memory one is for development and tests.
"""
from __future__ import annotations

import itertools
import json
import time
from typing import Any, Callable

from .crm.base import last_digits

DEFAULT_LIMITS = ((3600, 5), (86400, 10))            # per number: (window in seconds, most codes in that window)
DEFAULT_GLOBAL_LIMITS = ((3600, 200), (86400, 1000))  # whole system; a placeholder until you know your volume


class Denied:
    """acquire() returns this instead of a ticket. It is falsy, so `if not slot` works; `scope` says which limit stopped it."""

    def __init__(self, scope: str) -> None:
        self.scope = scope

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return f"Denied({self.scope!r})"


class MemoryOtpLimiter:
    def __init__(self, limits=DEFAULT_LIMITS, global_limits=DEFAULT_GLOBAL_LIMITS, clock: Callable[[], float] = time.time) -> None:
        self.limits, self.global_limits, self.clock = tuple(limits), tuple(global_limits), clock
        self._rows: dict[str, tuple[str, float]] = {}
        self._ids = itertools.count(1)
        self.denied: list[str] = []  # scope of every refusal, for tests

    async def acquire(self, number: str) -> str | Denied:
        key, now = last_digits(number), self.clock()
        every = [t for _, t in self._rows.values()]
        mine = [t for k, t in self._rows.values() if k == key]
        for scope, times, limits in (("number", mine, self.limits), ("global", every, self.global_limits)):
            if any(sum(1 for t in times if now - t < window) >= cap for window, cap in limits):
                self.denied.append(scope)
                return Denied(scope)
        ticket = str(next(self._ids))
        self._rows[ticket] = (key, now)
        return ticket

    async def release(self, ticket: str) -> None:
        self._rows.pop(ticket, None)


class PgOtpLimiter:
    def __init__(self, pool, limits=DEFAULT_LIMITS, global_limits=DEFAULT_GLOBAL_LIMITS) -> None:
        self.pool, self.limits, self.global_limits = pool, tuple(limits), tuple(global_limits)

    async def acquire(self, number: str) -> str | Denied:
        key = last_digits(number)
        async with self.pool.guard() as con:
            async with con.transaction():
                # One lock for every send: the check and the insert are one step, so no two calls can take the last slot together. Volume is low (a text per
                # verified call), and the lock is held for a few milliseconds.
                await con.execute("SELECT pg_advisory_xact_lock(hashtext('otp'))")
                for scope, where, limits in (("number", "phone_key = $1 AND ", self.limits), ("global", "", self.global_limits)):
                    for window, cap in limits:
                        sql = f"SELECT count(*) FROM otp_sends WHERE {where}sent_at > now() - make_interval(secs => ${2 if where else 1}::float8)"  # noqa: S608 - fixed text
                        n = await con.fetchval(sql, *((key, float(window)) if where else (float(window),)))
                        if n >= cap:
                            await con.execute("INSERT INTO audit_log (actor, action, target, detail) VALUES ('agent', 'otp.limited', $1, $2::jsonb)",
                                              scope, json.dumps({"number_ending": key[-3:], "window_s": window, "cap": cap}))
                            return Denied(scope)
                ticket = await con.fetchval("INSERT INTO otp_sends (phone_key) VALUES ($1) RETURNING id", key)
                await con.execute("DELETE FROM otp_sends WHERE sent_at < now() - interval '3 days'")  # keep the table small
        return str(ticket)

    async def release(self, ticket: str) -> None:
        async with self.pool.guard() as con:
            await con.execute("DELETE FROM otp_sends WHERE id = $1", int(ticket))


def _pairs(raw, default) -> tuple:
    return tuple((int(a), int(b)) for a, b in raw) if raw is not None else default


def build_otp_limiter(cfg: dict[str, Any], pool=None):
    """`otp.limits` and `otp.global_limits` in the tenant config: [[window_seconds, max_codes], ...]. Postgres when `data.source: postgres` (pass the call's shared pool)."""
    o = cfg.get("otp", {})
    limits, glob = _pairs(o.get("limits"), DEFAULT_LIMITS), _pairs(o.get("global_limits"), DEFAULT_GLOBAL_LIMITS)
    if cfg.get("data", {}).get("source", "memory") == "postgres":
        if pool is None:
            from .db import PgPool
            pool = PgPool(timeout_s=2.0)
        return PgOtpLimiter(pool, limits, glob)
    return MemoryOtpLimiter(limits, glob)
