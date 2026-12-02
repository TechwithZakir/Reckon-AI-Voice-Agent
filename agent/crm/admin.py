"""Staff-side management of the built-in CRM: customers, orders, cases, appointment slots and appointments.

This is what the console's CRM pages use, so the agent has real records to work with without any outside CRM. The agent itself
reads and writes through `CrmAdapter` (builtin_pg or memory); this module is the people-facing side of the same tables.
Two implementations, one contract (tests/unit/test_crm_admin.py runs both): MemoryCrmAdmin works on MemoryAdapter's data, PgCrmAdmin on
the Postgres schema in db/schema.sql.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Protocol

from .base import CaseInfo, Customer, Slot, last_digits, normalize_phone

CASE_STATUSES = ("New", "Open", "Escalated", "Callback", "Closed")
ORDER_STATUSES = ("Processing", "Shipped", "Delivered", "Cancelled")
TIERS = ("Standard", "Premium")


class AdminError(Exception):
    pass


class AdminNotFound(AdminError):
    pass


class AdminConflict(AdminError):
    pass


class AdminInvalid(AdminError):
    pass


def clean_customer(f: dict[str, Any]) -> dict[str, Any]:
    name, phone = (f.get("name") or "").strip(), normalize_phone(f.get("phone") or "")
    if not name:
        raise AdminInvalid("name is required")
    if len("".join(c for c in phone if c.isdigit())) < 10:
        raise AdminInvalid("phone must be a full number with at least 10 digits")
    if f.get("tier") not in (None, "", *TIERS):
        raise AdminInvalid(f"tier must be one of {TIERS}")
    return {"name": name, "phone": phone, "email": (f.get("email") or "").strip() or None, "tier": f.get("tier") or None}


class CrmAdmin(Protocol):
    async def customers(self) -> list[dict]: ...
    async def save_customer(self, customer_id: str | None, fields: dict) -> dict: ...
    async def orders(self) -> list[dict]: ...
    async def save_order(self, ref: str, fields: dict, create: bool) -> dict: ...
    async def cases(self, status: str | None = None) -> list[dict]: ...
    async def get_case(self, case_id: str) -> dict: ...
    async def create_case(self, customer_id: str, subject: str, description: str) -> dict: ...
    async def set_case_status(self, case_id: str, status: str) -> dict: ...
    async def add_case_note(self, case_id: str, note: str, actor: str) -> dict: ...
    async def slots(self, service: str | None = None) -> list[dict]: ...
    async def add_slots(self, service: str, first_start: datetime, minutes: int, count: int) -> list[dict]: ...
    async def delete_slot(self, slot_id: str) -> None: ...
    async def appointments(self, status: str | None = None) -> list[dict]: ...
    async def cancel_appointment(self, appointment_id: str) -> dict: ...


def _check_slots(service: str, minutes: int, count: int) -> None:
    if not service.strip():
        raise AdminInvalid("service is required")
    if not (5 <= minutes <= 480) or not (1 <= count <= 60):
        raise AdminInvalid("minutes must be 5 to 480 and count 1 to 60")


# ---------------------------------------------------------------- memory
class MemoryCrmAdmin:
    def __init__(self, crm) -> None:
        self.c = crm  # a MemoryAdapter

    def _name(self, cid): return self.c.customers[cid].name if cid in self.c.customers else ""

    def _cust(self, c: Customer) -> dict:
        return {"id": c.id, "name": c.name, "phone": c.phone, "email": c.email, "tier": c.tier, "since": ""}

    async def customers(self): return [self._cust(c) for c in self.c.customers.values()]

    async def save_customer(self, customer_id, fields):
        f = clean_customer(fields)
        if any(last_digits(o.phone) == last_digits(f["phone"]) and o.id != customer_id for o in self.c.customers.values()):
            raise AdminConflict("another customer already has this phone number")
        if customer_id is None:
            customer_id = "C-%d" % (1 + max([int(i[2:]) for i in self.c.customers if i[2:].isdigit()] or [1000]))
            self.c.customers[customer_id] = Customer(customer_id, f["name"], f["phone"], f["email"], tier=f["tier"])
        elif customer_id in self.c.customers:
            self.c.customers[customer_id] = Customer(customer_id, f["name"], f["phone"], f["email"], tier=f["tier"])
        else:
            raise AdminNotFound(customer_id)
        return self._cust(self.c.customers[customer_id])

    def _order(self, ref, v): return {"ref": ref, "customer_id": v[0], "customer_name": self._name(v[0]), "status": v[1], "eta": v[2]}

    async def orders(self): return [self._order(r, v) for r, v in self.c.orders.items()]

    async def save_order(self, ref, fields, create):
        ref = ref.strip()
        if not ref or fields.get("status") not in ORDER_STATUSES:
            raise AdminInvalid(f"order reference is required and status must be one of {ORDER_STATUSES}")
        cid = fields.get("customer_id")
        if cid not in self.c.customers:
            raise AdminNotFound(f"customer {cid}")
        if create and ref in self.c.orders:
            raise AdminConflict("an order with this reference already exists")
        if not create and ref not in self.c.orders:
            raise AdminNotFound(ref)
        self.c.orders[ref] = (cid, fields["status"], fields.get("eta") or "")
        return self._order(ref, self.c.orders[ref])

    def _case(self, k: CaseInfo) -> dict:
        cid = self.c.case_owner.get(k.id, "")
        return {"id": k.id, "number": k.number, "customer_id": cid, "customer_name": self._name(cid), "subject": k.subject, "description": "",
                "status": k.status, "call_id": next((cl for cl, v in self.c._case_by_call.items() if v.id == k.id), None), "created_at": None}

    async def cases(self, status=None): return [self._case(k) for k in self.c.cases.values() if status in (None, k.status)]

    async def get_case(self, case_id):
        if case_id not in self.c.cases:
            raise AdminNotFound(case_id)
        return {**self._case(self.c.cases[case_id]), "notes": [{"call_id": cl, "note": n, "at": None} for cid, cl, n in self.c.notes if cid == case_id]}

    async def create_case(self, customer_id, subject, description):
        if customer_id not in self.c.customers:
            raise AdminNotFound(f"customer {customer_id}")
        n = len(self.c.cases) + 1
        k = CaseInfo(f"K-{n}", f"{3340 + n:08d}", subject.strip()[:240], "New")
        self.c.cases[k.id], self.c.case_owner[k.id] = k, customer_id
        return self._case(k)

    async def set_case_status(self, case_id, status):
        if status not in CASE_STATUSES:
            raise AdminInvalid(f"status must be one of {CASE_STATUSES}")
        if case_id not in self.c.cases:
            raise AdminNotFound(case_id)
        self.c.cases[case_id].status = status
        return self._case(self.c.cases[case_id])

    async def add_case_note(self, case_id, note, actor):
        if case_id not in self.c.cases:
            raise AdminNotFound(case_id)
        self.c.notes.append((case_id, f"staff:{actor}", note))
        return await self.get_case(case_id)

    def _booked_by(self, slot_id):
        return next(((aid, v) for aid, v in self.c.appointments.items() if v[2] == slot_id and v[1].status == "booked"), None)

    def _slot(self, s: Slot) -> dict:
        held = self._booked_by(s.id)
        return {"id": s.id, "service": s.service, "start": s.start.isoformat(), "end": s.end.isoformat(),
                "appointment_id": held[0] if held else None, "customer_name": self._name(held[1][0]) if held else None}

    async def slots(self, service=None): return [self._slot(s) for s in sorted(self.c.slots.values(), key=lambda s: s.start) if service in (None, s.service)]

    async def add_slots(self, service, first_start, minutes, count):
        _check_slots(service, minutes, count)
        out = []
        for i in range(count):
            sid = "S-%d" % (1 + max([int(x[2:]) for x in self.c.slots if x[2:].isdigit()] or [0]))
            start = first_start + timedelta(minutes=minutes * i)
            self.c.slots[sid] = Slot(sid, start, start + timedelta(minutes=minutes), service.strip())
            out.append(self._slot(self.c.slots[sid]))
        return out

    async def delete_slot(self, slot_id):
        if slot_id not in self.c.slots:
            raise AdminNotFound(slot_id)
        if self._booked_by(slot_id):
            raise AdminConflict("this slot is booked; cancel the appointment first")
        del self.c.slots[slot_id]

    def _appt(self, aid, v) -> dict:
        cid, a, _ = v
        return {"id": aid, "customer_id": cid, "customer_name": self._name(cid), "service": a.service, "start": a.start.isoformat(),
                "end": a.end.isoformat() if a.end else None, "status": a.status}

    async def appointments(self, status=None): return [self._appt(i, v) for i, v in self.c.appointments.items() if status in (None, v[1].status)]

    async def cancel_appointment(self, appointment_id):
        v = self.c.appointments.get(appointment_id)
        if not v:
            raise AdminNotFound(appointment_id)
        v[1].status = "cancelled"
        self.c.booked.discard(v[2])
        return self._appt(appointment_id, v)


# ---------------------------------------------------------------- postgres
class PgCrmAdmin:
    def __init__(self, pool, sync_events: bool = False) -> None:
        self.pool = pool
        self.sync_events = sync_events  # write outbox rows for the Frappe and Salesforce sync, in the same transaction

    async def _emit(self, con, kind: str, payload: dict) -> None:
        if self.sync_events:
            from ..sync.outbox import emit
            await emit(con, kind, payload)

    @staticmethod
    def _cust(r) -> dict:
        return {"id": r["id"], "name": r["name"], "phone": r["phone"], "email": r["email"], "tier": r["tier"], "since": r["since"].isoformat()}

    async def customers(self):
        async with self.pool.guard() as con:
            return [self._cust(r) for r in await con.fetch("SELECT * FROM customers ORDER BY id")]

    async def save_customer(self, customer_id, fields):
        f = clean_customer(fields)
        async with self.pool.guard() as con:
            async with con.transaction():
                await con.execute("SELECT pg_advisory_xact_lock(7002)")
                clash = await con.fetchval("SELECT id FROM customers WHERE phone_key = $1 AND id IS DISTINCT FROM $2", last_digits(f["phone"]), customer_id)
                if clash:
                    raise AdminConflict("another customer already has this phone number")
                if customer_id is None:
                    n = await con.fetchval("SELECT coalesce(max(substr(id, 3)::int), 1000) + 1 FROM customers WHERE id ~ '^C-[0-9]+$'")
                    customer_id = f"C-{n}"
                    await con.execute("INSERT INTO customers (id, name, phone, email, tier) VALUES ($1, $2, $3, $4, $5)", customer_id, f["name"], f["phone"], f["email"], f["tier"])
                else:
                    ok = await con.fetchval("UPDATE customers SET name = $2, phone = $3, email = $4, tier = $5 WHERE id = $1 RETURNING 1", customer_id, f["name"], f["phone"], f["email"], f["tier"])
                    if not ok:
                        raise AdminNotFound(customer_id)
                row = self._cust(await con.fetchrow("SELECT * FROM customers WHERE id = $1", customer_id))
                await self._emit(con, "customer.saved", {"customer_id": customer_id, "name": row["name"], "phone": row["phone"], "email": row["email"], "tier": row["tier"]})
                return row

    @staticmethod
    def _order(r) -> dict:
        return {"ref": r["ref"], "customer_id": r["customer_id"], "customer_name": r["name"], "status": r["status"], "eta": r["eta"] or ""}

    async def orders(self):
        async with self.pool.guard() as con:
            return [self._order(r) for r in await con.fetch("SELECT o.*, c.name FROM orders o JOIN customers c ON c.id = o.customer_id ORDER BY o.ref")]

    async def save_order(self, ref, fields, create):
        ref = ref.strip()
        if not ref or fields.get("status") not in ORDER_STATUSES:
            raise AdminInvalid(f"order reference is required and status must be one of {ORDER_STATUSES}")
        async with self.pool.guard() as con:
            async with con.transaction():
                if not await con.fetchval("SELECT 1 FROM customers WHERE id = $1", fields.get("customer_id")):
                    raise AdminNotFound(f"customer {fields.get('customer_id')}")
                exists = await con.fetchval("SELECT 1 FROM orders WHERE ref = $1", ref)
                if create and exists:
                    raise AdminConflict("an order with this reference already exists")
                if not create and not exists:
                    raise AdminNotFound(ref)
                await con.execute("""INSERT INTO orders (ref, customer_id, status, eta) VALUES ($1, $2, $3, $4)
                                     ON CONFLICT (ref) DO UPDATE SET customer_id = EXCLUDED.customer_id, status = EXCLUDED.status, eta = EXCLUDED.eta""",
                                  ref, fields["customer_id"], fields["status"], fields.get("eta") or "")
                return self._order(await con.fetchrow("SELECT o.*, c.name FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.ref = $1", ref))

    @staticmethod
    def _case(r) -> dict:
        return {"id": r["id"], "number": r["number"], "customer_id": r["customer_id"], "customer_name": r["name"], "subject": r["subject"],
                "description": r["description"], "status": r["status"], "call_id": r["call_id"], "created_at": r["created_at"].isoformat()}

    _CASE_SQL = "SELECT k.*, c.name FROM cases k JOIN customers c ON c.id = k.customer_id"

    async def cases(self, status=None):
        async with self.pool.guard() as con:
            return [self._case(r) for r in await con.fetch(f"{self._CASE_SQL} WHERE ($1::text IS NULL OR k.status = $1) ORDER BY k.created_at DESC, k.id DESC", status)]

    async def get_case(self, case_id):
        async with self.pool.guard() as con:
            r = await con.fetchrow(f"{self._CASE_SQL} WHERE k.id = $1", case_id)
            if not r:
                raise AdminNotFound(case_id)
            notes = await con.fetch("SELECT call_id, note, created_at FROM case_notes WHERE case_id = $1 ORDER BY id", case_id)
        return {**self._case(r), "notes": [{"call_id": n["call_id"], "note": n["note"], "at": n["created_at"].isoformat()} for n in notes]}

    async def create_case(self, customer_id, subject, description):
        async with self.pool.guard() as con:
            if not await con.fetchval("SELECT 1 FROM customers WHERE id = $1", customer_id):
                raise AdminNotFound(f"customer {customer_id}")
            async with con.transaction():
                r = await con.fetchrow(
                    """INSERT INTO cases (id, number, customer_id, subject, description, status)
                       SELECT 'K-' || n, lpad((3340 + n)::text, 8, '0'), $1, $2, $3, 'New' FROM (SELECT nextval('case_seq') AS n) s RETURNING id, number, subject, status""",
                    customer_id, subject.strip()[:240], description)
                kid = r["id"]
                await self._emit(con, "case.created", {"case_id": kid, "number": r["number"], "customer_id": customer_id, "subject": r["subject"],
                                                       "description": description, "status": r["status"], "call_id": None})
        return await self.get_case(kid)

    async def set_case_status(self, case_id, status):
        if status not in CASE_STATUSES:
            raise AdminInvalid(f"status must be one of {CASE_STATUSES}")
        async with self.pool.guard() as con:
            async with con.transaction():
                if not await con.fetchval("UPDATE cases SET status = $2 WHERE id = $1 RETURNING 1", case_id, status):
                    raise AdminNotFound(case_id)
                await self._emit(con, "case.status", {"case_id": case_id, "status": status})
        return await self.get_case(case_id)

    async def add_case_note(self, case_id, note, actor):
        async with self.pool.guard() as con:
            if not await con.fetchval("SELECT 1 FROM cases WHERE id = $1", case_id):
                raise AdminNotFound(case_id)
            async with con.transaction():
                added = await con.fetchval("INSERT INTO case_notes (case_id, call_id, note) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING RETURNING id", case_id, f"staff:{actor}", note)
                if added:
                    await self._emit(con, "case.note", {"case_id": case_id, "note": note, "call_id": f"staff:{actor}"})
        return await self.get_case(case_id)

    @staticmethod
    def _slot(r) -> dict:
        return {"id": r["id"], "service": r["service"], "start": r["start_at"].isoformat(), "end": r["end_at"].isoformat(),
                "appointment_id": r["appt"], "customer_name": r["name"]}

    _SLOT_SQL = """SELECT s.*, a.id AS appt, c.name FROM slots s LEFT JOIN appointments a ON a.slot_id = s.id AND a.status = 'booked'
                   LEFT JOIN customers c ON c.id = a.customer_id"""

    async def slots(self, service=None):
        async with self.pool.guard() as con:
            return [self._slot(r) for r in await con.fetch(f"{self._SLOT_SQL} WHERE ($1::text IS NULL OR s.service = $1) ORDER BY s.start_at, s.id", service)]

    async def add_slots(self, service, first_start, minutes, count):
        _check_slots(service, minutes, count)
        out = []
        async with self.pool.guard() as con:
            async with con.transaction():
                await con.execute("SELECT pg_advisory_xact_lock(7003)")
                n = await con.fetchval("SELECT coalesce(max(substr(id, 3)::int), 0) FROM slots WHERE id ~ '^S-[0-9]+$'")
                for i in range(count):
                    start = first_start.replace(tzinfo=None) + timedelta(minutes=minutes * i)
                    sid = f"S-{n + i + 1}"
                    await con.execute("INSERT INTO slots (id, service, start_at, end_at) VALUES ($1, $2, $3, $4)", sid, service.strip(), start, start + timedelta(minutes=minutes))
                    out.append(sid)
        async with self.pool.guard() as con:
            return [self._slot(r) for r in await con.fetch(f"{self._SLOT_SQL} WHERE s.id = ANY($1) ORDER BY s.start_at", out)]

    async def delete_slot(self, slot_id):
        async with self.pool.guard() as con:
            async with con.transaction():
                if not await con.fetchval("SELECT 1 FROM slots WHERE id = $1", slot_id):
                    raise AdminNotFound(slot_id)
                if await con.fetchval("SELECT 1 FROM appointments WHERE slot_id = $1 AND status = 'booked'", slot_id):
                    raise AdminConflict("this slot is booked; cancel the appointment first")
                await con.execute("UPDATE appointments SET slot_id = NULL WHERE slot_id = $1", slot_id)  # keep cancelled history, drop the link
                await con.execute("DELETE FROM slots WHERE id = $1", slot_id)

    @staticmethod
    def _appt(r) -> dict:
        return {"id": r["id"], "customer_id": r["customer_id"], "customer_name": r["name"], "service": r["service"], "start": r["start_at"].isoformat(),
                "end": r["end_at"].isoformat() if r["end_at"] else None, "status": r["status"]}

    async def appointments(self, status=None):
        async with self.pool.guard() as con:
            return [self._appt(r) for r in await con.fetch(
                "SELECT a.*, c.name FROM appointments a JOIN customers c ON c.id = a.customer_id WHERE ($1::text IS NULL OR a.status = $1) ORDER BY a.start_at DESC", status)]

    async def cancel_appointment(self, appointment_id):
        async with self.pool.guard() as con:
            async with con.transaction():
                row = await con.fetchrow("UPDATE appointments SET status = 'cancelled' WHERE id = $1 AND status = 'booked' RETURNING customer_id", appointment_id)
                if row:  # cancelling one that is already cancelled is a no-op and syncs nothing
                    await self._emit(con, "appointment.cancelled", {"appointment_id": appointment_id, "customer_id": row["customer_id"]})
                elif not await con.fetchval("SELECT 1 FROM appointments WHERE id = $1", appointment_id):
                    raise AdminNotFound(appointment_id)
            return self._appt(await con.fetchrow("SELECT a.*, c.name FROM appointments a JOIN customers c ON c.id = a.customer_id WHERE a.id = $1", appointment_id))
