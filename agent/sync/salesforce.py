"""Push our CRM events to Salesforce. Customers are matched to existing Salesforce Contacts by phone number; nothing creates or edits Contacts.

What goes where (the Salesforce metadata and the integration user's permissions are in salesforce/):
  call.logged            -> Task (call log), keyed on the call id
  case.created           -> Case, keyed on the originating call id (or case-<id> for a case staff opened)
  case.status / case.note-> Case status / CaseComment on that Case
  appointment.*          -> Event keyed appt-<id> (booked and changed upsert it, cancelled deletes it)
  customer.saved         -> not sent (Contacts are not written)
Every write is keyed, so a retry after a timeout updates the same record instead of adding another.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from ..crm.base import CallRecord, CrmAmbiguous
from ..crm.salesforce import SalesforceAdapter
from .worker import Defer, Links, Local, Skip

STATUS = {"New": "New", "Open": "Working", "Escalated": "Escalated", "Callback": "Working", "Closed": "Closed"}


class SalesforceSink:
    name = "salesforce"
    kinds = frozenset({"call.logged", "case.created", "case.status", "case.note", "appointment.booked", "appointment.changed", "appointment.cancelled"})

    def __init__(self, sf: SalesforceAdapter, tz: str = "Asia/Dhaka") -> None:
        self.sf, self.tz = sf, ZoneInfo(tz)

    def _utc(self, iso: str) -> datetime:
        d = datetime.fromisoformat(iso)
        return (d.replace(tzinfo=self.tz) if d.tzinfo is None else d).astimezone(timezone.utc)  # slot times are clinic-local without a zone

    async def _contact(self, customer_id: str | None, links: Links, local: Local) -> str | None:
        """The Salesforce Contact for one of our customers, or None. Remembers a match; remembers 'ambiguous' as a permanent no."""
        if not customer_id:
            return None
        known = await links.get(f"customer:{customer_id}")
        if known is not None:
            return known or None
        cust = await local.customer(customer_id)
        if not cust:
            return None
        try:
            c = await self.sf.find_customer_by_phone(cust["phone"])
        except CrmAmbiguous:
            await links.set(f"customer:{customer_id}", "")  # two contacts share the number: never guess
            return None
        if c:
            await links.set(f"customer:{customer_id}", c.id)
        return c.id if c else None  # no match is not remembered: the contact may be added later

    async def _case(self, case_id: str, links: Links) -> str:
        link = await links.get(f"case:{case_id}")
        if link is None:
            raise Defer(f"case {case_id} has not reached Salesforce yet")
        if link == "":
            raise Skip(f"case {case_id} is not in Salesforce (no matching contact)")
        return link

    async def deliver(self, kind: str, p: dict, outbox_id: int, links: Links, local: Local) -> str | None:
        if kind == "call.logged":
            contact = await self._contact(p.get("customer_id"), links, local)
            await self.sf.log_call(CallRecord(p["call_id"], datetime.fromisoformat(p["started_at"]), p["duration_s"], p["caller_phone"], contact, p["language"], p["outcome"],
                                              summary=p.get("summary") or "", intent=p.get("intent"), sentiment=p.get("sentiment"), handoff_reason=p.get("handoff_reason"),
                                              direction=p.get("direction", "inbound")))
            return "task upserted" + ("" if contact else " (no matching contact)")
        if kind == "case.created":
            contact = await self._contact(p["customer_id"], links, local)
            if not contact:
                await links.set(f"case:{p['case_id']}", "")
                raise Skip("no matching Salesforce contact for this customer")
            k = await self.sf.create_case(contact, p["subject"], p.get("description") or "", p.get("call_id") or f"case-{p['case_id']}")
            await links.set(f"case:{p['case_id']}", k.id)
            return f"case {k.number}"
        if kind == "case.status":
            await self.sf.set_case_status(await self._case(p["case_id"], links), STATUS.get(p["status"], "Working"))
            return p["status"]
        if kind == "case.note":
            sf_case = await self._case(p["case_id"], links)
            contact = await self._contact(await local.case_customer_id(p["case_id"]), links, local)
            if not contact:
                raise Skip("no matching Salesforce contact for this case")
            await self.sf.add_case_note(sf_case, p["note"], f"sync-{outbox_id}", contact)
            return "comment added"
        if kind in ("appointment.booked", "appointment.changed"):
            contact = await self._contact(p["customer_id"], links, local)
            if not contact:
                raise Skip("no matching Salesforce contact for this customer")
            end = self._utc(p["end"]) if p.get("end") else None
            ev = await self.sf.upsert_event(contact, f"appt-{p['appointment_id']}", p["service"], self._utc(p["start"]), end)
            await links.set(f"appt:{p['appointment_id']}", ev)
            return "event upserted"
        if kind == "appointment.cancelled":
            await self.sf.delete_event(f"appt-{p['appointment_id']}")
            return "event deleted"
        raise Skip(f"unhandled {kind}")
