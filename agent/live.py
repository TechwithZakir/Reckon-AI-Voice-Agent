"""Calls in progress, for the console's Live calls page: the agent writes one row per call and refreshes it as the call goes on; the page reads the rows.

A row not refreshed for five minutes is treated as ended (agent.ai.sources_pg), so a crashed worker cannot leave a call "live" for ever.
Failures here are logged and swallowed: showing a call on a screen must never disturb the call.
"""
from __future__ import annotations

import logging

log = logging.getLogger("live")


class NoLive:
    async def upsert(self, call_id: str, name: str, intent: str, sentiment: float, human: bool = False, turns: list | None = None, room: str = "") -> None: ...
    async def remove(self, call_id: str) -> None: ...
    async def count(self, exclude: str = "") -> int:
        return 0


class PgLive:
    def __init__(self, pool) -> None:
        self.pool = pool

    async def upsert(self, call_id: str, name: str, intent: str, sentiment: float, human: bool = False, turns: list | None = None, room: str = "") -> None:
        import json
        try:
            async with self.pool.guard() as con:
                await con.execute(
                    """INSERT INTO live_calls (id, name, intent, sentiment, human, turns, room, updated_at) VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, now())
                       ON CONFLICT (id) DO UPDATE SET name = $2, intent = $3, sentiment = $4, human = $5, turns = $6::jsonb, room = CASE WHEN $7 = '' THEN live_calls.room ELSE $7 END, updated_at = now()""",
                    call_id, name[:80], (intent or "—")[:80], float(sentiment or 0), human, json.dumps(turns or [], ensure_ascii=False), room)
        except Exception:  # noqa: BLE001
            log.warning("could not update the live-call row for %s", call_id)

    async def count(self, exclude: str = "") -> int:
        try:
            async with self.pool.guard() as con:
                return await con.fetchval("SELECT count(*) FROM live_calls WHERE id <> $1 AND updated_at > now() - interval '300 seconds'", exclude)
        except Exception:  # noqa: BLE001 - if the count is unavailable the call goes ahead
            return 0

    async def remove(self, call_id: str) -> None:
        try:
            async with self.pool.guard() as con:
                await con.execute("DELETE FROM live_calls WHERE id = $1", call_id)
        except Exception:  # noqa: BLE001
            log.warning("could not remove the live-call row for %s", call_id)


def build_live(pool=None):
    return PgLive(pool) if pool is not None else NoLive()
