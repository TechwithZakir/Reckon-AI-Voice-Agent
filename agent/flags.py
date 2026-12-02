"""Runtime switches shared by the API process and the agent workers. The one that matters is `kill_switch`: while on, every new call
goes straight to a person and the dialer places no AI calls. When the database cannot be read the default is to carry on (a blip must not stop every call, and tool failures
already hand calls off); `kill_switch.if_unreadable: handoff` in the tenant config makes an unreadable switch count as on instead. The API reports the real state."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

log = logging.getLogger("flags")
KILL_SWITCH = "kill_switch"


class MemoryFlags:
    def __init__(self) -> None:
        self._v: dict[str, tuple[bool, str, datetime]] = {}

    async def get(self, key: str) -> dict:
        v = self._v.get(key)
        return {"on": v[0], "updated_by": v[1], "updated_at": v[2].isoformat()} if v else {"on": False, "updated_by": "", "updated_at": None}

    async def set(self, key: str, on: bool, actor: str) -> dict:
        self._v[key] = (on, actor, datetime.now(timezone.utc))
        return await self.get(key)

    async def is_on(self, key: str) -> bool:
        return (await self.get(key))["on"]

    async def aclose(self) -> None:
        return None


class PgFlags:
    def __init__(self, pool, if_unreadable: bool = False) -> None:
        self.pool = pool
        self.if_unreadable = if_unreadable  # what is_on answers when the database cannot be read: False = carry on (default), True = treat the switch as on

    async def get(self, key: str) -> dict:
        async with self.pool.guard() as con:
            r = await con.fetchrow("SELECT value, updated_by, updated_at FROM system_flags WHERE key = $1", key)
        return {"on": r["value"], "updated_by": r["updated_by"], "updated_at": r["updated_at"].isoformat()} if r else {"on": False, "updated_by": "", "updated_at": None}

    async def set(self, key: str, on: bool, actor: str) -> dict:
        async with self.pool.guard() as con:
            await con.execute(
                """INSERT INTO system_flags (key, value, updated_by) VALUES ($1, $2, $3)
                   ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""", key, on, actor)
        return await self.get(key)

    async def aclose(self) -> None:
        await self.pool.close()

    async def is_on(self, key: str) -> bool:
        try:
            return (await asyncio.wait_for(self.get(key), 1.5))["on"]  # a slow database must not hold up the greeting
        except Exception:  # noqa: BLE001 - what to do is a setting, see module docstring
            log.exception("could not read flag %s; treating it as %s", key, "on" if self.if_unreadable else "off")
            return self.if_unreadable


def build_flags(cfg: dict, pool=None):
    """The same store the admin API uses: Postgres when `data.source: postgres`, else in-process (single process, development only)."""
    if cfg.get("data", {}).get("source", "memory") == "postgres":
        from .db import PgPool
        return PgFlags(pool or PgPool(timeout_s=1.0), if_unreadable=cfg.get("kill_switch", {}).get("if_unreadable", "continue") == "handoff")
    return MemoryFlags()
