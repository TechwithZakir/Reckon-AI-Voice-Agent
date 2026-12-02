import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from conftest import DSN, pg_schema

from agent import metrics
from agent.crm.base import CallRecord
from agent.retention import purge

ROOT = Path(__file__).resolve().parents[2]


def test_every_metric_the_alert_rules_use_exists():
    text = (ROOT / "ops" / "alerts.yml").read_text(encoding="utf-8")
    rules = yaml.safe_load(text)["groups"][0]["rules"]
    assert len(rules) >= 7 and all(r["expr"] and r["annotations"]["summary"] for r in rules)
    used = set(re.findall(r"\bvoice_[a-z0-9_]+", "\n".join(r["expr"] for r in rules)))
    known = set(metrics.REGISTRY._meta)
    assert used and used <= known, f"alert rules use unknown metrics: {used - known}"


def test_the_example_config_parses_with_every_new_block():
    cfg = yaml.safe_load((ROOT / "config" / "demo-co.yaml").read_text(encoding="utf-8"))
    assert cfg["auth"]["mode"] == "static" and cfg["auth"]["oidc"]["role_map"]["voice-admin"] == "admin"
    assert cfg["retention"]["transcripts_days"] == 365 and "transfer_to" in cfg["handoff"]


@pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN")
async def test_purge_deletes_old_transcripts_only_keeps_the_call_and_audits_it():
    from agent.crm.builtin_pg import PgAdapter
    async with pg_schema() as pool:
        a, now = PgAdapter(pool), datetime.now(timezone.utc)
        for cid, age in (("old", 400), ("recent", 10)):
            await a.log_call(CallRecord(cid, now - timedelta(days=age), 30, "+8801711000101", None, "bn", "resolved", summary="kept",
                                        transcript=[{"who": "caller", "text": "hello"}]))
        dry = await purge(pool, transcripts_days=365, dry_run=True)
        assert dry == {"transcripts_would_delete": 1, "dialer_calls_would_delete": 0, "older_than_days": 365}
        async with pool.guard() as con:
            assert await con.fetchval("SELECT count(*) FROM transcripts WHERE call_id IN ('old', 'recent')") == 2  # a dry run changes nothing
        assert (await purge(pool, transcripts_days=365))["transcripts_deleted"] == 1
        async with pool.guard() as con:
            assert [r["call_id"] for r in await con.fetch("SELECT call_id FROM transcripts WHERE call_id IN ('old', 'recent')")] == ["recent"]
            assert await con.fetchval("SELECT summary FROM calls WHERE call_id = 'old'") == "kept"
            row = await con.fetchrow("SELECT actor, detail FROM audit_log WHERE action = 'retention.purge'")
            assert row["actor"] == "retention" and '"deleted": 1' in str(row["detail"])


async def test_purge_refuses_a_period_that_looks_like_a_typo():
    with pytest.raises(ValueError):
        await purge(None, transcripts_days=1)
