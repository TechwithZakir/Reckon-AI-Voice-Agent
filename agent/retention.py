"""Delete data that has outlived its retention period. Run daily: `python -m agent.retention` (add --dry-run to only count).

Today this removes call transcripts and finished console-placed call records (which hold full phone numbers) older than `retention.transcripts_days` (default 365). The call row itself (time, outcome,
summary, sentiment) stays, as does the audit log. Call recordings older than `retention.audio_days` (default 90) are deleted from your storage bucket and from `call_recordings` when the storage settings are present. The periods are placeholders until the owner and counsel confirm them.
"""
from __future__ import annotations

import argparse
import asyncio
import json

DEFAULT_TRANSCRIPT_DAYS = 365


async def purge(pool, *, transcripts_days: int = DEFAULT_TRANSCRIPT_DAYS, dry_run: bool = False) -> dict:
    if transcripts_days < 30:
        raise ValueError("refusing to purge transcripts younger than 30 days: check the configured retention period")
    async with pool.guard() as con:
        async with con.transaction():
            where = "call_id IN (SELECT call_id FROM calls WHERE started_at < now() - make_interval(days => $1))"
            n = await con.fetchval(f"SELECT count(*) FROM transcripts WHERE {where}", transcripts_days)
            if not dry_run and n:
                await con.execute(f"DELETE FROM transcripts WHERE {where}", transcripts_days)
            calls_n = await con.fetchval("SELECT count(*) FROM dialer_calls WHERE state = 'ended' AND started_at < now() - make_interval(days => $1)", transcripts_days)
            if not dry_run and calls_n:
                await con.execute("DELETE FROM dialer_calls WHERE state = 'ended' AND started_at < now() - make_interval(days => $1)", transcripts_days)
            if not dry_run:
                await con.execute("INSERT INTO audit_log (actor, action, target, detail) VALUES ('retention', 'retention.purge', 'transcripts', $1::jsonb)",
                                  json.dumps({"older_than_days": transcripts_days, "deleted": n, "dialer_calls_deleted": calls_n}))
    return {"transcripts_deleted" if not dry_run else "transcripts_would_delete": n, "dialer_calls_deleted" if not dry_run else "dialer_calls_would_delete": calls_n, "older_than_days": transcripts_days}


def main() -> None:

    from .db import PgPool
    from .config import load_config

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    cfg = load_config()
    days = cfg.get("retention", {}).get("transcripts_days", DEFAULT_TRANSCRIPT_DAYS)
    pool = PgPool(timeout_s=30)
    print(asyncio.run(purge(pool, transcripts_days=days, dry_run=args.dry_run)))
    from .recording import build_store, purge_recordings
    bucket = build_store()
    if bucket is not None:
        print(asyncio.run(purge_recordings(pool, bucket, cfg.get("retention", {}).get("audio_days", 90), dry_run=args.dry_run)))


if __name__ == "__main__":
    main()
