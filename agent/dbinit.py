"""Create or update the database tables: `python -m agent.dbinit` (reads DATABASE_URL).

It is safe to run again at any time: every statement in db/schema.sql is "create if missing". It does not create the database itself (run `createdb voice_agent`,
or create it in pgAdmin, first) and it never drops anything.
    --demo    also load the demo customers, orders, cases, slots, calls and knowledge-base articles (never for a real deployment)
    --vector  also try to enable pgvector (needs the extension installed on the server; the agent works without it)
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from typing import Any

DB = Path(__file__).resolve().parents[1] / "db"
MIN_MAJOR = 14


async def init(dsn: str, *, demo: bool = False, vector: bool = False, schema: str | None = None) -> dict[str, Any]:
    import asyncpg

    from .ai.sources import KbRow
    from .rag.ingest import ingest_article
    con = await asyncpg.connect(dsn, server_settings={"search_path": schema} if schema else None, timeout=10)
    out: dict[str, Any] = {}
    try:
        major = con.get_server_version().major
        out["postgres"] = f"{major}"
        if major < MIN_MAJOR:
            raise RuntimeError(f"PostgreSQL {major} is too old: this project needs {MIN_MAJOR} or newer")
        await con.execute((DB / "schema.sql").read_text(encoding="utf-8"))
        out["schema"] = "up to date"
        if vector:
            try:
                await con.execute((DB / "schema_vector.sql").read_text(encoding="utf-8"))
                out["vector"] = "enabled"
            except asyncpg.PostgresError as e:
                out["vector"] = f"not available on this server ({type(e).__name__}); semantic search stays off"
        if demo:
            await con.execute((DB / "seed_demo.sql").read_text(encoding="utf-8"))
            for r in await con.fetch("SELECT * FROM kb_articles"):
                await ingest_article(con, KbRow(r["id"], r["title"], r["status"], r["valid_to"].isoformat() if r["valid_to"] else "", r["spoken_bn"], r["spoken_en"], r["body"], r["lang"], r["owner"]))
            out["demo data"] = "loaded"
        out["tables"] = await con.fetchval("SELECT count(*) FROM information_schema.tables WHERE table_schema = coalesce($1, current_schema())", schema)
    finally:
        await con.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--vector", action="store_true")
    a = ap.parse_args()
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL is not set. Example: postgresql://user:password@localhost:5432/voice_agent")
        return 2
    try:
        result = asyncio.run(init(dsn, demo=a.demo, vector=a.vector))
    except Exception as e:  # noqa: BLE001 - one readable line instead of a traceback
        print(f"could not set up the database: {type(e).__name__}: {str(e)[:200]}")
        return 1
    for k, v in result.items():
        print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
