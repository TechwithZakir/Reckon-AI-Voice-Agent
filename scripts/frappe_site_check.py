"""Check a real Reckon CRM (Frappe) site against what the voice agent sync sends, before turning the sync on.

    set FRAPPE_BASE_URL=https://your-site  FRAPPE_API_KEY=...  FRAPPE_API_SECRET=...
    python scripts/frappe_site_check.py --phone 01711000101 --company-number +8802555500100            # read-only
    python scripts/frappe_site_check.py --phone 01711000101 --company-number +8802555500100 --write-test-records

Read-only: signs in as the integration user, confirms it can see the record types the sync uses, compares the sync's field names and select values with
the doctypes on YOUR site (customised sites differ from the Frappe CRM source this was written from), and shows which record a phone number would link to.
With --write-test-records it also sends one test call log, case, status change and note through the real sync code, delivers the call log twice to prove a
retry adds nothing, and then deletes everything it created (their names start SBXTEST-). It never edits or deletes anything it did not create.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.sync.frappe import CALL_STATUS, TASK_STATUS, FrappeSink  # noqa: E402
from agent.sync.worker import Skip  # noqa: E402

NEEDS = {  # the fields the sync sends or reads, per record type
    "CRM Call Log": ["id", "from", "to", "type", "status", "start_time", "end_time", "duration", "reference_doctype", "reference_docname", "note"],
    "CRM Task": ["title", "status", "priority", "description", "reference_doctype", "reference_docname"],
    "FCRM Note": ["title", "content", "reference_doctype", "reference_docname"],
    "Comment": ["comment_type", "reference_doctype", "reference_name", "content"],
}
SELECTS = {("CRM Call Log", "status"): set(CALL_STATUS.values()), ("CRM Call Log", "type"): {"Incoming", "Outgoing"},
           ("CRM Task", "status"): set(TASK_STATUS.values()), ("CRM Task", "priority"): {"Medium", "High"}}
LINKABLE = ("Contact", "CRM Lead", "CRM Deal")


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str]] = []

    def add(self, level: str, msg: str) -> None:
        self.rows.append((level, msg))
        print(f"{level:4} {msg}")

    @property
    def failed(self) -> bool:
        return any(lv == "FAIL" for lv, _ in self.rows)


class Mem:  # the sync worker's link store and customer lookup, kept in memory for this check
    def __init__(self, phone: str) -> None:
        self.links, self.phone = {}, phone

    async def get(self, entity): return self.links.get(entity)
    async def set(self, entity, ext): self.links[entity] = ext
    async def customer(self, cid): return {"id": cid, "name": "Check", "phone": self.phone, "email": None}
    async def case_customer_id(self, case_id): return "C-CHECK"


async def run(client: httpx.AsyncClient, phone: str, company_number: str, write: bool) -> Report:
    rep = Report()
    try:
        r = await client.get("/api/method/frappe.auth.get_logged_user")
        user = r.json().get("message") if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        user = None
    if not user or user == "Guest":
        rep.add("FAIL", "could not sign in with FRAPPE_API_KEY / FRAPPE_API_SECRET (or the site address is wrong); nothing else can be checked")
        return rep
    rep.add("PASS", f"signed in as {user}")

    for dt in (*NEEDS, *LINKABLE):
        r = await client.get(f"/api/resource/{dt}", params={"limit_page_length": 1, "fields": json.dumps(["name"])})
        rep.add("PASS" if r.status_code == 200 else "FAIL", f"{dt}: " + ("readable" if r.status_code == 200 else f"the integration user cannot read it (HTTP {r.status_code}): give it a role with access"))

    for dt, fields in NEEDS.items():
        r = await client.get("/api/method/frappe.desk.form.load.getdoctype", params={"doctype": dt})
        if r.status_code != 200:
            rep.add("WARN", f"{dt}: could not read its definition (HTTP {r.status_code}), field names not compared")
            continue
        defn = {f["fieldname"]: f for f in r.json()["docs"][0]["fields"]}
        missing = [f for f in fields if f not in defn]
        rep.add("PASS" if not missing else "FAIL", f"{dt}: every field the sync sends exists" if not missing else f"{dt}: missing fields {missing}: this site's {dt} differs from the Frappe CRM source")
        for (sdt, field), wanted in SELECTS.items():
            if sdt == dt and field in defn:
                have = set((defn[field].get("options") or "").split("\n"))
                gone = sorted(wanted - have)
                rep.add("PASS" if not gone else "FAIL", f"{dt}.{field}: allows the values the sync uses" if not gone else f"{dt}.{field}: does not allow {gone} (allows {sorted(have - {''})})")

    sink = FrappeSink("https://unused.example", "k", "s", company_number=company_number, client=client)
    mem = Mem(phone)
    target = await sink._target("C-CHECK", mem, mem)
    if target:
        rep.add("PASS", f"the number {phone} links to {target[0]} {target[1]}")
    elif await mem.get("customer:C-CHECK") == "":
        rep.add("WARN", f"the number {phone} matches more than one record: the sync would not link it (it never guesses)")
    else:
        rep.add("WARN", f"the number {phone} matches no Contact, Lead or Deal by mobile_no (the last ten digits): calls from it would be logged without a link, and its cases skipped")

    if not write:
        rep.add("INFO", "read-only run: add --write-test-records to also send and delete test records")
        return rep
    if not company_number:
        rep.add("FAIL", "--company-number is needed to test the call log")
        return rep
    run_id = "SBXTEST-" + uuid.uuid4().hex[:8]
    now = datetime.now(timezone.utc).isoformat()
    events = [("call.logged", {"call_id": run_id, "started_at": now, "duration_s": 42, "caller_phone": "+8801700000000" if not target else "+88" + phone.lstrip("+0"), "customer_id": "C-CHECK" if target else None,
                               "language": "bn", "outcome": "resolved", "summary": "voice agent site check", "direction": "inbound"}),
              ("case.created", {"case_id": run_id, "number": "CHECK", "customer_id": "C-CHECK", "subject": "Voice agent site check", "description": "created by frappe_site_check.py", "status": "New"}),
              ("case.status", {"case_id": run_id, "status": "Closed"}),
              ("case.note", {"case_id": run_id, "note": "check note"})]
    try:
        for i, (kind, payload) in enumerate(events, 1):
            try:
                note = await sink.deliver(kind, payload, i, mem, mem)
                rep.add("PASS", f"{kind}: {note}")
            except Skip as e:
                rep.add("WARN", f"{kind}: skipped ({e})")
            except Exception as e:  # noqa: BLE001
                rep.add("FAIL", f"{kind}: {type(e).__name__}: {str(e)[:200]}")
        again = await sink.deliver(*events[0], 1, mem, mem) if await client.get(f"/api/resource/CRM Call Log/{run_id}") else None
        n = len((await client.get("/api/resource/CRM Call Log", params={"filters": json.dumps([["name", "=", run_id]])})).json().get("data", []))
        rep.add("PASS" if n == 1 else "FAIL", f"delivering the call log twice left {n} record(s) ({again or 'not delivered'})")
    finally:
        task = await mem.get(f"case:{run_id}")
        todo = [("CRM Call Log", run_id)] + ([("CRM Task", task)] if task else [])
        if task:
            for c in (await client.get("/api/resource/Comment", params={"filters": json.dumps([["reference_doctype", "=", "CRM Task"], ["reference_name", "=", task]])})).json().get("data", []):
                todo.append(("Comment", c["name"]))
        link = (await client.get(f"/api/resource/CRM Call Log/{run_id}")).json().get("data", {})
        if link.get("note"):
            todo.append(("FCRM Note", link["note"]))
        for dt, name in todo:
            r = await client.delete(f"/api/resource/{dt}/{name}")
            rep.add("PASS" if r.status_code in (200, 202, 404) else "WARN", f"removed test {dt} {name}" if r.status_code in (200, 202, 404) else f"could not remove {dt} {name} (HTTP {r.status_code}): delete it by hand")
    return rep


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--phone", required=True, help="the phone number of a real Contact, Lead or Deal on the site, to see how a number is matched")
    ap.add_argument("--company-number", default="", help="the number the agent answers on (the call log needs it)")
    ap.add_argument("--write-test-records", action="store_true", help="also create and then delete test records")
    a = ap.parse_args()
    base = os.environ["FRAPPE_BASE_URL"].rstrip("/")
    print(f"site: {base}")
    async with httpx.AsyncClient(base_url=base, timeout=15, headers={"Authorization": f"token {os.environ['FRAPPE_API_KEY']}:{os.environ['FRAPPE_API_SECRET']}"}) as client:
        rep = await run(client, a.phone, a.company_number, a.write_test_records)
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
