"""Shared Postgres test setup. Set TEST_PG_DSN to run the Postgres variants; each run uses a throwaway schema it drops afterwards."""
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

DSN = os.environ.get("TEST_PG_DSN")
DB = Path(__file__).resolve().parents[2] / "db"


@asynccontextmanager
async def pg_schema():
    import asyncpg
    from agent.db import PgPool
    schema = "t_" + uuid.uuid4().hex[:10]
    admin = await asyncpg.connect(DSN)
    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        await admin.execute(f'SET search_path TO "{schema}"')
        await admin.execute((DB / "schema.sql").read_text(encoding="utf-8"))
        await admin.execute((DB / "seed_demo.sql").read_text(encoding="utf-8"))
        pool = PgPool(DSN, schema=schema, timeout_s=5)
        try:
            yield pool
        finally:
            await pool.close()
    finally:
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()
