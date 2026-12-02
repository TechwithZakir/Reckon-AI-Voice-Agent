"""Checks the Salesforce adapter against a SANDBOX org. Not part of the test suite and never run in CI.

    python scripts/salesforce_sandbox_check.py

Environment (the integration user from salesforce/, a connected app with the JWT bearer flow):
    SF_CLIENT_ID, SF_USERNAME, SF_PRIVATE_KEY or SF_PRIVATE_KEY_FILE
    SF_LOGIN_URL    must be a sandbox login: https://test.salesforce.com or https://<domain>--<name>.sandbox.my.salesforce.com
    SF_TEST_PHONE   the phone number of a TEST contact that exists in the sandbox (it will get a test case, event and call log)
    SF_TEST_SERVICE optional, default "consultation": needs two free Slot__c rows in the next 30 days for the booking checks

Every record it creates carries a call id starting "SBXTEST-" and is deleted at the end. It refuses to run against production.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.crm.base import CallRecord, CrmNotFound  # noqa: E402
from agent.crm.salesforce import SalesforceAdapter, SalesforceConfig  # noqa: E402


def is_sandbox(login_url: str) -> bool:
    host = urlparse(login_url).hostname or ""
    return host == "test.salesforce.com" or host.endswith(".sandbox.my.salesforce.com")


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def add(self, status: str, name: str, note: str = "") -> None:
        self.rows.append((status, name, note))
        print(f"{status:5} {name}" + (f"  ({note})" if note else ""))

    @property
    def failed(self) -> int:
        return sum(1 for s, _, _ in self.rows if s == "FAIL")


async def step(rep: Report, name: str, fn):
    try:
        note = await fn()
        rep.add("PASS", name, note or "")
    except AssertionError as e:
        rep.add("FAIL", name, str(e) or "assertion failed")
    except Exception as e:  # noqa: BLE001
        rep.add("FAIL", name, f"{type(e).__name__}: {str(e)[:160]}")


async def main() -> int:
    login = os.environ.get("SF_LOGIN_URL", "")
    if not is_sandbox(login):
        print(f"Refusing to run: SF_LOGIN_URL={login!r} is not a sandbox login.")
        return 2
    key = os.environ.get("SF_PRIVATE_KEY") or Path(os.environ["SF_PRIVATE_KEY_FILE"]).read_text()
    sf = SalesforceAdapter(SalesforceConfig(client_id=os.environ["SF_CLIENT_ID"], username=os.environ["SF_USERNAME"], private_key_pem=key,
                                            login_url=login, timeout_s=10))
    phone, service, run = os.environ["SF_TEST_PHONE"], os.environ.get("SF_TEST_SERVICE", "consultation"), "SBXTEST-" + uuid.uuid4().hex[:8]
    rep, created = Report(), {"Case": [], "Event": [], "Task": []}
    held_slots: list[str] = []
    ctx: dict = {}

    async def find():
        c = await sf.find_customer_by_phone(phone)
        assert c, "no unique contact for SF_TEST_PHONE"
        ctx["cust"] = c
        return f"{c.name}"

    async def unknown():
        assert await sf.find_customer_by_phone("+8809999999999") is None

    async def summary():
        s = await sf.get_customer_summary(ctx["cust"].id)
        assert s.customer.id == ctx["cust"].id

    async def case_idempotent():
        a = await sf.create_case(ctx["cust"].id, "Sandbox check", "created by salesforce_sandbox_check.py", f"{run}-case")
        b = await sf.create_case(ctx["cust"].id, "Sandbox check", "created by salesforce_sandbox_check.py", f"{run}-case")
        assert a.id == b.id, "a replay created a second case"
        created["Case"].append(a.id)
        ctx["case"] = a

    async def note_idempotent():
        await sf.add_case_note(ctx["case"].id, "sandbox note", f"{run}-note", ctx["cust"].id)
        await sf.add_case_note(ctx["case"].id, "sandbox note", f"{run}-note", ctx["cust"].id)
        rows = await sf._query(f"SELECT Id FROM CaseComment WHERE ParentId = '{ctx['case'].id}' AND CommentBody LIKE '[call:{run}-note]%'")
        assert len(rows) == 1, f"{len(rows)} notes after a replay"

    async def note_ownership():
        other = await sf._query(f"SELECT Id FROM Case WHERE ContactId != '{ctx['cust'].id}' AND ContactId != null LIMIT 1")
        if not other:
            return "skipped: no other contact's case in the sandbox"
        try:
            await sf.add_case_note(other[0]["Id"], "must be refused", f"{run}-x", ctx["cust"].id)
        except CrmNotFound:
            return
        raise AssertionError("wrote a note on another customer's case")

    async def slots():
        today = date.today()
        got = await sf.list_slots(service, today, today + timedelta(days=30))
        if len(got) < 2:
            ctx["slots"] = []
            return f"skipped booking checks: need 2 free {service} slots, found {len(got)}"
        ctx["slots"] = got

    async def booking():
        if not ctx.get("slots"):
            return "skipped"
        s1, s2 = ctx["slots"][:2]
        a = await sf.book_appointment(ctx["cust"].id, "book", f"{run}-book", slot_id=s1.id)
        created["Event"].append(a.id); held_slots.append(s1.id)
        b = await sf.book_appointment(ctx["cust"].id, "book", f"{run}-book", slot_id=s1.id)
        assert a.id == b.id, "a replay of the booking did not return the same appointment"
        assert s1.id not in [x.id for x in await sf.list_slots(service, date.today(), date.today() + timedelta(days=30))], "booked slot still offered"
        try:
            await sf.book_appointment(ctx["cust"].id, "book", f"{run}-book2", slot_id=s1.id)
            raise AssertionError("the same slot was booked twice")
        except CrmNotFound:
            pass
        m = await sf.book_appointment(ctx["cust"].id, "reschedule", f"{run}-move", slot_id=s2.id, appointment_id=a.id)
        held_slots.append(s2.id)
        assert m.id == a.id
        free = [x.id for x in await sf.list_slots(service, date.today(), date.today() + timedelta(days=30))]
        assert s1.id in free and s2.id not in free, "reschedule did not release the old slot and hold the new one"
        await sf.book_appointment(ctx["cust"].id, "cancel", f"{run}-cancel", appointment_id=a.id)
        created["Event"].remove(a.id)
        assert s2.id in [x.id for x in await sf.list_slots(service, date.today(), date.today() + timedelta(days=30))], "cancel did not free the slot"

    async def call_log():
        rec = CallRecord(f"{run}-log", datetime.now(timezone.utc), 42, phone, ctx["cust"].id, "bn", "resolved", summary="sandbox check")
        await sf.log_call(rec)
        await sf.log_call(rec)
        rows = await sf._query(f"SELECT Id FROM Task WHERE Call_Id__c = '{run}-log'")
        assert len(rows) == 1, f"{len(rows)} call logs after a replay"
        created["Task"].append(rows[0]["Id"])

    for name, fn in [("find customer by phone", find), ("unknown number gives none", unknown), ("customer summary", summary),
                     ("create case is idempotent on the call id", case_idempotent), ("case note is idempotent", note_idempotent),
                     ("note on another customer's case is refused", note_ownership), ("list free slots", slots),
                     ("book, replay, double-book, reschedule, cancel", booking), ("call log is idempotent", call_log)]:
        if name.startswith("find") or ctx.get("cust"):
            await step(rep, name, fn)
        else:
            rep.add("SKIP", name, "needs the customer lookup to pass first")

    # cleanup: everything this run created, and any slot it may have left booked
    for obj, ids in created.items():
        for i in ids:
            try:
                await sf._call("DELETE", f"/sobjects/{obj}/{i}")
            except Exception:  # noqa: BLE001
                print(f"cleanup: could not delete {obj} {i}; remove it by hand (call id starts {run})")
    for sid in held_slots:
        try:
            await sf._call("PATCH", f"/sobjects/{sf.cfg.slot_object}/{sid}", json={"Booked__c": False})
        except Exception:  # noqa: BLE001
            print(f"cleanup: could not free slot {sid}")
    await sf.aclose()
    print(f"\n{len(rep.rows) - rep.failed} ok, {rep.failed} failed")
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
