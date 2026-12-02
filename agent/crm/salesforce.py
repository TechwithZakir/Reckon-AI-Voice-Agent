"""Salesforce adapter: connected app + JWT bearer flow, REST/SOQL/SOSL over httpx.

Standard objects: Contact, Case, CaseComment, Order, Event, Task.
Custom items you must create in the org (names are configurable in SalesforceConfig):
  - Call_Id__c   (Text 80, External ID, Unique) on Case, Event and Task  -> idempotent upserts keyed on the call id
  - Slot_Id__c   (Text 18, Unique) on Event -> which slot an appointment holds; the unique rule stops a double booking
  - Slot__c      (Start__c DateTime, End__c DateTime, Service__c Text, Booked__c Checkbox) -> bookable slots
    (swap list_slots for the Salesforce Scheduler / Field Service API if the org uses it)
Integration user: least privilege, see salesforce/ (metadata and the Voice_Agent_Integration permission set).
"""
from __future__ import annotations

import asyncio
import re
import time
from urllib.parse import quote
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from .base import (
    AppointmentInfo, CallRecord, CaseInfo, CaseOrOrder, CrmAmbiguous, CrmAuthError, CrmError, CrmNotFound,
    Customer, CustomerSummary, Slot, normalize_phone,
)
from .http import send

SF_DT = "%Y-%m-%dT%H:%M:%S.000+0000"


@dataclass
class SalesforceConfig:
    client_id: str
    username: str
    private_key_pem: str
    login_url: str = "https://login.salesforce.com"  # use https://test.salesforce.com for sandboxes
    api_version: str = "v60.0"
    timeout_s: float = 2.0
    external_id_field: str = "Call_Id__c"
    slot_object: str = "Slot__c"
    slot_ref_field: str = "Slot_Id__c"  # on Event: which slot the appointment holds (Text 18, Unique)
    # Whose orders a verified caller may hear about: "account" (every order on the caller's Account, so a colleague's too: right for a company
    # account manager) or "contact" (only orders whose `order_contact_field` is the caller: right for individual customers).
    order_scope: str = "account"
    order_contact_field: str = "BillToContactId"  # a Contact lookup on Order; change it if your org uses another field
    default_cc: str = "880"

    def __post_init__(self) -> None:
        if self.order_scope not in ("account", "contact"):
            raise ValueError("order_scope must be 'account' or 'contact'")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", self.order_contact_field):  # it goes into a query, so it must look like a field name
            raise ValueError("order_contact_field must be a field name")


def seg(value: str) -> str:
    """Make a value safe to put in one URL path segment: no '/', '..' or '?' can steer the request to another record."""
    return quote(str(value), safe="")


def soql_str(value: str) -> str:
    """Escape a value for use inside a single-quoted SOQL literal."""
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def sosl_str(value: str) -> str:
    """Escape a value for use inside a SOSL FIND {...} term."""
    out = []
    for ch in str(value):
        out.append("\\" + ch if ch in '?&|!{}[]()^~*:\\"\'+-' else ch)
    return "".join(out)


def _parse_dt(s: str | None) -> datetime:
    if not s:
        return datetime.now(timezone.utc)
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


class SalesforceAdapter:
    def __init__(self, cfg: SalesforceConfig, client: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self._client = client or httpx.AsyncClient(timeout=cfg.timeout_s)
        self._token: str | None = None
        self._instance: str | None = None
        self._expires = 0.0
        self._lock = asyncio.Lock()

    # ---------- auth ----------
    def _assertion(self) -> str:
        import jwt  # PyJWT[crypto]

        now = int(time.time())
        claims = {"iss": self.cfg.client_id, "sub": self.cfg.username, "aud": self.cfg.login_url, "exp": now + 180}
        return jwt.encode(claims, self.cfg.private_key_pem, algorithm="RS256")

    async def _ensure_token(self, force: bool = False) -> None:
        async with self._lock:
            if not force and self._token and time.time() < self._expires:
                return
            resp = await self._client.post(
                f"{self.cfg.login_url}/services/oauth2/token",
                data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": self._assertion()},
            )
            if resp.status_code != 200:
                raise CrmAuthError(f"Salesforce token request failed: {resp.status_code} {resp.text[:150]}")
            body = resp.json()
            self._token = body["access_token"]
            self._instance = body["instance_url"]
            self._expires = time.time() + 55 * 60

    async def _call(self, method: str, path: str, ok: tuple[int, ...] = (200, 201, 204), **kw: Any) -> httpx.Response:
        await self._ensure_token()
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self._token}", **kw.pop("headers", {})}
            url = f"{self._instance}/services/data/{self.cfg.api_version}{path}"
            try:
                return await send(self._client, method, url, ok=ok, headers=headers, **kw)
            except CrmAuthError:
                if attempt == 1:
                    raise
                await self._ensure_token(force=True)  # token revoked or expired early: refresh once
        raise CrmAuthError("unreachable")

    async def _query(self, soql: str) -> list[dict[str, Any]]:
        r = await self._call("GET", "/query", params={"q": soql})
        return r.json().get("records", [])

    # ---------- reads ----------
    async def find_customer_by_phone(self, phone: str) -> Customer | None:
        p = normalize_phone(phone, self.cfg.default_cc)
        local = p[len(self.cfg.default_cc) + 1:] if p.startswith("+" + self.cfg.default_cc) else p.lstrip("+")
        sosl = (
            f"FIND {{{sosl_str(local)}}} IN PHONE FIELDS "
            "RETURNING Contact(Id, Name, Phone, MobilePhone, Email, AccountId)"
        )
        r = await self._call("GET", "/search", params={"q": sosl})
        hits = r.json().get("searchRecords", [])
        if len(hits) > 1:
            raise CrmAmbiguous(f"{len(hits)} contacts share this number")
        if not hits:
            return None
        h = hits[0]
        return Customer(h["Id"], h.get("Name") or "", h.get("MobilePhone") or h.get("Phone") or p,
                        h.get("Email"), h.get("AccountId"))

    async def get_customer_summary(self, customer_id: str) -> CustomerSummary:
        cid = soql_str(customer_id)
        contacts = await self._query(f"SELECT Id, Name, Phone, MobilePhone, Email, AccountId FROM Contact WHERE Id = '{cid}'")
        if not contacts:
            raise CrmNotFound(customer_id)
        c = contacts[0]
        cust = Customer(c["Id"], c.get("Name") or "", c.get("MobilePhone") or c.get("Phone") or "", c.get("Email"), c.get("AccountId"))
        cases = await self._query(
            "SELECT Id, CaseNumber, Subject, Status FROM Case "
            f"WHERE ContactId = '{cid}' AND IsClosed = false ORDER BY CreatedDate DESC LIMIT 5"
        )
        now = datetime.now(timezone.utc).strftime(SF_DT)
        events = await self._query(
            "SELECT Id, Subject, StartDateTime, EndDateTime FROM Event "
            f"WHERE WhoId = '{cid}' AND StartDateTime >= {now.replace('.000+0000', 'Z')} ORDER BY StartDateTime LIMIT 3"
        )
        return CustomerSummary(
            cust,
            [CaseInfo(k["Id"], k["CaseNumber"], k.get("Subject") or "", k["Status"]) for k in cases],
            [AppointmentInfo(e["Id"], _parse_dt(e["StartDateTime"]), _parse_dt(e["EndDateTime"]), e.get("Subject") or "") for e in events],
        )

    async def get_order_or_case(self, customer_id: str, ref: str | None) -> CaseOrOrder | None:
        cid = soql_str(customer_id)
        if ref:
            r = soql_str(ref.strip().lstrip("0") or ref)
            owner = (f"{self.cfg.order_contact_field} = '{cid}'" if self.cfg.order_scope == "contact"
                     else f"Account.Id IN (SELECT AccountId FROM Contact WHERE Id = '{cid}')")
            orders = await self._query(
                "SELECT OrderNumber, Status, EffectiveDate, Account.Name FROM Order "
                f"WHERE OrderNumber LIKE '%{r}' AND {owner} LIMIT 1"
            )
            if orders:
                o = orders[0]
                return CaseOrOrder("order", o["OrderNumber"], o["Status"], o.get("EffectiveDate"), None,
                                   f"Order {o['OrderNumber']} is {o['Status']}.")
            cases = await self._query(
                "SELECT CaseNumber, Subject, Status, LastModifiedDate FROM Case "
                f"WHERE ContactId = '{cid}' AND CaseNumber LIKE '%{r}' LIMIT 1"
            )
        else:
            cases = await self._query(
                "SELECT CaseNumber, Subject, Status, LastModifiedDate FROM Case "
                f"WHERE ContactId = '{cid}' ORDER BY LastModifiedDate DESC LIMIT 1"
            )
        if not cases:
            return None
        k = cases[0]
        return CaseOrOrder("case", k["CaseNumber"], k["Status"], k.get("LastModifiedDate"), None,
                           f"Case {k['CaseNumber']} ({k.get('Subject') or 'no subject'}) is {k['Status']}.")

    # ---------- writes (idempotent on call_id) ----------
    async def create_case(self, customer_id: str, category: str, summary: str, call_id: str) -> CaseInfo:
        ext = self.cfg.external_id_field
        body = {"ContactId": customer_id, "Subject": category[:240], "Description": summary[:30000],
                "Origin": "Phone", "Status": "New"}
        await self._call("PATCH", f"/sobjects/Case/{ext}/{seg(call_id)}", json=body, ok=(200, 201, 204))
        # PATCH upsert returns the id only on create (201); look the record up in every case so replays behave the same.
        rows = await self._query(f"SELECT Id, CaseNumber, Subject, Status FROM Case WHERE {ext} = '{soql_str(call_id)}' LIMIT 1")
        if not rows:
            raise CrmError("case upsert succeeded but record not found")
        k = rows[0]
        return CaseInfo(k["Id"], k["CaseNumber"], k.get("Subject") or "", k["Status"])

    async def add_case_note(self, case_id: str, note: str, call_id: str, customer_id: str) -> None:
        cid, kid = soql_str(customer_id), soql_str(case_id)
        owned = await self._query(f"SELECT Id FROM Case WHERE Id = '{kid}' AND ContactId = '{cid}' LIMIT 1")
        if not owned:
            raise CrmNotFound(case_id)  # never let a verified caller write to someone else's case
        marker = f"[call:{call_id}]"
        existing = await self._query(
            f"SELECT Id FROM CaseComment WHERE ParentId = '{kid}' AND CommentBody LIKE '{soql_str(marker)}%' LIMIT 1"
        )
        if existing:
            return
        await self._call("POST", "/sobjects/CaseComment",
                         json={"ParentId": case_id, "CommentBody": f"{marker} {note}"[:3900], "IsPublished": False})

    async def list_slots(self, service: str, date_from: date, date_to: date) -> list[Slot]:
        o = self.cfg.slot_object
        rows = await self._query(
            f"SELECT Id, Start__c, End__c, Service__c FROM {o} WHERE Booked__c = false "
            f"AND Service__c = '{soql_str(service)}' "
            f"AND Start__c >= {date_from.isoformat()}T00:00:00Z AND Start__c <= {date_to.isoformat()}T23:59:59Z "
            "ORDER BY Start__c LIMIT 6"
        )
        return [Slot(r["Id"], _parse_dt(r["Start__c"]), _parse_dt(r["End__c"]), r["Service__c"]) for r in rows]

    async def book_appointment(self, customer_id, action, call_id, slot_id=None, appointment_id=None) -> AppointmentInfo:
        ext, o, ref = self.cfg.external_id_field, self.cfg.slot_object, self.cfg.slot_ref_field
        cid = soql_str(customer_id)
        if action == "book":  # a replay of the same confirmed booking returns the same appointment, never "slot unavailable"
            prev = await self._query(f"SELECT Id, Subject, StartDateTime, EndDateTime FROM Event WHERE {ext} = '{soql_str(call_id)}' LIMIT 1")
            if prev:
                e = prev[0]
                return AppointmentInfo(e["Id"], _parse_dt(e["StartDateTime"]), _parse_dt(e["EndDateTime"]), e.get("Subject") or "")
        old_slot = None
        if action in ("cancel", "reschedule"):
            rows = await self._query(f"SELECT Id, {ref} FROM Event WHERE Id = '{soql_str(appointment_id or '')}' AND WhoId = '{cid}' LIMIT 1")
            if not rows:
                raise CrmNotFound("appointment not found for this customer")
            old_slot = rows[0].get(ref)
        if action == "cancel":
            await self._call("DELETE", f"/sobjects/Event/{seg(appointment_id)}")
            if old_slot:  # free the slot again, otherwise it stays booked forever
                await self._call("PATCH", f"/sobjects/{o}/{seg(old_slot)}", json={"Booked__c": False})
            return AppointmentInfo(appointment_id or "", datetime.now(timezone.utc), None, "", "cancelled")
        slots = await self._query(
            f"SELECT Id, Start__c, End__c, Service__c, Booked__c FROM {o} WHERE Id = '{soql_str(slot_id or '')}' LIMIT 1"
        )
        if not slots or (slots[0].get("Booked__c") and slots[0]["Id"] != old_slot):
            raise CrmNotFound("slot unavailable")
        sl = slots[0]
        start, end = _parse_dt(sl["Start__c"]), _parse_dt(sl["End__c"])
        # The slot id is a unique field on Event, so two callers cannot both book it: the second write fails with DUPLICATE_VALUE.
        body = {"WhoId": customer_id, "Subject": sl["Service__c"], "StartDateTime": start.strftime(SF_DT),
                "EndDateTime": end.strftime(SF_DT), ref: sl["Id"]}
        try:
            if action == "book":
                await self._call("PATCH", f"/sobjects/Event/{ext}/{seg(call_id)}", json=body)
                event_id = (await self._query(f"SELECT Id FROM Event WHERE {ext} = '{soql_str(call_id)}' LIMIT 1"))[0]["Id"]
            else:
                event_id = appointment_id or ""
                await self._call("PATCH", f"/sobjects/Event/{seg(event_id)}", json=body)
        except CrmError as e:
            if "DUPLICATE_VALUE" in str(e):
                raise CrmNotFound("slot unavailable") from None
            raise
        await self._call("PATCH", f"/sobjects/{o}/{seg(sl['Id'])}", json={"Booked__c": True})
        if old_slot and old_slot != sl["Id"]:
            await self._call("PATCH", f"/sobjects/{o}/{seg(old_slot)}", json={"Booked__c": False})
        return AppointmentInfo(event_id, start, end, sl["Service__c"])

    # ---------- used by the outbound sync (agent/sync/salesforce.py) ----------
    async def set_case_status(self, case_id: str, status: str) -> None:
        await self._call("PATCH", f"/sobjects/Case/{seg(case_id)}", json={"Status": status})

    async def upsert_event(self, contact_id: str | None, key: str, subject: str, start: datetime, end: datetime | None) -> str:
        """Create or update the Event keyed on `key` (Call_Id__c). Returns its Salesforce id."""
        ext = self.cfg.external_id_field
        body: dict[str, Any] = {"Subject": subject[:240], "StartDateTime": start.strftime(SF_DT), "EndDateTime": (end or start + timedelta(minutes=30)).strftime(SF_DT)}
        if contact_id:
            body["WhoId"] = contact_id
        await self._call("PATCH", f"/sobjects/Event/{ext}/{seg(key)}", json=body)
        rows = await self._query(f"SELECT Id FROM Event WHERE {ext} = '{soql_str(key)}' LIMIT 1")
        if not rows:
            raise CrmError("event upsert succeeded but record not found")
        return rows[0]["Id"]

    async def delete_event(self, key: str) -> None:
        rows = await self._query(f"SELECT Id FROM Event WHERE {self.cfg.external_id_field} = '{soql_str(key)}' LIMIT 1")
        if rows:  # already gone is fine: a cancel that is replayed must not fail
            await self._call("DELETE", f"/sobjects/Event/{rows[0]['Id']}")

    async def log_call(self, record: CallRecord) -> None:
        ext = self.cfg.external_id_field
        body = {
            "Subject": f"AI voice call ({record.direction}, {record.language}) - {record.outcome}",
            "Type": "Call", "CallType": "Outbound" if record.direction == "outbound" else "Inbound", "Status": "Completed",
            "CallDurationInSeconds": record.duration_s,
            "ActivityDate": record.started_at.date().isoformat(),
            "Description": f"{record.summary}\nIntent: {record.intent}\nHandoff: {record.handoff_reason}\n"
                           f"Sentiment: {record.sentiment}\nTools: {', '.join(record.tools_used)}"[:30000],
        }
        if record.customer_id:
            body["WhoId"] = record.customer_id
        await self._call("PATCH", f"/sobjects/Task/{ext}/{seg(record.call_id)}", json=body)

    async def aclose(self) -> None:
        await self._client.aclose()
