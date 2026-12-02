"""Built-in CRM on PostgreSQL (schema in db/schema.sql). Same contract and idempotency rules as MemoryAdapter."""
from __future__ import annotations

import json
from datetime import date

from ..db import PgPool
from ..sync.outbox import emit
from .base import (
    AppointmentInfo, CallRecord, CaseInfo, CaseOrOrder, CrmNotFound, Customer, CustomerSummary, Slot, last_digits,
)


def _customer(r) -> Customer:
    return Customer(r["id"], r["name"], r["phone"], r["email"], r["account_id"], r["tier"])


def _appt(r) -> AppointmentInfo:
    return AppointmentInfo(r["id"], r["start_at"], r["end_at"], r["service"], r["status"])


class PgAdapter:
    def __init__(self, pool: PgPool, sync_events: bool = False) -> None:
        self.pool = pool
        self.sync_events = sync_events  # write outbox rows for the Frappe and Salesforce sync (same transaction as the change)

    async def _emit(self, con, kind: str, payload: dict) -> None:
        if self.sync_events:
            await emit(con, kind, payload)

    async def find_customer_by_phone(self, phone: str) -> Customer | None:
        async with self.pool.guard() as con:
            rows = await con.fetch("SELECT * FROM customers WHERE phone_key = $1 LIMIT 2", last_digits(phone))
        return _customer(rows[0]) if len(rows) == 1 else None  # two matches: never guess which customer it is

    async def get_customer_summary(self, customer_id: str) -> CustomerSummary:
        async with self.pool.guard() as con:
            c = await con.fetchrow("SELECT * FROM customers WHERE id = $1", customer_id)
            if not c:
                raise CrmNotFound(customer_id)
            cases = await con.fetch("SELECT * FROM cases WHERE customer_id = $1 AND status <> 'Closed' ORDER BY created_at, id", customer_id)
            appts = await con.fetch("SELECT * FROM appointments WHERE customer_id = $1 AND status = 'booked' ORDER BY start_at", customer_id)
        return CustomerSummary(_customer(c), [CaseInfo(k["id"], k["number"], k["subject"], k["status"]) for k in cases], [_appt(a) for a in appts])

    async def get_order_or_case(self, customer_id: str, ref: str | None) -> CaseOrOrder | None:
        async with self.pool.guard() as con:
            if ref:
                o = await con.fetchrow("SELECT * FROM orders WHERE ref = $1 AND customer_id = $2", ref, customer_id)
                if o:
                    return CaseOrOrder("order", o["ref"], o["status"], None, o["eta"], f"Order {o['ref']} is {o['status']}. {o['eta']}.")
            k = await con.fetchrow(
                "SELECT * FROM cases WHERE customer_id = $1 AND ($2::text IS NULL OR number = $2 OR ltrim(number, '0') = $2) ORDER BY created_at, id LIMIT 1",
                customer_id, ref)
            if k:
                return CaseOrOrder("case", k["number"], k["status"], None, None, f"Case {k['number']} ({k['subject']}) is {k['status']}.")
            if ref is None:
                o = await con.fetchrow("SELECT * FROM orders WHERE customer_id = $1 ORDER BY ref LIMIT 1", customer_id)
                if o:
                    return CaseOrOrder("order", o["ref"], o["status"], None, o["eta"], f"Order {o['ref']} is {o['status']}. {o['eta']}.")
        return None

    async def create_case(self, customer_id: str, category: str, summary: str, call_id: str) -> CaseInfo:
        async with self.pool.guard() as con:
            async with con.transaction():
                r = await con.fetchrow(
                    """INSERT INTO cases (id, number, customer_id, subject, description, status, call_id)
                       SELECT 'K-' || n, lpad((3340 + n)::text, 8, '0'), $1, $2, $3, 'New', $4 FROM (SELECT nextval('case_seq') AS n) s
                       ON CONFLICT (call_id) WHERE call_id IS NOT NULL DO NOTHING
                       RETURNING id, number, subject, status""", customer_id, category, summary, call_id)
                if r is None:  # replay: the call already created its case
                    r = await con.fetchrow("SELECT id, number, subject, status FROM cases WHERE call_id = $1", call_id)
                else:
                    await self._emit(con, "case.created", {"case_id": r["id"], "number": r["number"], "customer_id": customer_id, "subject": r["subject"],
                                                           "description": summary, "status": r["status"], "call_id": call_id})
        return CaseInfo(r["id"], r["number"], r["subject"], r["status"])

    async def add_case_note(self, case_id: str, note: str, call_id: str, customer_id: str) -> None:
        async with self.pool.guard() as con:
            owner = await con.fetchval("SELECT customer_id FROM cases WHERE id = $1", case_id)
            if owner != customer_id:
                raise CrmNotFound(case_id)
            async with con.transaction():
                added = await con.fetchval("INSERT INTO case_notes (case_id, call_id, note) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING RETURNING id", case_id, call_id, note)
                if added:  # a replay of the same note writes nothing and syncs nothing
                    await self._emit(con, "case.note", {"case_id": case_id, "note": note, "call_id": call_id})

    async def list_slots(self, service: str, date_from: date, date_to: date) -> list[Slot]:
        async with self.pool.guard() as con:
            rows = await con.fetch(
                """SELECT s.* FROM slots s WHERE s.service = $1 AND s.start_at::date BETWEEN $2 AND $3
                   AND NOT EXISTS (SELECT 1 FROM appointments a WHERE a.slot_id = s.id AND a.status = 'booked') ORDER BY s.start_at""",
                service, date_from, date_to)
        return [Slot(r["id"], r["start_at"], r["end_at"], r["service"]) for r in rows]

    async def book_appointment(self, customer_id, action, call_id, slot_id=None, appointment_id=None) -> AppointmentInfo:
        import asyncpg
        async with self.pool.guard() as con:
            async with con.transaction():
                if action == "book":
                    prev = await con.fetchrow("SELECT * FROM appointments WHERE call_id = $1", call_id)
                    if prev:
                        return _appt(prev)
                    slot = await con.fetchrow("SELECT * FROM slots WHERE id = $1", slot_id or "")
                    if not slot:
                        raise CrmNotFound("slot unavailable")
                    try:
                        async with con.transaction():  # savepoint: a lost race must not poison the outer transaction
                            r = await con.fetchrow(
                                """INSERT INTO appointments (id, customer_id, slot_id, service, start_at, end_at, status, call_id)
                                   VALUES ('A-' || nextval('appointment_seq'), $1, $2, $3, $4, $5, 'booked', $6) RETURNING *""",
                                customer_id, slot["id"], slot["service"], slot["start_at"], slot["end_at"], call_id)
                    except asyncpg.UniqueViolationError:
                        raise CrmNotFound("slot unavailable") from None
                    await self._emit(con, "appointment.booked", {"appointment_id": r["id"], "customer_id": customer_id, "service": r["service"],
                                                                 "start": r["start_at"].isoformat(), "end": r["end_at"].isoformat() if r["end_at"] else None, "call_id": call_id})
                    return _appt(r)
                cur = await con.fetchrow("SELECT * FROM appointments WHERE id = $1 AND customer_id = $2 FOR UPDATE", appointment_id or "", customer_id)
                if not cur:
                    raise CrmNotFound("appointment not found")
                if action == "cancel":
                    r = await con.fetchrow("UPDATE appointments SET status = 'cancelled' WHERE id = $1 RETURNING *", cur["id"])
                    await self._emit(con, "appointment.cancelled", {"appointment_id": r["id"], "customer_id": customer_id})
                    return _appt(r)
                slot = await con.fetchrow("SELECT * FROM slots WHERE id = $1", slot_id or "")
                if not slot:
                    raise CrmNotFound("slot unavailable")
                taken = await con.fetchval("SELECT 1 FROM appointments WHERE slot_id = $1 AND status = 'booked' AND id <> $2", slot["id"], cur["id"])
                if taken:
                    raise CrmNotFound("slot unavailable")
                r = await con.fetchrow(
                    "UPDATE appointments SET slot_id = $2, start_at = $3, end_at = $4, status = 'booked' WHERE id = $1 RETURNING *",
                    cur["id"], slot["id"], slot["start_at"], slot["end_at"])
                await self._emit(con, "appointment.changed", {"appointment_id": r["id"], "customer_id": customer_id, "service": r["service"],
                                                              "start": r["start_at"].isoformat(), "end": r["end_at"].isoformat() if r["end_at"] else None})
                return _appt(r)

    async def log_call(self, record: CallRecord) -> None:
        async with self.pool.guard() as con:
            async with con.transaction():
                inserted = await con.fetchval(
                    """INSERT INTO calls (call_id, started_at, duration_s, caller_phone, customer_id, language, outcome, summary, intent,
                                          sentiment, handoff_reason, tools_used, prompt_version, direction, stats)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15::jsonb)
                       ON CONFLICT (call_id) DO UPDATE SET duration_s = EXCLUDED.duration_s, customer_id = EXCLUDED.customer_id,
                         language = EXCLUDED.language, outcome = EXCLUDED.outcome, summary = EXCLUDED.summary, intent = EXCLUDED.intent,
                         sentiment = EXCLUDED.sentiment, handoff_reason = EXCLUDED.handoff_reason, tools_used = EXCLUDED.tools_used,
                         prompt_version = EXCLUDED.prompt_version, direction = EXCLUDED.direction, stats = EXCLUDED.stats
                       RETURNING (xmax = 0)""",
                    record.call_id, record.started_at, record.duration_s, record.caller_phone, record.customer_id, record.language,
                    record.outcome, record.summary, record.intent, record.sentiment, record.handoff_reason, list(record.tools_used),
                    record.prompt_version, record.direction, json.dumps(record.stats))
                if inserted:  # the first time only; a retried log_call is an update and syncs nothing new
                    await self._emit(con, "call.logged", {"call_id": record.call_id, "started_at": record.started_at.isoformat(), "duration_s": record.duration_s,
                                                          "caller_phone": record.caller_phone, "customer_id": record.customer_id, "language": record.language,
                                                          "outcome": record.outcome, "summary": record.summary, "intent": record.intent,
                                                          "sentiment": record.sentiment, "handoff_reason": record.handoff_reason, "direction": record.direction})
                await con.execute(
                    "INSERT INTO transcripts (call_id, turns) VALUES ($1, $2::jsonb) ON CONFLICT (call_id) DO UPDATE SET turns = EXCLUDED.turns",
                    record.call_id, json.dumps(record.transcript, ensure_ascii=False))

    async def aclose(self) -> None:
        await self.pool.close()
