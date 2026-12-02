"""Call statistics for the Dashboard and Analytics pages, computed from the call log. Nothing here is estimated: a figure with no calls behind it is None, not zero.

Day boundaries are in Dhaka time (the company's day), whatever the server's clock says.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Dhaka")
OUTCOMES = ("resolved", "handoff", "callback", "abandoned")


def _outcome(o: str) -> str:
    o = (o or "").strip().lower()
    return o if o in OUTCOMES else "other"


def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


def build_extras(rows: list[dict], unanswered: int = 0, pricing: dict | None = None, days: int = 7, now: datetime | None = None) -> dict:
    """Speech quality by language and the top failure reasons. rows: lang, p50, reviewed (bool), defects (list), crm_errors, speech_errors (counts).
    The speech error figure is the share of REVIEWED calls whose reviewer ticked "Speech recognition error": an honest proxy, not a word error rate."""
    by: dict[str, dict] = {}
    fails: Counter = Counter()
    for r in rows:
        q = by.setdefault(r.get("lang") or "bn", {"calls": 0, "reviewed": 0, "asr_errors": 0, "p50": []})
        q["calls"] += 1
        if r.get("p50"):
            q["p50"].append(float(r["p50"]))
        if r.get("reviewed"):
            q["reviewed"] += 1
            q["asr_errors"] += 1 if "Speech recognition error" in r.get("defects", []) else 0
            fails.update(r.get("defects", []))
        if r.get("crm_errors"):
            fails["The CRM did not answer"] += 1
        if r.get("speech_errors"):
            fails["A speech service failed during the call"] += 1
    if unanswered:
        fails["The knowledge base had no answer"] += unanswered
    total = sum(q["calls"] for q in by.values())
    cost, csat = _cost_and_csat(rows, pricing, days, now)
    quality = [{"lang": lang, "calls": q["calls"], "share": round(100 * q["calls"] / total, 1) if total else None, "reviewed": q["reviewed"],
                "asr_error_pct": round(100 * q["asr_errors"] / q["reviewed"], 1) if q["reviewed"] else None, "latency_p50_s": round(median(q["p50"]), 2) if q["p50"] else None}
               for lang, q in sorted(by.items(), key=lambda x: -x[1]["calls"])]
    return {"quality": quality, "failures": [{"reason": k, "count": v} for k, v in fails.most_common(6)], "cost": cost, "csat": csat}


def _cost_and_csat(rows: list[dict], pricing: dict | None, days: int, now: datetime | None) -> tuple[dict | None, dict]:
    from .cost import call_cost, has_prices
    scores = [r["csat"] for r in rows if r.get("csat")]
    csat = {"average": round(sum(scores) / len(scores), 2) if scores else None, "count": len(scores), "calls": len(rows)}
    if not has_prices(pricing):
        return None, csat
    now = (now or datetime.now(TZ)).astimezone(TZ)
    per_day: dict = {(now.date() - timedelta(days=days - 1 - i)): [0.0, 0] for i in range(days)}
    total, n = 0.0, 0
    for r in rows:
        c = call_cost(pricing, r.get("dur") or 0, r.get("usage"))
        if not c:
            continue
        total, n = total + c["total"], n + 1
        at = r.get("at")
        if at and at.astimezone(TZ).date() in per_day:
            d = per_day[at.astimezone(TZ).date()]
            d[0], d[1] = d[0] + c["total"], d[1] + 1
    return {"currency": pricing.get("currency", ""), "per_call": round(total / n, 2) if n else None, "total": round(total, 2), "calls": n,
            "per_day": [{"date": k.isoformat(), "per_call": round(v[0] / v[1], 2) if v[1] else None} for k, v in per_day.items()]}, csat


def build_analytics(rows: list[dict], days: int, now: datetime) -> dict:
    """rows: dicts with at (aware datetime), outcome, lang, intent, sent, dur, p50, reason. Only the last `days` Dhaka days (today included) are counted."""
    now = now.astimezone(TZ)
    today = now.date()
    first = today - timedelta(days=days - 1)
    per = {first + timedelta(days=i): Counter() for i in range(days)}
    intents, langs, reasons, hours = Counter(), Counter(), Counter(), [0] * 24
    durs, p50s, sents = [], [], []
    for r in rows:
        at = r["at"].astimezone(TZ)
        if at.date() not in per:
            continue
        o = _outcome(r["outcome"])
        per[at.date()]["calls"] += 1
        per[at.date()][o] += 1
        intents[r.get("intent") or "Other"] += 1
        langs[r.get("lang") or "bn"] += 1
        if o == "handoff" and r.get("reason"):
            reasons[r["reason"]] += 1
        if at.date() == today:
            hours[at.hour] += 1
        durs.append(r.get("dur") or 0)
        if r.get("p50"):
            p50s.append(float(r["p50"]))
        if r.get("sent") is not None:
            sents.append(float(r["sent"]))
    tot = Counter()
    for c in per.values():
        tot.update(c)
    n = tot["calls"]
    yday = per.get(today - timedelta(days=1), Counter())["calls"] if days > 1 else None
    return {
        "days": days,
        "per_day": [{"date": d.isoformat(), **{k: c[k] for k in ("calls", *OUTCOMES, "other")}} for d, c in per.items()],
        "totals": {"calls": n, **{k: tot[k] for k in (*OUTCOMES, "other")}, "containment": _pct(tot["resolved"], n), "handoff_rate": _pct(tot["handoff"], n),
                   "avg_duration_s": round(sum(durs) / n) if n else None, "latency_p50_s": round(median(p50s), 2) if p50s else None,
                   "avg_sentiment": round(sum(sents) / len(sents), 2) if sents else None, "negative_calls": sum(1 for s in sents if s <= -0.6)},
        "today": {k: per[today][k] for k in ("calls", *OUTCOMES, "other")},
        "yesterday_calls": yday,
        "today_by_hour": hours,
        "intents": dict(intents.most_common()), "languages": dict(langs.most_common()), "handoff_reasons": dict(reasons.most_common()),
    }
