"""One lazily created asyncpg pool shared by the built-in CRM adapter, the admin data sources and the retry queue.

Lazy so that build_adapter() can stay synchronous and importing this module never opens a connection.
"""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from .crm.base import CrmError, CrmTimeout


class PgPool:
    def __init__(self, dsn: str | None = None, *, schema: str | None = None, timeout_s: float = 2.0, max_size: int = 5) -> None:
        self.dsn = dsn or os.environ.get("DATABASE_URL", "")
        self.schema, self.timeout_s, self.max_size = schema, timeout_s, max_size
        self._pool: Any = None
        self._lock = asyncio.Lock()

    async def get(self):
        if self._pool is None:
            async with self._lock:
                if self._pool is None:
                    if not self.dsn:
                        raise CrmError("DATABASE_URL is not set")
                    import asyncpg  # imported here so the memory adapter works without it
                    settings = {"search_path": self.schema} if self.schema else None
                    self._pool = await asyncpg.create_pool(
                        self.dsn, min_size=1, max_size=self.max_size, command_timeout=self.timeout_s,
                        timeout=self.timeout_s, server_settings=settings)
        return self._pool

    @asynccontextmanager
    async def guard(self) -> AsyncIterator[Any]:
        """Yield a connection; database failures become CrmError so callers treat them like any CRM outage."""
        import asyncpg
        try:
            pool = await self.get()
            async with pool.acquire() as con:
                yield con
        except asyncio.TimeoutError as e:
            raise CrmTimeout("database timeout") from e
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as e:
            if isinstance(e, (asyncpg.UniqueViolationError,)):
                raise
            raise CrmError(f"database error: {type(e).__name__}") from e

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
