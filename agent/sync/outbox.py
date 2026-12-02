"""Write sync events. Always called inside the transaction of the change it describes (transactional outbox)."""
from __future__ import annotations

import json

KINDS = {"call.logged", "case.created", "case.status", "case.note", "appointment.booked", "appointment.changed", "appointment.cancelled", "customer.saved"}


def entity_of(kind: str, p: dict) -> str:
    if kind == "call.logged":
        return f"call:{p['call_id']}"
    if kind.startswith("case."):
        return f"case:{p['case_id']}"
    if kind.startswith("appointment."):
        return f"appt:{p['appointment_id']}"
    return f"customer:{p['customer_id']}"


async def emit(con, kind: str, payload: dict) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown sync event {kind}")
    await con.execute("INSERT INTO sync_outbox (kind, entity, payload) VALUES ($1, $2, $3::jsonb)", kind, entity_of(kind, payload), json.dumps(payload, ensure_ascii=False, default=str))
