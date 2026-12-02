"""PostgreSQL-backed DataSources for the admin API and Ask AI. Customers come back masked (no phone or email). Writes are limited to reviews, KB articles and the audit log."""
from __future__ import annotations

import json

from ..db import PgPool
from .sources import CallRow, CustRow, KbRow, LiveRow, mask_phone

LIVE_FRESH_SECONDS = 300  # a live row not refreshed for five minutes is treated as ended


class PgSources:
    def __init__(self, pool: PgPool) -> None:
        self.pool = pool

    async def calls(self) -> list[CallRow]:
        async with self.pool.guard() as con:
            rows = await con.fetch(
                """SELECT c.call_id, c.language, c.intent, c.outcome, c.duration_s, c.sentiment, c.p50_s, c.summary, c.started_at, c.caller_phone, (c.stats->>'intent_confidence')::float AS ic, cu.name
                   FROM calls c LEFT JOIN customers cu ON cu.id = c.customer_id ORDER BY c.started_at DESC LIMIT 500""")
        return [CallRow(r["call_id"], r["name"] or "Unknown caller", r["language"], r["intent"] or "", r["outcome"], r["duration_s"],
                        float(r["sentiment"] or 0), r["p50_s"], r["summary"],
                        r["started_at"].isoformat(), mask_phone(r["caller_phone"]), r["ic"]) for r in rows]

    async def kb(self) -> list[KbRow]:
        async with self.pool.guard() as con:
            rows = await con.fetch("SELECT * FROM kb_articles ORDER BY id")
        return [KbRow(r["id"], r["title"], r["status"], r["valid_to"].isoformat() if r["valid_to"] else "", r["spoken_bn"], r["spoken_en"], r["body"], r["lang"], r["owner"]) for r in rows]

    async def customers(self) -> list[CustRow]:
        async with self.pool.guard() as con:
            cust = await con.fetch("SELECT id, name, tier, since FROM customers ORDER BY id")
            cases = await con.fetch("SELECT id, customer_id, subject, status FROM cases WHERE status <> 'Closed' ORDER BY created_at, id")
            appts = await con.fetch("SELECT id, customer_id, service, start_at FROM appointments WHERE status = 'booked' ORDER BY start_at")
            calls = await con.fetch("SELECT call_id, customer_id FROM calls WHERE customer_id IS NOT NULL ORDER BY started_at DESC")
        out = []
        for c in cust:
            out.append(CustRow(
                c["id"], c["name"], c["tier"] or "Standard", c["since"].strftime("%Y-%m"),
                [{"id": k["id"], "subject": k["subject"], "status": k["status"]} for k in cases if k["customer_id"] == c["id"]],
                [{"id": a["id"], "when": f"{a['start_at']:%a} {a['start_at'].day} {a['start_at']:%b}, {a['start_at']:%H:%M}", "service": a["service"]}
                 for a in appts if a["customer_id"] == c["id"]],
                [k["call_id"] for k in calls if k["customer_id"] == c["id"]]))
        return out

    async def live(self) -> list[LiveRow]:
        async with self.pool.guard() as con:
            rows = await con.fetch(
                "SELECT * FROM live_calls WHERE updated_at > now() - make_interval(secs => $1) ORDER BY id", float(LIVE_FRESH_SECONDS))
        return [LiveRow(r["id"], r["name"], r["intent"], float(r["sentiment"]), r["human"], r["started_at"].isoformat(), json.loads(r["turns"]) if isinstance(r["turns"], str) else list(r["turns"] or []), r["room"]) for r in rows]

    async def unanswered(self) -> list[str]:
        async with self.pool.guard() as con:
            rows = await con.fetch("SELECT question FROM unanswered_questions WHERE at > now() - interval '7 days' ORDER BY at DESC")
        return [r["question"] for r in rows]

    async def review_pending(self) -> int:
        async with self.pool.guard() as con:
            return await con.fetchval(
                "SELECT count(*) FROM calls c WHERE c.started_at > now() - interval '7 days' AND NOT EXISTS (SELECT 1 FROM reviews r WHERE r.call_id = c.call_id)")

    async def call_detail(self, call_id: str) -> dict | None:
        async with self.pool.guard() as con:
            c = await con.fetchrow("SELECT tools_used, stats FROM calls WHERE call_id = $1", call_id)
            if c is None:
                return None
            t = await con.fetchval("SELECT turns FROM transcripts WHERE call_id = $1", call_id)
        turns = json.loads(t) if isinstance(t, str) else (t or [])
        st = json.loads(c["stats"]) if isinstance(c["stats"], str) else (c["stats"] or {})
        return {"transcript": turns, "tools": list(c["tools_used"]), "latency": list(st.get("turn_latency_s", [])), "usage": st.get("usage") or {}, "csat": st.get("csat")}

    async def save_review(self, call_id, accuracy, tone, escalation, defects, reviewer, comment="") -> None:
        async with self.pool.guard() as con:
            await con.execute(
                """INSERT INTO reviews (call_id, accuracy, tone, escalation, defects, comment, reviewer) VALUES ($1,$2,$3,$4,$5,$6,$7)
                   ON CONFLICT (call_id) DO UPDATE SET accuracy = EXCLUDED.accuracy, tone = EXCLUDED.tone, escalation = EXCLUDED.escalation,
                   defects = EXCLUDED.defects, comment = EXCLUDED.comment, reviewer = EXCLUDED.reviewer, created_at = now()""",
                call_id, accuracy, tone, escalation, list(defects), comment, reviewer)

    async def get_review(self, call_id: str) -> dict | None:
        async with self.pool.guard() as con:
            r = await con.fetchrow("SELECT * FROM reviews WHERE call_id = $1", call_id)
        return None if r is None else {"call_id": r["call_id"], "accuracy": r["accuracy"], "tone": r["tone"], "escalation": r["escalation"],
                                       "defects": list(r["defects"]), "comment": r["comment"], "reviewer": r["reviewer"]}

    async def kb_save(self, article_id, fields: dict, actor: str) -> KbRow | None:
        from datetime import date
        vt = date.fromisoformat(fields["valid_to"]) if fields.get("valid_to") else None
        async with self.pool.guard() as con:
            async with con.transaction():
                if article_id is None:
                    await con.execute("SELECT pg_advisory_xact_lock(7001)")  # one creator at a time, so ids do not collide
                    n = await con.fetchval("SELECT coalesce(max(substr(id, 4)::int), 0) + 1 FROM kb_articles WHERE id ~ '^KB-[0-9]+$'")
                    article_id = "KB-%02d" % n
                    await con.execute("INSERT INTO kb_articles (id, title, status) VALUES ($1, $2, $3)", article_id, fields["title"], fields["status"])
                elif not await con.fetchval("SELECT 1 FROM kb_articles WHERE id = $1", article_id):
                    return None
                await con.execute(
                    """UPDATE kb_articles SET title=$2, lang=$3, status=$4, owner=$5, valid_to=$6, spoken_bn=$7, spoken_en=$8, body=$9, updated_at=now()
                       WHERE id=$1""", article_id, fields["title"], fields["lang"], fields["status"], fields["owner"], vt,
                    fields["spoken_bn"], fields["spoken_en"], fields["body"])
                r = await con.fetchrow("SELECT * FROM kb_articles WHERE id = $1", article_id)
                row = KbRow(r["id"], r["title"], r["status"], r["valid_to"].isoformat() if r["valid_to"] else "", r["spoken_bn"], r["spoken_en"], r["body"], r["lang"], r["owner"])
                from ..rag.ingest import ingest_article  # keep the retrieval chunks in step with the article
                await ingest_article(con, row)
        return row

    async def audit(self, actor: str, action: str, target: str, detail: dict) -> None:
        async with self.pool.guard() as con:
            await con.execute("INSERT INTO audit_log (actor, action, target, detail) VALUES ($1,$2,$3,$4::jsonb)", actor, action, target, json.dumps(detail, ensure_ascii=False))

    async def audit_list(self, limit: int = 100, action_prefix: str = "") -> list[dict]:
        async with self.pool.guard() as con:
            rows = await con.fetch("SELECT at, actor, action, target, detail FROM audit_log WHERE action LIKE $2 || '%' ORDER BY at DESC, id DESC LIMIT $1",
                                   limit, action_prefix)
        return [{"at": r["at"].isoformat(), "actor": r["actor"], "action": r["action"], "target": r["target"],
                 "detail": json.loads(r["detail"]) if isinstance(r["detail"], str) else r["detail"]} for r in rows]

    async def recording_key(self, call_id: str) -> str | None:
        async with self.pool.guard() as con:
            return await con.fetchval("SELECT object_key FROM call_recordings WHERE call_id = $1", call_id)

    async def recording_add(self, call_id: str, key: str, egress_id: str) -> None:
        async with self.pool.guard() as con:
            await con.execute("INSERT INTO call_recordings (call_id, object_key, egress_id) VALUES ($1, $2, $3) ON CONFLICT (call_id) DO UPDATE SET object_key = $2, egress_id = $3", call_id, key, egress_id)

    async def testset_list(self) -> list[dict]:
        async with self.pool.guard() as con:
            rows = await con.fetch(
                """SELECT t.call_id, t.added_by, t.note, t.added_at, c.intent, c.outcome, coalesce(cu.name, 'Unknown caller') AS customer
                   FROM test_set t LEFT JOIN calls c ON c.call_id = t.call_id LEFT JOIN customers cu ON cu.id = c.customer_id ORDER BY t.added_at DESC""")
        return [{"call_id": r["call_id"], "added_by": r["added_by"], "note": r["note"], "added_at": r["added_at"].isoformat(), "intent": r["intent"] or "", "outcome": r["outcome"] or "", "customer": r["customer"]} for r in rows]

    async def testset_add(self, call_id: str, actor: str, note: str) -> bool:
        async with self.pool.guard() as con:
            if not await con.fetchval("SELECT 1 FROM calls WHERE call_id = $1", call_id):
                return False
            await con.execute("INSERT INTO test_set (call_id, added_by, note) VALUES ($1, $2, $3) ON CONFLICT (call_id) DO UPDATE SET note = $3, added_by = $2", call_id, actor, note)
        return True

    async def testset_remove(self, call_id: str) -> None:
        async with self.pool.guard() as con:
            await con.execute("DELETE FROM test_set WHERE call_id = $1", call_id)

    async def analytics_extras(self, days: int, pricing: dict | None = None) -> dict:
        from .analytics import build_extras
        async with self.pool.guard() as con:
            rows = await con.fetch(
                """SELECT c.language, c.p50_s, c.started_at, c.duration_s, c.stats->'usage' AS usage, (c.stats->>'csat')::int AS csat, (r.call_id IS NOT NULL) AS reviewed, coalesce(r.defects, '{}') AS defects,
                          coalesce((c.stats->>'crm_errors')::int, 0) AS crm_errors,
                          (SELECT coalesce(sum(e.value::int), 0) FROM jsonb_each_text(coalesce(c.stats->'speech_errors', '{}'::jsonb)) e) AS speech_errors
                   FROM calls c LEFT JOIN reviews r ON r.call_id = c.call_id WHERE c.started_at > now() - make_interval(days => $1)""", days)
            un = await con.fetchval("SELECT count(*) FROM unanswered_questions WHERE at > now() - make_interval(days => $1)", days)
        return build_extras([{"lang": r["language"], "p50": r["p50_s"], "reviewed": r["reviewed"], "defects": list(r["defects"]), "crm_errors": r["crm_errors"], "speech_errors": int(r["speech_errors"]),
                              "at": r["started_at"], "dur": r["duration_s"], "usage": json.loads(r["usage"]) if isinstance(r["usage"], str) else (r["usage"] or {}), "csat": r["csat"]} for r in rows], int(un), pricing, days)

    async def analytics(self, days: int) -> dict:
        from datetime import datetime, timezone

        from .analytics import build_analytics
        async with self.pool.guard() as con:
            rows = await con.fetch(
                "SELECT started_at, outcome, language, intent, sentiment, duration_s, p50_s, handoff_reason FROM calls WHERE started_at > now() - make_interval(days => $1) ORDER BY started_at DESC LIMIT 50000",
                days + 1)
        return build_analytics([{"at": r["started_at"], "outcome": r["outcome"], "lang": r["language"], "intent": r["intent"], "sent": r["sentiment"], "dur": r["duration_s"],
                                 "p50": r["p50_s"], "reason": r["handoff_reason"]} for r in rows], days, datetime.now(timezone.utc))

    async def ops_summary(self) -> dict:
        win = "started_at > now() - interval '24 hours'"
        async with self.pool.guard() as con:
            by = {r["o"]: r["n"] for r in await con.fetch(f"SELECT lower(outcome) o, count(*) n FROM calls WHERE {win} GROUP BY 1")}
            t = await con.fetchrow(f"SELECT coalesce(sum((stats->>'tool_calls')::int), 0) tc, coalesce(sum((stats->>'crm_errors')::int), 0) ce, count(*) n FROM calls WHERE {win}")
            sp = {r["k"]: int(r["n"]) for r in await con.fetch(
                f"SELECT e.key k, sum(e.value::int) n FROM calls, jsonb_each_text(coalesce(stats->'speech_errors', '{{}}'::jsonb)) e WHERE {win} GROUP BY 1")}
            p95 = await con.fetchval(
                f"SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY x::float) FROM calls, jsonb_array_elements_text(coalesce(stats->'turn_latency_s', '[]'::jsonb)) x WHERE {win}")
            rq = {r["status"]: r["n"] for r in await con.fetch("SELECT status, count(*) n FROM retry_queue GROUP BY 1")}
            otp_n = await con.fetchval("SELECT count(*) FROM otp_sends WHERE sent_at > now() - interval '1 hour'")
            otp_lim = {r["target"]: r["n"] for r in await con.fetch("SELECT target, count(*) n FROM audit_log WHERE action = 'otp.limited' AND at > now() - interval '1 hour' GROUP BY 1")}
            sy = {(r["sink"], r["status"]): r["n"] for r in await con.fetch("SELECT sink, status, count(*) n FROM sync_deliveries WHERE status <> 'done' GROUP BY 1, 2")}
        return {"otp": {"sends_1h": int(otp_n), "limited_1h": otp_lim}, "sync": sy, "calls_24h": by, "total_calls": t["n"], "tool_calls": int(t["tc"]), "crm_errors": int(t["ce"]),
                "first_audio_p95": float(p95) if p95 is not None else None, "speech_errors": sp, "retry_queue": rq}
