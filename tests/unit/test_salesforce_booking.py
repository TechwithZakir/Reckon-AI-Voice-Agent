"""Salesforce appointment rules against a small stateful fake org (no network): replay, double booking, slot release."""
import json
import re
from pathlib import Path
from xml.etree import ElementTree as ET

import httpx
import pytest

from agent.crm.base import CrmNotFound
from agent.crm.salesforce import SalesforceAdapter, SalesforceConfig

ROOT = Path(__file__).resolve().parents[2]
ME, OTHER = "003ME", "003OTHER"
DUP = [{"errorCode": "DUPLICATE_VALUE", "message": "duplicate value found: Slot_Id__c"}]


class Org:
    """Event.Call_Id__c and Event.Slot_Id__c are unique, like the metadata in salesforce/ says."""

    def __init__(self):
        self.events: dict[str, dict] = {}
        self.slots = {
            "a0S1": {"Id": "a0S1", "Start__c": "2026-12-01T10:00:00.000+0000", "End__c": "2026-12-01T10:30:00.000+0000", "Service__c": "consultation", "Booked__c": False},
            "a0S2": {"Id": "a0S2", "Start__c": "2026-12-01T11:30:00.000+0000", "End__c": "2026-12-01T12:00:00.000+0000", "Service__c": "consultation", "Booked__c": False},
        }
        self.n = 0

    def _dup(self, body, skip=None):
        return any(e["Slot_Id__c"] == body["Slot_Id__c"] for k, e in self.events.items() if k != skip)

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path, m = req.url.path, req.method
        if path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "t", "instance_url": "https://sf.test"})
        body = json.loads(req.content) if req.content else {}
        if m == "GET" and path.endswith("/query"):
            return httpx.Response(200, json={"records": self.query(req.url.params["q"])})
        if m == "PATCH" and "/sobjects/Event/Call_Id__c/" in path:
            call = path.rsplit("/", 1)[1]
            existing = next((k for k, e in self.events.items() if e["Call_Id__c"] == call), None)
            if self._dup(body, skip=existing):
                return httpx.Response(400, json=DUP)
            if existing:
                self.events[existing].update(body)
                return httpx.Response(204)
            self.n += 1
            self.events[f"00U{self.n}"] = {"Id": f"00U{self.n}", "Call_Id__c": call, **body}
            return httpx.Response(201, json={"id": f"00U{self.n}"})
        if m == "PATCH" and re.search(r"/sobjects/Event/00U\d+$", path):
            eid = path.rsplit("/", 1)[1]
            if self._dup(body, skip=eid):
                return httpx.Response(400, json=DUP)
            self.events[eid].update(body)
            return httpx.Response(204)
        if m == "DELETE" and "/sobjects/Event/" in path:
            self.events.pop(path.rsplit("/", 1)[1], None)
            return httpx.Response(204)
        if m == "PATCH" and "/sobjects/Slot__c/" in path:
            self.slots[path.rsplit("/", 1)[1]].update(body)
            return httpx.Response(204)
        return httpx.Response(404)

    def query(self, q: str):
        if g := re.search(r"FROM Event WHERE Call_Id__c = '([^']+)'", q):
            return [e for e in self.events.values() if e["Call_Id__c"] == g[1]][:1]
        if g := re.search(r"FROM Event WHERE Id = '([^']*)' AND WhoId = '([^']*)'", q):
            e = self.events.get(g[1])
            return [e] if e and e["WhoId"] == g[2] else []
        if g := re.search(r"FROM Slot__c WHERE Id = '([^']*)'", q):
            return [self.slots[g[1]]] if g[1] in self.slots else []
        raise AssertionError("unexpected query: " + q)


def adapter(org):
    a = SalesforceAdapter(SalesforceConfig("cid", "u@x.com", "KEY"), httpx.AsyncClient(transport=httpx.MockTransport(org)))
    a._assertion = lambda: "jwt"
    return a


async def test_replaying_a_confirmed_booking_returns_the_same_appointment():
    org = Org(); a = adapter(org)
    first = await a.book_appointment(ME, "book", "call-1", slot_id="a0S1")
    again = await a.book_appointment(ME, "book", "call-1", slot_id="a0S1")  # the tool was retried after a timeout
    assert first.id == again.id and len(org.events) == 1 and org.slots["a0S1"]["Booked__c"] is True


async def test_two_callers_cannot_hold_the_same_slot():
    org = Org(); a = adapter(org)
    await a.book_appointment(ME, "book", "call-1", slot_id="a0S1")
    with pytest.raises(CrmNotFound):
        await a.book_appointment(OTHER, "book", "call-2", slot_id="a0S1")  # Booked__c says taken
    org.slots["a0S1"]["Booked__c"] = False  # a stale read: the flag lags behind, the unique Slot_Id__c must still stop it
    with pytest.raises(CrmNotFound):
        await a.book_appointment(OTHER, "book", "call-3", slot_id="a0S1")
    assert len(org.events) == 1


async def test_reschedule_moves_the_hold_and_cancel_releases_it():
    org = Org(); a = adapter(org)
    appt = await a.book_appointment(ME, "book", "call-1", slot_id="a0S1")
    moved = await a.book_appointment(ME, "reschedule", "call-2", slot_id="a0S2", appointment_id=appt.id)
    assert moved.id == appt.id and org.slots["a0S1"]["Booked__c"] is False and org.slots["a0S2"]["Booked__c"] is True
    assert org.events[appt.id]["Slot_Id__c"] == "a0S2"
    await a.book_appointment(ME, "cancel", "call-3", appointment_id=appt.id)
    assert org.events == {} and org.slots["a0S2"]["Booked__c"] is False


async def test_nobody_can_move_or_cancel_someone_elses_appointment():
    org = Org(); a = adapter(org)
    appt = await a.book_appointment(ME, "book", "call-1", slot_id="a0S1")
    for action in ("cancel", "reschedule"):
        with pytest.raises(CrmNotFound):
            await a.book_appointment(OTHER, action, "call-x", slot_id="a0S2", appointment_id=appt.id)
    assert appt.id in org.events and org.slots["a0S1"]["Booked__c"] is True


# ---------- the metadata the adapter depends on ----------
NS = {"m": "http://soap.sforce.com/2006/04/metadata"}
META = ROOT / "salesforce" / "force-app" / "main" / "default"
FLAGS = ("allowCreate", "allowRead", "allowEdit", "allowDelete", "modifyAllRecords", "viewAllRecords")


def test_metadata_files_are_well_formed_and_define_the_fields_the_adapter_uses():
    fields = {}
    for p in META.rglob("*.field-meta.xml"):
        f = ET.parse(p).getroot()
        fields[f"{p.parts[-3]}.{f.find('m:fullName', NS).text}"] = f
    for obj in ("Case", "Event", "Task"):
        f = fields[f"{obj}.Call_Id__c"]
        assert f.find("m:length", NS).text == "80" and f.find("m:unique", NS).text == "true" and f.find("m:externalId", NS).text == "true"
    assert fields["Event.Slot_Id__c"].find("m:unique", NS).text == "true"
    assert {"Slot__c.Start__c", "Slot__c.End__c", "Slot__c.Service__c", "Slot__c.Booked__c"} <= set(fields)
    ET.parse(META / "objects" / "Slot__c" / "Slot__c.object-meta.xml")


def test_integration_permission_set_is_least_privilege_and_covers_what_the_adapter_calls():
    ps = ET.parse(META / "permissionsets" / "Voice_Agent_Integration.permissionset-meta.xml").getroot()
    perms = {o.find("m:object", NS).text: {f: o.find(f"m:{f}", NS).text == "true" for f in FLAGS} for o in ps.findall("m:objectPermissions", NS)}
    assert perms["Contact"] == {"allowCreate": False, "allowRead": True, "allowEdit": False, "allowDelete": False, "modifyAllRecords": False, "viewAllRecords": False}
    assert perms["Case"]["allowCreate"] and perms["Case"]["allowEdit"] and not perms["Case"]["allowDelete"]  # the call-id upsert creates, then edits
    assert perms["CaseComment"]["allowCreate"] and perms["Task"]["allowEdit"] and perms["Slot__c"]["allowEdit"]
    assert perms["Event"]["allowDelete"]  # cancelling an appointment deletes the event the agent made
    assert [o for o, p in perms.items() if p["allowDelete"]] == ["Event"]  # nothing else may be deleted
    assert not [o for o, p in perms.items() if p["modifyAllRecords"] or p["viewAllRecords"]]
    assert [u.find("m:name", NS).text for u in ps.findall("m:userPermissions", NS)] == ["ApiEnabled"]  # no setup or admin permissions
    editable = {f.find("m:field", NS).text for f in ps.findall("m:fieldPermissions", NS) if f.find("m:editable", NS).text == "true"}
    assert editable == {"Case.Call_Id__c", "Event.Call_Id__c", "Event.Slot_Id__c", "Task.Call_Id__c", "Slot__c.Booked__c"}
    required = {"Slot__c.Start__c", "Slot__c.End__c", "Slot__c.Service__c"}  # Salesforce refuses permissions on required fields
    assert not required & {f.find("m:field", NS).text for f in ps.findall("m:fieldPermissions", NS)}
