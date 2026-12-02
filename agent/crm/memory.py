"""In-memory CRM for local development and tests. Same contract as the real adapters, including idempotency."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from .base import (
    AppointmentInfo, CallRecord, CaseInfo, CaseOrOrder, Customer, CustomerSummary, CrmNotFound, Slot,
    last_digits,
)


class MemoryAdapter:
    def __init__(self) -> None:
        self.customers = {
            "C-1001": Customer("C-1001", "Rahim Uddin", "+8801711000101", "rahim@example.com", tier="Premium"),
            "C-1002": Customer("C-1002", "Nusrat Jahan", "+8801811000214", "nusrat@example.com"),
        }
        self.cases: dict[str, CaseInfo] = {"K-1": CaseInfo("K-1", "00003341", "Delivery address change", "Open")}
        self.case_owner = {"K-1": "C-1001"}
        self.orders = {"50218": ("C-1001", "Shipped", "Arrives tomorrow by 13:00")}
        start = datetime(2026, 11, 29, 10, 0)
        self.slots = {
            "S-1": Slot("S-1", start, start + timedelta(minutes=30), "consultation"),
            "S-2": Slot("S-2", start + timedelta(minutes=90), start + timedelta(minutes=120), "consultation"),
        }
        self.booked: set[str] = set()
        self.appointments: dict[str, tuple[str, AppointmentInfo, str | None]] = {}
        self.notes: list[tuple[str, str, str]] = []
        self.call_logs: dict[str, CallRecord] = {}
        self._case_by_call: dict[str, CaseInfo] = {}
        self._appt_by_call: dict[str, AppointmentInfo] = {}
        self.calls: list[str] = []  # method names, for assertions

    async def find_customer_by_phone(self, phone: str) -> Customer | None:
        self.calls.append("find_customer_by_phone")
        hits = [c for c in self.customers.values() if last_digits(c.phone) == last_digits(phone)]
        return hits[0] if len(hits) == 1 else None

    async def get_customer_summary(self, customer_id: str) -> CustomerSummary:
        self.calls.append("get_customer_summary")
        c = self.customers.get(customer_id)
        if not c:
            raise CrmNotFound(customer_id)
        cases = [k for k in self.cases.values() if self.case_owner.get(k.id) == customer_id and k.status != "Closed"]
        appts = [a for cid, a, _ in self.appointments.values() if cid == customer_id and a.status == "booked"]
        return CustomerSummary(c, cases, appts)

    async def get_order_or_case(self, customer_id: str, ref: str | None) -> CaseOrOrder | None:
        self.calls.append("get_order_or_case")
        if ref and ref in self.orders and self.orders[ref][0] == customer_id:
            _, status, eta = self.orders[ref]
            return CaseOrOrder("order", ref, status, None, eta, f"Order {ref} is {status}. {eta}.")
        for k in self.cases.values():
            if self.case_owner.get(k.id) == customer_id and (ref in (None, k.number, k.number.lstrip("0"))):
                return CaseOrOrder("case", k.number, k.status, None, None, f"Case {k.number} ({k.subject}) is {k.status}.")
        if ref is None:
            for oref, (cid, status, eta) in self.orders.items():
                if cid == customer_id:
                    return CaseOrOrder("order", oref, status, None, eta, f"Order {oref} is {status}. {eta}.")
        return None

    async def create_case(self, customer_id: str, category: str, summary: str, call_id: str) -> CaseInfo:
        self.calls.append("create_case")
        if call_id in self._case_by_call:
            return self._case_by_call[call_id]
        n = len(self.cases) + 1
        case = CaseInfo(f"K-{n}", f"{3340 + n:08d}", category, "New")
        self.cases[case.id] = case
        self.case_owner[case.id] = customer_id
        self._case_by_call[call_id] = case
        return case

    async def add_case_note(self, case_id: str, note: str, call_id: str, customer_id: str) -> None:
        self.calls.append("add_case_note")
        if self.case_owner.get(case_id) != customer_id:
            raise CrmNotFound(case_id)
        if (case_id, call_id, note) not in self.notes:
            self.notes.append((case_id, call_id, note))

    async def list_slots(self, service: str, date_from: date, date_to: date) -> list[Slot]:
        self.calls.append("list_slots")
        return [s for s in self.slots.values() if s.service == service and s.id not in self.booked
                and date_from <= s.start.date() <= date_to]

    async def book_appointment(self, customer_id, action, call_id, slot_id=None, appointment_id=None) -> AppointmentInfo:
        self.calls.append("book_appointment")
        if action == "book":
            if call_id in self._appt_by_call:
                return self._appt_by_call[call_id]
            slot = self.slots.get(slot_id or "")
            if not slot or slot.id in self.booked:
                raise CrmNotFound("slot unavailable")
            self.booked.add(slot.id)
            appt = AppointmentInfo(f"A-{len(self.appointments) + 1}", slot.start, slot.end, slot.service)
            self.appointments[appt.id] = (customer_id, appt, slot.id)
            self._appt_by_call[call_id] = appt
            return appt
        owner, appt, old_slot = self.appointments.get(appointment_id or "", (None, None, None))
        if owner != customer_id or appt is None:
            raise CrmNotFound("appointment not found")
        if old_slot:
            self.booked.discard(old_slot)
        if action == "cancel":
            appt.status = "cancelled"
            return appt
        slot = self.slots.get(slot_id or "")
        if not slot or slot.id in self.booked:
            raise CrmNotFound("slot unavailable")
        self.booked.add(slot.id)
        appt.start, appt.end = slot.start, slot.end
        self.appointments[appt.id] = (customer_id, appt, slot.id)
        return appt

    async def log_call(self, record: CallRecord) -> None:
        self.calls.append("log_call")
        self.call_logs[record.call_id] = record

    async def aclose(self) -> None:
        return None
