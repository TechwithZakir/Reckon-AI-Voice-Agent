import uuid

import pytest
from conftest import DSN

from agent.dbinit import init, main

pytestmark = pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN")


async def with_schema(fn):
    import asyncpg
    name = "t_init_" + uuid.uuid4().hex[:8]
    admin = await asyncpg.connect(DSN)
    try:
        await admin.execute(f'CREATE SCHEMA "{name}"')
        return await fn(name, admin)
    finally:
        await admin.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')
        await admin.close()


async def test_setting_up_twice_changes_nothing_and_loads_no_demo_data_unless_asked():
    async def go(name, admin):
        a = await init(DSN, schema=name)
        b = await init(DSN, schema=name)  # again: safe
        n = await admin.fetchval(f'SELECT count(*) FROM "{name}".customers')
        return a, b, n
    a, b, customers = await with_schema(go)
    assert a["schema"] == "up to date" and a["tables"] >= 20 and a["tables"] == b["tables"] and customers == 0 and "demo data" not in a


async def test_demo_data_comes_with_searchable_knowledge_base_chunks_and_running_it_twice_does_not_duplicate():
    async def go(name, admin):
        await init(DSN, demo=True, schema=name)
        await init(DSN, demo=True, schema=name)
        q = lambda sql: admin.fetchval(sql.replace("FROM ", f'FROM "{name}".'))
        return await q("SELECT count(*) FROM customers"), await q("SELECT count(*) FROM kb_articles"), await q("SELECT count(*) FROM kb_chunks"), await q("SELECT count(*) FROM calls")
    customers, articles, chunks, calls = await with_schema(go)
    assert customers == 3 and articles == 4 and chunks >= 1 and calls == 4


async def test_pgvector_not_being_installed_is_reported_not_fatal():
    async def go(name, admin):
        return await init(DSN, vector=True, schema=name)
    out = await with_schema(go)
    assert out["schema"] == "up to date" and ("vector" in out)  # enabled where the extension exists, a plain note where it does not


def test_the_command_says_what_is_missing_instead_of_a_traceback(monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr("sys.argv", ["dbinit"])
    assert main() == 2 and "DATABASE_URL is not set" in capsys.readouterr().out
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody:wrong@127.0.0.1:1/none")
    assert main() == 1 and "could not set up the database" in capsys.readouterr().out
