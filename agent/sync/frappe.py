"""Push our CRM events to Reckon CRM (Frappe CRM) through Frappe's standard REST API, using a dedicated integration user.

The target record is found by phone number: the first of Contact, CRM Lead, CRM Deal (configurable order) whose `mobile_no` ends with the
caller's last ten digits. Exactly one match is linked; two in the same doctype is treated as ambiguous and never guessed.
Field names and select values were read from the Frappe CRM doctype definitions (crm_call_log, crm_task); they have not been
tried against a running site.

  call.logged  -> CRM Call Log (name = call id, so a retry cannot add a second one), plus an FCRM Note with the summary on a Lead or Deal
  case.created -> CRM Task linked to the matched record
  case.status  -> CRM Task status
  case.note    -> a Comment on that Task
Appointments and customer edits are not sent: Field Visits are scheduled by reps inside Reckon CRM.
A retry after a lost response can, in rare cases, add a duplicate Task or Comment; both carry a marker and are looked up before they are created.
"""
from __future__ import annotations

import html
import json
from urllib.parse import quote
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from ..crm.base import CrmError
from .worker import Defer, Links, Local, Skip

CALL_STATUS = {"resolved": "Completed", "handoff": "Completed", "callback": "Completed", "completed": "Completed", "abandoned": "Canceled",
               "canceled": "Canceled", "no_answer": "No Answer", "wrong_number": "Failed"}
TASK_STATUS = {"New": "Todo", "Open": "In Progress", "Escalated": "In Progress", "Callback": "Todo", "Closed": "Done"}
NOTE_TARGETS = ("CRM Lead", "CRM Deal")


class FrappeError(CrmError):
    pass


class FrappeSink:
    name = "frappe"
    kinds = frozenset({"call.logged", "case.created", "case.status", "case.note"})

    def __init__(self, base_url: str, api_key: str, api_secret: str, *, company_number: str = "", tz: str = "Asia/Dhaka",
                 link_order: tuple[str, ...] = ("Contact", "CRM Lead", "CRM Deal"), client: httpx.AsyncClient | None = None, timeout_s: float = 8.0) -> None:
        self.company_number, self.tz, self.link_order = company_number, ZoneInfo(tz), tuple(link_order)
        self.http = client or httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_s, headers={"Authorization": f"token {api_key}:{api_secret}"})

    async def _req(self, method: str, path: str, ok=(200,), **kw) -> dict:
        try:
            r = await self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise FrappeError(f"frappe unreachable ({type(e).__name__})") from None
        if r.status_code == 404 and 404 in ok:
            return {}
        if r.status_code not in ok:
            raise FrappeError(f"frappe {method} {path.split('?')[0]} returned {r.status_code}")  # the body can hold customer text, so it is not copied
        return r.json() if r.content else {}

    async def _find(self, doctype: str, filters: list, fields=("name",), limit: int = 3) -> list[dict]:
        out = await self._req("GET", f"/api/resource/{doctype}", params={"filters": json.dumps(filters), "fields": json.dumps(list(fields)), "limit_page_length": limit})
        return out.get("data", [])

    async def _target(self, customer_id: str | None, links: Links, local: Local) -> tuple[str, str] | None:
        if not customer_id:
            return None
        known = await links.get(f"customer:{customer_id}")
        if known is not None:
            return tuple(known.split("|", 1)) if known else None  # type: ignore[return-value]
        cust = await local.customer(customer_id)
        if not cust:
            return None
        tail = "".join(c for c in cust["phone"] if c.isdigit())[-10:]
        for dt in self.link_order:
            rows = await self._find(dt, [["mobile_no", "like", f"%{tail}"]])
            if len(rows) > 1:
                await links.set(f"customer:{customer_id}", "")  # two records share the number: never guess
                return None
            if rows:
                await links.set(f"customer:{customer_id}", f"{dt}|{rows[0]['name']}")
                return dt, rows[0]["name"]
        return None  # no match is not remembered: the record may be added later

    async def _task(self, case_id: str, links: Links) -> str:
        link = await links.get(f"case:{case_id}")
        if link is None:
            raise Defer(f"case {case_id} has not reached Reckon CRM yet")
        if link == "":
            raise Skip(f"case {case_id} is not in Reckon CRM (no matching record)")
        return link

    def _local_time(self, iso: str) -> datetime:
        d = datetime.fromisoformat(iso)
        return d.astimezone(self.tz).replace(tzinfo=None) if d.tzinfo else d

    async def deliver(self, kind: str, p: dict, outbox_id: int, links: Links, local: Local) -> str | None:
        if kind == "call.logged":
            if not self.company_number:
                raise Skip("sync.frappe.company_number is not set (the Call Log needs the number the agent answers on)")
            if (await self._req("GET", f"/api/resource/CRM Call Log/{quote(str(p['call_id']), safe='')}", ok=(200, 404))).get("data"):
                return "call log already there"
            target = await self._target(p.get("customer_id"), links, local)
            start = self._local_time(p["started_at"])
            out = p.get("direction") == "outbound"
            body = {"id": p["call_id"], "type": "Outgoing" if out else "Incoming", "status": CALL_STATUS.get(str(p["outcome"]).lower().replace(" ", "_"), "Completed"),
                    "from": self.company_number if out else p["caller_phone"], "to": p["caller_phone"] if out else self.company_number,
                    "start_time": start.strftime("%Y-%m-%d %H:%M:%S"), "end_time": (start + timedelta(seconds=p["duration_s"])).strftime("%Y-%m-%d %H:%M:%S"),
                    "duration": p["duration_s"]}
            if target:
                body["reference_doctype"], body["reference_docname"] = target
                if p.get("summary") and target[0] in NOTE_TARGETS:
                    note = await self._req("POST", "/api/resource/FCRM Note", json={"title": "Voice agent call summary", "content": f"<p>{html.escape(p['summary'])}</p>",
                                                                                    "reference_doctype": target[0], "reference_docname": target[1]}, ok=(200, 201))
                    body["note"] = note["data"]["name"]
            await self._req("POST", "/api/resource/CRM Call Log", json=body, ok=(200, 201))
            return "call log created" + ("" if target else " (no matching record)")
        if kind == "case.created":
            target = await self._target(p["customer_id"], links, local)
            if not target:
                await links.set(f"case:{p['case_id']}", "")
                raise Skip("no matching Contact, Lead or Deal in Reckon CRM")
            marker = f"[voice-agent case {p['case_id']}]"
            same = await self._find("CRM Task", [["description", "like", f"%{marker}%"]])
            if same:
                name = str(same[0]["name"])
            else:
                made = await self._req("POST", "/api/resource/CRM Task", ok=(200, 201), json={
                    "title": f"[{p['number']}] {p['subject']}"[:140], "status": TASK_STATUS.get(p.get("status", "New"), "Todo"), "priority": "Medium",
                    "description": f"<p>{html.escape(p.get('description') or '')}</p><p>{marker}</p>", "reference_doctype": target[0], "reference_docname": target[1]})
                name = str(made["data"]["name"])
            await links.set(f"case:{p['case_id']}", name)
            return f"task {name}"
        if kind == "case.status":
            name = await self._task(p["case_id"], links)
            await self._req("PUT", f"/api/resource/CRM Task/{quote(name, safe='')}", json={"status": TASK_STATUS.get(p["status"], "In Progress"), "priority": "High" if p["status"] == "Escalated" else "Medium"})
            return p["status"]
        if kind == "case.note":
            name = await self._task(p["case_id"], links)
            marker = f"[voice-agent note {outbox_id}]"
            if await self._find("Comment", [["reference_doctype", "=", "CRM Task"], ["reference_name", "=", name], ["content", "like", f"%{marker}%"]]):
                return "comment already there"
            await self._req("POST", "/api/resource/Comment", ok=(200, 201), json={"comment_type": "Comment", "reference_doctype": "CRM Task", "reference_name": name,
                                                                                  "content": f"<p>{html.escape(p['note'])}</p><p>{marker}</p>"})
            return "comment added"
        raise Skip(f"unhandled {kind}")
