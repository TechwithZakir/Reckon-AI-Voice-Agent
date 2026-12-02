"""CRM adapter contract: models, errors and the eight-method interface the agent depends on.

The agent never imports a concrete CRM. Swap the adapter in config (CRM_ADAPTER=salesforce|reckon|memory).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any, Protocol


class CrmError(Exception):
    """Base error. Tools turn these into a spoken fallback (transfer or callback), never a crash."""


class CrmTimeout(CrmError):
    pass


class CrmAuthError(CrmError):
    pass


class CrmNotFound(CrmError):
    pass


class CrmAmbiguous(CrmError):
    """More than one record matched; the agent must not guess which customer it is."""


class CrmNotSupported(CrmError):
    pass


def normalize_phone(raw: str, default_cc: str = "880") -> str:
    """Return +<country><number>. Handles 01711000101, 1711000101, +8801711000101 and 008801711000101."""
    digits = re.sub(r"\D", "", raw or "")
    if not digits:
        return ""
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0"):
        digits = default_cc + digits[1:]
    elif len(digits) == 10:
        digits = default_cc + digits
    return "+" + digits


def last_digits(phone: str, n: int = 10) -> str:
    return re.sub(r"\D", "", phone)[-n:]


@dataclass
class Customer:
    id: str
    name: str
    phone: str
    email: str | None = None
    account_id: str | None = None
    tier: str | None = None


@dataclass
class CaseInfo:
    id: str
    number: str
    subject: str
    status: str


@dataclass
class AppointmentInfo:
    id: str
    start: datetime
    end: datetime | None
    service: str
    status: str = "booked"


@dataclass
class CustomerSummary:
    customer: Customer
    open_cases: list[CaseInfo] = field(default_factory=list)
    upcoming: list[AppointmentInfo] = field(default_factory=list)


@dataclass
class CaseOrOrder:
    kind: str  # "order" | "case"
    reference: str
    status: str
    last_update: str | None = None
    next_step: str | None = None
    spoken_summary: str = ""


@dataclass
class Slot:
    id: str
    start: datetime
    end: datetime
    service: str


@dataclass
class CallRecord:
    call_id: str
    started_at: datetime
    duration_s: int
    caller_phone: str
    customer_id: str | None
    language: str
    outcome: str  # resolved | handoff | callback | abandoned
    summary: str = ""
    intent: str | None = None
    transcript: list[dict[str, Any]] = field(default_factory=list)
    sentiment: float | None = None
    handoff_reason: str | None = None
    tools_used: list[str] = field(default_factory=list)
    prompt_version: str = "v1"
    direction: str = "inbound"  # inbound | outbound
    stats: dict[str, Any] = field(default_factory=dict)  # turn latencies and failure counts, see CallSession.stats

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["started_at"] = self.started_at.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CallRecord":
        d = dict(d)
        d["started_at"] = datetime.fromisoformat(d["started_at"])
        return cls(**d)


class CrmAdapter(Protocol):
    """Every write carries call_id as an idempotency key, so a retried tool call never duplicates data."""

    async def find_customer_by_phone(self, phone: str) -> Customer | None: ...

    async def get_customer_summary(self, customer_id: str) -> CustomerSummary: ...

    async def get_order_or_case(self, customer_id: str, ref: str | None) -> CaseOrOrder | None: ...

    async def create_case(self, customer_id: str, category: str, summary: str, call_id: str) -> CaseInfo: ...

    async def add_case_note(self, case_id: str, note: str, call_id: str, customer_id: str) -> None: ...

    async def list_slots(self, service: str, date_from: date, date_to: date) -> list[Slot]: ...

    async def book_appointment(
        self, customer_id: str, action: str, call_id: str, slot_id: str | None = None, appointment_id: str | None = None
    ) -> AppointmentInfo: ...

    async def log_call(self, record: CallRecord) -> None: ...

    async def aclose(self) -> None: ...
