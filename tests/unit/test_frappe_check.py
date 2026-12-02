"""scripts/frappe_site_check.py against a fake Frappe site (no network)."""
import importlib.util
import json
import re
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("frappe_site_check", ROOT / "scripts" / "frappe_site_check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

OPTIONS = {("CRM Call Log", "status"): "Initiated\nRinging\nIn Progress\nCompleted\nFailed\nBusy\nNo Answer\nQueued\nCanceled", ("CRM Call Log", "type"): "Incoming\nOutgoing",
           ("CRM Task", "status"): "Backlog\nTodo\nIn Progress\nDone\nCanceled", ("CRM Task", "priority"): "Low\nMedium\nHigh"}


class Site:
    def __init__(self, leads=None, drop_field=None, user="integration@demo.co", no_read=()):
        self.docs = {dt: {} for dt in ("CRM Call Log", "CRM Task", "FCRM Note", "Comment", "Contact", "CRM Lead", "CRM Deal")}
        self.docs["CRM Lead"].update(leads or {})
        self.drop_field, self.user, self.no_read, self.n = drop_field, user, set(no_read), 0

    def definition(self, dt):
        fields = [{"fieldname": f, "options": OPTIONS.get((dt, f), "")} for f in check.NEEDS[dt]]
        if self.drop_field and self.drop_field[0] == dt:
            fields = [f for f in fields if f["fieldname"] != self.drop_field[1]]
        return {"docs": [{"fields": fields}]}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/api/method/frappe.auth.get_logged_user":
            return httpx.Response(200, json={"message": self.user})
        if path == "/api/method/frappe.desk.form.load.getdoctype":
            return httpx.Response(200, json=self.definition(req.url.params["doctype"]))
        m = re.match(r"/api/resource/([^/]+)(?:/(.+))?$", path)
        dt, name = m[1], m[2]
        if dt in self.no_read:
            return httpx.Response(403, json={})
        if req.method == "GET" and name is None:
            filters = json.loads(req.url.params.get("filters", "[]"))
            ok = lambda d: all((str(d.get(f[-3])) == f[-1]) if f[-2] == "=" else (f[-1].strip("%") in str(d.get(f[-3], ""))) for f in filters)
            return httpx.Response(200, json={"data": [{"name": d["name"]} for d in self.docs[dt].values() if ok(d)][:int(req.url.params.get("limit_page_length", 20))]})
        if req.method == "GET":
            d = self.docs[dt].get(name)
            return httpx.Response(200, json={"data": d}) if d else httpx.Response(404, json={})
        if req.method == "DELETE":
            self.docs[dt].pop(name, None)
            return httpx.Response(202, json={"message": "ok"})
        body = json.loads(req.content or b"{}")
        if req.method == "POST":
            self.n += 1
            nm = body.get("id") if dt == "CRM Call Log" else f"{dt[:2]}{self.n}"
            self.docs[dt][nm] = {"name": nm, **body}
            return httpx.Response(200, json={"data": self.docs[dt][nm]})
        self.docs[dt][name].update(body)
        return httpx.Response(200, json={"data": self.docs[dt][name]})


def client(site):
    return httpx.AsyncClient(base_url="https://crm.test", transport=httpx.MockTransport(site))


LEAD = {"L-1": {"name": "L-1", "mobile_no": "01711000101"}}


async def test_a_matching_site_passes_and_a_write_run_leaves_nothing_behind():
    site = Site(LEAD)
    async with client(site) as c:
        rep = await check.run(c, "01711000101", "+8802555500100", write=True)
    assert not rep.failed, rep.rows
    msgs = " | ".join(m for _, m in rep.rows)
    assert "signed in as integration@demo.co" in msgs and "links to CRM Lead L-1" in msgs and "left 1 record(s)" in msgs
    assert all(not docs for dt, docs in site.docs.items() if dt in ("CRM Call Log", "CRM Task", "FCRM Note", "Comment")), site.docs  # every test record was removed
    assert "L-1" in site.docs["CRM Lead"]  # and nothing that was not created by the check was touched


async def test_a_read_only_run_writes_nothing():
    site = Site(LEAD)
    posts = []
    inner = site.__call__

    def watch(req):
        if req.method != "GET":
            posts.append(req.method)
        return inner(req)
    async with httpx.AsyncClient(base_url="https://crm.test", transport=httpx.MockTransport(watch)) as c:
        rep = await check.run(c, "01711000101", "", write=False)
    assert not rep.failed and posts == [] and any("read-only run" in m for _, m in rep.rows)


async def test_a_customised_site_with_a_missing_field_or_a_missing_select_value_is_reported():
    async with client(Site(LEAD, drop_field=("CRM Task", "priority"))) as c:
        rep = await check.run(c, "01711000101", "", write=False)
    assert rep.failed and any("CRM Task: missing fields ['priority']" in m for lv, m in rep.rows if lv == "FAIL")
    site = Site(LEAD)
    site.definition = lambda dt, orig=site.definition: ({"docs": [{"fields": [{"fieldname": f["fieldname"], "options": ("Backlog\nTodo\nDone" if (dt, f["fieldname"]) == ("CRM Task", "status") else f["options"])} for f in orig(dt)["docs"][0]["fields"]]}]})
    async with client(site) as c:
        rep2 = await check.run(c, "01711000101", "", write=False)
    assert any("CRM Task.status: does not allow ['In Progress']" in m for lv, m in rep2.rows if lv == "FAIL")


async def test_a_user_without_access_a_guest_and_an_unmatched_or_doubled_number_are_each_explained():
    async with client(Site(LEAD, no_read={"CRM Call Log"})) as c:
        assert any("cannot read it (HTTP 403)" in m for lv, m in (await check.run(c, "01711000101", "", write=False)).rows if lv == "FAIL")
    async with client(Site(user="Guest")) as c:
        rep = await check.run(c, "01711000101", "", write=False)
    assert rep.failed and len(rep.rows) == 1 and "could not sign in" in rep.rows[0][1]
    async with client(Site({})) as c:
        assert any("matches no Contact, Lead or Deal" in m for lv, m in (await check.run(c, "01999999999", "", write=False)).rows if lv == "WARN")
    twin = {"L-1": {"name": "L-1", "mobile_no": "01711000101"}, "L-2": {"name": "L-2", "mobile_no": "+8801711000101"}}
    async with client(Site(twin)) as c:
        assert any("more than one record" in m for lv, m in (await check.run(c, "01711000101", "", write=False)).rows if lv == "WARN")
