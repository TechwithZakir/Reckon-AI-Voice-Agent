"""Reckon CRM adapter.

ASSUMED CONTRACT: Reckon CRM's public REST API is not documented here. This adapter targets a plain JSON REST
contract with bearer auth, and every path is configurable in ReckonConfig.paths. Once the real API is known, edit
`paths` and the small `_to_*` mappers; nothing else in the agent changes.

Assumed endpoints (relative to base_url):
  GET   /customers?phone=<e164>              -> {"items":[{id,name,phone,email,tier}]}
  GET   /customers/{id}/summary              -> {customer:{...}, open_cases:[...], upcoming:[...]}
  GET   /customers/{id}/lookup?ref=<ref>     -> {kind,reference,status,last_update,next_step,summary} | 404
  POST  /cases                               -> {id,number,subject,status}   (Idempotency-Key header = call id)
  POST  /cases/{id}/notes                    -> 201                          (Idempotency-Key header = call id)
  GET   /slots?service=&from=&to=            -> {"items":[{id,start,end,service}]}
  POST  /appointments                        -> {id,start,end,service,status} (Idempotency-Key header = call id)
  POST  /call-logs                           -> 201                          (Idempotency-Key header = call id)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import httpx

from .base import (
    AppointmentInfo, CallRecord, CaseInfo, CaseOrOrder, CrmAmbiguous, CrmNotFound, Customer, CustomerSummary,
    Slot, normalize_phone,
)
from .http import send

DEFAULT_PATHS = {
    "customers": "/customers",
    "summary": "/customers/{id}/summary",
    "lookup": "/customers/{id}/lookup",
    "cases": "/cases",
    "notes": "/cases/{id}/notes",
    "slots": "/slots",
    "appointments": "/appointments",
    "call_logs": "/call-logs",
}


@dataclass
class ReckonConfig:
    base_url: str
    api_token: str
    timeout_s: float = 2.0
    default_cc: str = "880"
    paths: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PATHS))


def _dt(s: str | None) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else datetime.now().astimezone()


def _to_customer(d: dict[str, Any]) -> Customer:
    return Customer(str(d["id"]), d.get("name", ""), d.get("phone", ""), d.get("email"), d.get("account_id"), d.get("tier"))


def _to_case(d: dict[str, Any]) -> CaseInfo:
    return CaseInfo(str(d["id"]), str(d.get("number", d["id"])), d.get("subject", ""), d.get("status", ""))


def _to_appt(d: dict[str, Any]) -> AppointmentInfo:
    return AppointmentInfo(str(d["id"]), _dt(d.get("start")), _dt(d["end"]) if d.get("end") else None,
                           d.get("service", ""), d.get("status", "booked"))


class ReckonAdapter:
    def __init__(self, cfg: ReckonConfig, client: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self.paths = {**DEFAULT_PATHS, **cfg.paths}
        self._client = client or httpx.AsyncClient(
            base_url=cfg.base_url.rstrip("/"), timeout=cfg.timeout_s,
            headers={"Authorization": f"Bearer {cfg.api_token}", "Accept": "application/json"},
        )

    def _p(self, key: str, **kw: str) -> str:
        return self.paths[key].format(**kw)

    async def find_customer_by_phone(self, phone: str) -> Customer | None:
        r = await send(self._client, "GET", self._p("customers"), params={"phone": normalize_phone(phone, self.cfg.default_cc)})
        items = r.json().get("items", [])
        if len(items) > 1:
            raise CrmAmbiguous(f"{len(items)} customers share this number")
        return _to_customer(items[0]) if items else None

    async def get_customer_summary(self, customer_id: str) -> CustomerSummary:
        d = (await send(self._client, "GET", self._p("summary", id=customer_id))).json()
        return CustomerSummary(_to_customer(d["customer"]), [_to_case(k) for k in d.get("open_cases", [])],
                               [_to_appt(a) for a in d.get("upcoming", [])])

    async def get_order_or_case(self, customer_id: str, ref: str | None) -> CaseOrOrder | None:
        try:
            r = await send(self._client, "GET", self._p("lookup", id=customer_id), params={"ref": ref} if ref else None)
        except CrmNotFound:
            return None
        d = r.json()
        return CaseOrOrder(d.get("kind", "case"), str(d["reference"]), d.get("status", ""), d.get("last_update"),
                           d.get("next_step"), d.get("summary", ""))

    async def create_case(self, customer_id: str, category: str, summary: str, call_id: str) -> CaseInfo:
        r = await send(self._client, "POST", self._p("cases"), headers={"Idempotency-Key": call_id},
                       json={"customer_id": customer_id, "category": category, "summary": summary, "source": "voice_agent", "call_id": call_id})
        return _to_case(r.json())

    async def add_case_note(self, case_id: str, note: str, call_id: str, customer_id: str) -> None:
        # customer_id lets Reckon enforce ownership server-side; we also send it so a mismatch returns 404.
        await send(self._client, "POST", self._p("notes", id=case_id), headers={"Idempotency-Key": call_id},
                   json={"note": note, "customer_id": customer_id, "call_id": call_id})

    async def list_slots(self, service: str, date_from: date, date_to: date) -> list[Slot]:
        r = await send(self._client, "GET", self._p("slots"),
                       params={"service": service, "from": date_from.isoformat(), "to": date_to.isoformat()})
        return [Slot(str(s["id"]), _dt(s["start"]), _dt(s["end"]), s.get("service", service)) for s in r.json().get("items", [])]

    async def book_appointment(self, customer_id, action, call_id, slot_id=None, appointment_id=None) -> AppointmentInfo:
        r = await send(self._client, "POST", self._p("appointments"), headers={"Idempotency-Key": f"{call_id}:{action}"},
                       json={"customer_id": customer_id, "action": action, "slot_id": slot_id, "appointment_id": appointment_id, "call_id": call_id})
        return _to_appt(r.json())

    async def log_call(self, record: CallRecord) -> None:
        await send(self._client, "POST", self._p("call_logs"), headers={"Idempotency-Key": record.call_id}, json=record.to_dict())

    async def aclose(self) -> None:
        await self._client.aclose()
