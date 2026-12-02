"""Where the console keeps what staff configure: numbered settings versions and the encrypted keys of outside services.

PgAppStore uses the project's Postgres (tables app_settings_versions and app_secrets in db/schema.sql). MemoryAppStore keeps the same things in the process,
and in a JSON file when given a path, so a local run without a database still remembers them. Keys are stored encrypted (agent.integrations.SecretBox);
the store itself only ever sees the encrypted text.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .appsettings import DEFAULTS, SettingsInvalid, validate

log = logging.getLogger("appstore")


class NoSuchVersion(KeyError):
    pass


def _good(data: Any) -> dict:
    try:
        return validate(data or {})
    except SettingsInvalid:
        log.exception("the saved settings are no longer valid; using the defaults")
        return validate(DEFAULTS)


class MemoryAppStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else None
        self._v: list[dict] = []
        self._sec: dict[str, dict] = {}
        if self.path and self.path.exists():
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                self._v, self._sec = d.get("versions", []), d.get("secrets", {})
            except (OSError, ValueError):
                log.exception("could not read %s; starting empty", self.path)

    def _flush(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"versions": self._v, "secrets": self._sec}, f)
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    async def current(self) -> dict:
        return _good(self._v[-1]["data"] if self._v else None)

    async def versions(self, limit: int = 20) -> list[dict]:
        top = self._v[-1]["v"] if self._v else 0
        return [{"v": x["v"], "at": x["at"], "by": x["by"], "note": x["note"], "live": x["v"] == top} for x in reversed(self._v[-limit:])]

    async def save(self, data: dict, actor: str, note: str = "") -> int:
        v = (self._v[-1]["v"] if self._v else 0) + 1
        self._v.append({"v": v, "data": validate(data), "by": actor, "note": note[:200], "at": datetime.now(timezone.utc).isoformat()})
        self._flush()
        return v

    async def rollback(self, v: int, actor: str) -> int:
        old = next((x for x in self._v if x["v"] == v), None)
        if not old:
            raise NoSuchVersion(v)
        return await self.save(old["data"], actor, f"Restored version {v}")

    async def secrets(self) -> dict[str, str]:
        return {k: x["enc"] for k, x in self._sec.items()}

    async def secret_put(self, name: str, enc: str, actor: str) -> None:
        self._sec[name] = {"enc": enc, "by": actor, "at": datetime.now(timezone.utc).isoformat()}
        self._flush()

    async def secret_delete(self, name: str) -> None:
        self._sec.pop(name, None)
        self._flush()


class PgAppStore:
    def __init__(self, pool) -> None:
        self.pool = pool

    async def current(self) -> dict:
        async with self.pool.guard() as con:
            raw = await con.fetchval("SELECT data::text FROM app_settings_versions ORDER BY id DESC LIMIT 1")
        return _good(json.loads(raw) if raw else None)

    async def versions(self, limit: int = 20) -> list[dict]:
        async with self.pool.guard() as con:
            rows = await con.fetch("SELECT id, at, by, note FROM app_settings_versions ORDER BY id DESC LIMIT $1", limit)
        return [{"v": r["id"], "at": r["at"].isoformat(), "by": r["by"], "note": r["note"], "live": i == 0} for i, r in enumerate(rows)]

    async def save(self, data: dict, actor: str, note: str = "") -> int:
        async with self.pool.guard() as con:
            return await con.fetchval("INSERT INTO app_settings_versions (data, by, note) VALUES ($1::jsonb, $2, $3) RETURNING id", json.dumps(validate(data)), actor, note[:200])

    async def rollback(self, v: int, actor: str) -> int:
        async with self.pool.guard() as con:
            raw = await con.fetchval("SELECT data::text FROM app_settings_versions WHERE id = $1", v)
        if raw is None:
            raise NoSuchVersion(v)
        return await self.save(json.loads(raw), actor, f"Restored version {v}")

    async def secrets(self) -> dict[str, str]:
        async with self.pool.guard() as con:
            return {r["name"]: r["value_enc"] for r in await con.fetch("SELECT name, value_enc FROM app_secrets")}

    async def secret_put(self, name: str, enc: str, actor: str) -> None:
        async with self.pool.guard() as con:
            await con.execute("INSERT INTO app_secrets (name, value_enc, updated_by) VALUES ($1, $2, $3) ON CONFLICT (name) DO UPDATE SET value_enc = $2, updated_by = $3, updated_at = now()", name, enc, actor)

    async def secret_delete(self, name: str) -> None:
        async with self.pool.guard() as con:
            await con.execute("DELETE FROM app_secrets WHERE name = $1", name)


def build_app_store(pool=None, path: str | Path | None = ".local/appstore.json"):
    return PgAppStore(pool) if pool is not None else MemoryAppStore(path)
