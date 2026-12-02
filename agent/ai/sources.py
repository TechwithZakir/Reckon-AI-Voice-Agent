"""Read-only data the admin AI features may look at. Swap MemorySources for a Postgres-backed class in production.

Customers are read through the CrmAdapter in the API layer; CustRow here is what the AI is allowed to see (masked).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class CallRow:
    id: str
    customer: str
    lang: str
    intent: str
    outcome: str  # Resolved | Handoff | Callback | Abandoned
    dur: int
    sent: float
    p50: float | None
    summary: str = ""
    started_at: str = ""   # ISO time; empty when unknown
    caller: str = ""       # masked number, e.g. +88017••••101
    intent_confidence: float | None = None  # how sure the classifier was; None when it was not run or found nothing


@dataclass
class KbRow:
    id: str
    title: str
    status: str  # Published | In review | Draft | Expired
    valid_to: str = ""
    spoken_bn: str = ""
    spoken_en: str = ""
    body: str = ""
    lang: str = "bn + en"
    owner: str = ""


@dataclass
class CustRow:
    id: str
    name: str
    tier: str
    since: str
    cases: list[dict] = field(default_factory=list)
    appts: list[dict] = field(default_factory=list)
    call_ids: list[str] = field(default_factory=list)


@dataclass
class LiveRow:
    id: str
    name: str
    intent: str
    sent: float
    human: bool = False
    started_at: str = ""  # ISO time the call began
    turns: list = field(default_factory=list)  # the last turns: [{who, text, t}]
    room: str = ""  # LiveKit room; used by the server for call controls and never sent to the browser


class DataSources(Protocol):
    async def calls(self) -> list[CallRow]: ...
    async def kb(self) -> list[KbRow]: ...
    async def customers(self) -> list[CustRow]: ...
    async def live(self) -> list[LiveRow]: ...
    async def unanswered(self) -> list[str]: ...
    async def review_pending(self) -> int: ...
    async def call_detail(self, call_id: str) -> dict | None: ...  # {"transcript": [...], "tools": [...]} or None
    async def save_review(self, call_id: str, accuracy: int, tone: int, escalation: str, defects: list[str], reviewer: str, comment: str = "") -> None: ...
    async def get_review(self, call_id: str) -> dict | None: ...
    async def kb_save(self, article_id: str | None, fields: dict, actor: str) -> KbRow | None: ...  # None: id not found
    async def audit(self, actor: str, action: str, target: str, detail: dict) -> None: ...
    async def audit_list(self, limit: int = 100, action_prefix: str = "") -> list[dict]: ...
    async def analytics_extras(self, days: int, pricing: dict | None = None) -> dict: ...  # speech quality by language and the top failure reasons, from reviews and call stats
    async def recording_key(self, call_id: str) -> str | None: ...
    async def recording_add(self, call_id: str, key: str, egress_id: str) -> None: ...
    async def testset_list(self) -> list[dict]: ...
    async def testset_add(self, call_id: str, actor: str, note: str) -> bool: ...  # False: no such call
    async def testset_remove(self, call_id: str) -> None: ...
    async def analytics(self, days: int) -> dict: ...  # agent.ai.analytics.build_analytics over the call log
    async def ops_summary(self) -> dict: ...  # last 24 hours of the call log, plus the CRM retry queue, for /metrics


def mask_phone(p: str) -> str:
    """+8801711000101 -> +88017••••101 (keeps the operator prefix and last three digits)."""
    d = "".join(ch for ch in p if ch.isdigit() or ch == "+")
    return d if len(d) < 9 else d[:6] + "••••" + d[-3:]


class MemorySources:
    """In-process data. `seed=True` (the default, for tests and the screenshots in the docs) starts with sample rows; `seed=False` starts empty, which is what a real
    deployment without a database uses."""

    def __init__(self, seed: bool = True) -> None:
        self._seeded = seed
        self._calls = [
            CallRow("1042", "Rahim Uddin", "bn", "Order or case status", "Handoff", 94, 0.2, 0.97, "Asked for order status, then for a person."),
            CallRow("1041", "Nusrat Jahan", "en", "Book appointment", "Resolved", 121, 0.6, 0.91, "Booked a consultation for Sunday 10:00."),
            CallRow("1040", "Tasnim Akter", "bn", "Complaint", "Handoff", 203, -0.78, 1.12, "Late delivery complaint. Caller became upset; handoff came late."),
            CallRow("1038", "Unknown caller", "mix", "Product and policy", "Abandoned", 18, -0.1, None, "Hung up during the greeting."),
        ]
        self._kb = [
            KbRow("KB-01", "Opening hours and holidays", "Published"),
            KbRow("KB-02", "Return and refund policy", "Published", spoken_en="Items can be returned within seven days of delivery."),
            KbRow("KB-06", "Eid holiday schedule", "Expired", "2026-06-30"),
            KbRow("KB-07", "Warranty terms", "Draft", body="Six month limited warranty; see terms."),
        ]
        self._cust = [
            CustRow("C-1001", "Rahim Uddin", "Premium", "2023-04", [{"id": "CS-3341", "subject": "Delivery address change", "status": "Open"}], [], ["1042"]),
            CustRow("C-1002", "Nusrat Jahan", "Standard", "2024-01", [], [{"id": "AP-771", "when": "Sun 29 Nov, 10:00", "service": "Consultation"}], ["1041"]),
        ]
        self._live = [LiveRow("L5", "Tasnim Akter", "Complaint", -0.78), LiveRow("L2", "Farhan Ahmed", "Book appointment", 0.4)]
        self._reviews: dict[str, dict] = {}
        self._audit: list[tuple] = []
        self._unanswered = ["Do you deliver on Friday?"] * 9 + ["Can I change my delivery time slot?"] * 7 + ["Do you charge for rescheduling?"] * 4
        if not seed:
            self._calls, self._kb, self._cust, self._live, self._unanswered = [], [], [], [], []

    async def calls(self): return list(self._calls)
    async def kb(self): return list(self._kb)
    async def customers(self): return list(self._cust)
    async def live(self): return list(self._live)
    async def unanswered(self): return list(self._unanswered)
    async def review_pending(self): return (5 if self._seeded else len(self._calls)) - len(self._reviews)

    async def call_detail(self, call_id):
        return {"transcript": [], "tools": [], "latency": []} if any(c.id == call_id for c in self._calls) else None

    async def save_review(self, call_id, accuracy, tone, escalation, defects, reviewer, comment=""):
        self._reviews[call_id] = {"call_id": call_id, "accuracy": accuracy, "tone": tone, "escalation": escalation, "defects": list(defects), "comment": comment, "reviewer": reviewer}

    async def get_review(self, call_id): return self._reviews.get(call_id)

    async def kb_save(self, article_id, fields, actor):
        if article_id is None:
            article_id = "KB-%02d" % (1 + max(int(k.id[3:]) for k in self._kb))
            self._kb.append(KbRow(article_id, fields["title"], fields["status"]))
        k = next((x for x in self._kb if x.id == article_id), None)
        if k is None:
            return None
        for name, val in fields.items():
            setattr(k, name, val)
        return k

    async def audit(self, actor, action, target, detail):
        from datetime import datetime, timezone
        self._audit.append({"at": datetime.now(timezone.utc).isoformat(), "actor": actor, "action": action, "target": target, "detail": detail})

    async def audit_list(self, limit=100, action_prefix=""):
        return [a for a in reversed(self._audit) if a["action"].startswith(action_prefix)][:limit]

    async def recording_key(self, call_id):
        return getattr(self, "_rec", {}).get(call_id)

    async def recording_add(self, call_id, key, egress_id):
        if not hasattr(self, "_rec"):
            self._rec = {}
        self._rec[call_id] = key

    async def testset_list(self):
        return [{**v, "call_id": k, "customer": next((c.customer for c in self._calls if c.id == k), ""), "intent": next((c.intent for c in self._calls if c.id == k), ""),
                 "outcome": next((c.outcome for c in self._calls if c.id == k), "")} for k, v in getattr(self, "_testset", {}).items()]

    async def testset_add(self, call_id, actor, note):
        if not any(c.id == call_id for c in self._calls):
            return False
        if not hasattr(self, "_testset"):
            self._testset = {}
        from datetime import datetime, timezone
        self._testset[call_id] = {"added_by": actor, "note": note, "added_at": datetime.now(timezone.utc).isoformat()}
        return True

    async def testset_remove(self, call_id):
        getattr(self, "_testset", {}).pop(call_id, None)

    async def analytics_extras(self, days, pricing=None):
        from .analytics import build_extras
        return build_extras([{"lang": c.lang, "p50": c.p50, "reviewed": c.id in self._reviews, "defects": self._reviews.get(c.id, {}).get("defects", []), "crm_errors": 0, "speech_errors": 0} for c in self._calls],
                            len(self._unanswered), pricing, days)

    async def analytics(self, days):
        from datetime import datetime, timezone

        from .analytics import build_analytics
        now = datetime.now(timezone.utc)
        rows = []
        for c in self._calls:
            try:
                at = datetime.fromisoformat(c.started_at) if c.started_at else now
            except ValueError:
                at = now
            rows.append({"at": at if at.tzinfo else at.replace(tzinfo=timezone.utc), "outcome": c.outcome, "lang": c.lang, "intent": c.intent, "sent": c.sent, "dur": c.dur, "p50": c.p50, "reason": ""})
        return build_analytics(rows, days, now)

    async def ops_summary(self):
        by: dict[str, int] = {}
        for c in self._calls:
            by[c.outcome.lower()] = by.get(c.outcome.lower(), 0) + 1
        return {"calls_24h": by, "total_calls": len(self._calls), "tool_calls": 0, "crm_errors": 0, "first_audio_p95": None, "speech_errors": {}, "retry_queue": {}, "sync": {}, "otp": {"sends_1h": 0, "limited_1h": {}}}
