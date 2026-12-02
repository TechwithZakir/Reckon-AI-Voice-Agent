"""Tests added by the whole-project review, for code that had no test: the Postgres retry queue, the SIP transfer, the factories that read the
tenant config, the API entry point, Salesforce reads (including quote escaping), and the sign-in hardening."""
import importlib
from datetime import datetime, timezone

import httpx
import pytest
import yaml
from conftest import DSN, pg_schema

from agent.crm.base import CallRecord
from agent.crm.retry import MAX_ATTEMPTS, Item, PgRetryQueue, RetryingCrm, run_once
from agent.crm.salesforce import SalesforceAdapter, SalesforceConfig
from agent.handoff import build_transfer
from api.auth import AuthError, StaticAuth, parse_tokens


# ---------------------------------------------------------------- sign-in hardening
def test_an_empty_token_can_never_be_a_valid_login():
    with pytest.raises(ValueError):
        parse_tokens(":admin")  # a typo in API_TOKENS must not make "no token" mean admin
    with pytest.raises(ValueError):
        parse_tokens("good:admin,:viewer")
    assert parse_tokens("a:admin, b:viewer ,") == {"a": "admin", "b": "viewer"}


async def test_static_auth_refuses_a_blank_header_even_if_a_blank_token_was_somehow_configured():
    auth = StaticAuth({"": "admin", "ok": "viewer"})
    for blank in ("", "   "):
        with pytest.raises(AuthError):
            await auth.authenticate(blank.strip())
    assert (await auth.authenticate("ok")).role == "viewer"


async def test_metrics_scrape_with_a_non_ascii_header_is_a_401_not_a_server_error():
    from agent.ai.llm import StubLlm
    from agent.ai.sources import MemorySources
    from agent.crm.memory import MemoryAdapter
    from agent.dialer import DialPolicy, Dialer, FakeBackend
    from api.app import create_app
    crm = MemoryAdapter()
    app = create_app(crm=crm, data=MemorySources(), llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens={}, metrics_token="scrape")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/metrics", headers={"Authorization": "Bearer ক".encode("utf-8")})
        assert r.status_code == 401


# ---------------------------------------------------------------- Postgres retry queue (was untested)
@pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN")
async def test_pg_retry_queue_enqueues_once_claims_with_a_lease_and_backs_off_then_gives_up():
    async with pg_schema() as pool:
        q = PgRetryQueue(pool)
        await q.enqueue("log_call", "call-q1", {"x": 1})
        await q.enqueue("log_call", "call-q1", {"x": 1})  # the same call twice is one item
        got = await q.claim_due()
        assert len(got) == 1 and got[0].payload == {"x": 1} and got[0].attempts == 0
        assert await q.claim_due() == []  # leased: a second worker does not get it
        await q.failed(got[0], "boom " * 200)
        async with pool.guard() as con:
            row = await con.fetchrow("SELECT attempts, status, last_error, next_attempt_at > now() AS later FROM retry_queue")
        assert row["attempts"] == 1 and row["status"] == "pending" and row["later"] and len(row["last_error"]) <= 500
        item = Item(got[0].id, "log_call", "call-q1", {"x": 1}, MAX_ATTEMPTS - 1)
        await q.failed(item, "last straw")
        async with pool.guard() as con:
            assert await con.fetchval("SELECT status FROM retry_queue") == "dead"
        async with pool.guard() as con:
            await con.execute("UPDATE retry_queue SET status = 'pending', next_attempt_at = now()")
        (again,) = await q.claim_due()
        await q.done(again.id)
        async with pool.guard() as con:
            assert await con.fetchval("SELECT status FROM retry_queue") == "done"


@pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN")
async def test_a_crm_outage_is_survived_end_to_end_with_the_postgres_queue():
    from agent.crm.base import CrmError
    from agent.crm.builtin_pg import PgAdapter
    async with pg_schema() as pool:
        real = PgAdapter(pool)
        down = [True]

        class Flaky:
            def __getattr__(self, n): return getattr(real, n)

            async def log_call(self, rec):
                if down[0]:
                    raise CrmError("down")
                await real.log_call(rec)
        crm = RetryingCrm(Flaky(), PgRetryQueue(pool))
        rec = CallRecord("call-q2", datetime.now(timezone.utc), 30, "+8801711000101", "C-1001", "bn", "resolved", summary="s")
        await crm.log_call(rec)  # the call is over and the CRM is down: nothing is raised, the record is queued
        down[0] = False
        assert (await run_once(PgRetryQueue(pool), Flaky()))["done"] == 1
        async with pool.guard() as con:
            assert await con.fetchval("SELECT summary FROM calls WHERE call_id = 'call-q2'") == "s"


# ---------------------------------------------------------------- SIP transfer
async def test_transfer_sends_the_right_request_and_is_off_without_a_number():
    sent = []

    class Sip:
        async def transfer_sip_participant(self, req): sent.append(req)

    class Lk:
        sip = Sip()
    assert build_transfer(Lk(), "room1", "callee-1", "") is None  # no number: the agent promises a callback instead
    await build_transfer(Lk(), "room1", "callee-1", "tel:+8802555500200")()
    r = sent[0]
    assert (r.room_name, r.participant_identity, r.transfer_to, r.play_dialtone) == ("room1", "callee-1", "tel:+8802555500200", False)


# ---------------------------------------------------------------- factories that read the tenant config
def test_build_adapter_chooses_the_adapter_and_wraps_it_for_retries():
    from agent.crm import build_adapter
    from agent.crm.builtin_pg import PgAdapter
    from agent.crm.memory import MemoryAdapter
    assert isinstance(build_adapter({"adapter": "memory"}), MemoryAdapter)
    pg = build_adapter({"adapter": "builtin_pg"}, sync=True)
    assert isinstance(pg, PgAdapter) and pg.sync_events is True and build_adapter({"adapter": "builtin_pg"}).sync_events is False
    wrapped = build_adapter({"adapter": "builtin_pg", "retry_queue": True})
    assert isinstance(wrapped, RetryingCrm) and isinstance(wrapped.inner, PgAdapter)
    with pytest.raises(Exception):
        build_adapter({"adapter": "pigeon"})


def test_build_sinks_reads_the_sync_block_and_needs_credentials_only_for_enabled_sinks(monkeypatch):
    from agent.sync import build_sinks
    assert build_sinks({"sync": {"enabled": True}}) == []
    monkeypatch.setenv("FRAPPE_API_KEY", "k"); monkeypatch.setenv("FRAPPE_API_SECRET", "s")
    sinks = build_sinks({"sync": {"frappe": {"enabled": True, "base_url": "https://crm.example", "company_number": "+8802555500100", "link_order": ["Contact"]}}})
    assert [s.name for s in sinks] == ["frappe"] and sinks[0].link_order == ("Contact",)
    monkeypatch.delenv("FRAPPE_API_KEY")
    with pytest.raises(KeyError):  # an enabled sink with no credentials fails loudly at start, not at the first event
        build_sinks({"sync": {"frappe": {"enabled": True, "base_url": "https://crm.example"}}})


def test_the_api_entry_point_builds_with_the_shipped_config():
    api_main = importlib.import_module("api.main")
    paths = {r.path for r in api_main.app.routes}
    assert {"/healthz", "/api/ask", "/api/crm/orders", "/webhooks/livekit", "/metrics", "/api/ops/sync"} <= paths
    cfg = yaml.safe_load(open("config/demo-co.yaml", encoding="utf-8"))
    assert cfg["auth"]["mode"] == "static" and cfg["sync"]["enabled"] is False and cfg["crm"]["adapter"] == "memory"  # safe defaults: nothing external is on


# ---------------------------------------------------------------- Salesforce reads and quote escaping
async def test_salesforce_reads_escape_quotes_in_every_value_and_return_what_the_org_says():
    seen = []

    def org(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "t", "instance_url": "https://sf.test"})
        q = req.url.params["q"]
        seen.append(q)
        if "FROM Order" in q:
            return httpx.Response(200, json={"records": [{"OrderNumber": "50218", "Status": "Shipped", "EffectiveDate": "2026-11-20"}]})
        if "FROM Contact WHERE Id" in q and "SELECT Id, Name" in q:
            return httpx.Response(200, json={"records": [{"Id": "003A", "Name": "Rahim", "MobilePhone": "+8801711000101", "AccountId": "001A"}]})
        if "FROM Case" in q and "IsClosed" in q:
            return httpx.Response(200, json={"records": [{"Id": "500A", "CaseNumber": "00001", "Subject": "Late", "Status": "New"}]})
        return httpx.Response(200, json={"records": []})
    sf = SalesforceAdapter(SalesforceConfig("cid", "u@x.com", "KEY"), httpx.AsyncClient(transport=httpx.MockTransport(org)))
    sf._assertion = lambda: "jwt"
    evil = "003A' OR Name != '"
    s = await sf.get_customer_summary(evil)
    assert s.customer.name == "Rahim" and [k.number for k in s.open_cases] == ["00001"]
    o = await sf.get_order_or_case(evil, "50218' OR '1'='1")
    assert o.kind == "order" and o.status == "Shipped"
    for q in seen:  # every quote that came from the caller side is escaped, so none can close the string early
        assert "003A' OR" not in q and "'1'='1" not in q.replace("\\'", "")
    assert any("003A\\' OR Name != \\'" in q for q in seen)


# ---------------------------------------------------------------- outside-system paths
async def test_keys_with_slashes_cannot_change_which_record_a_salesforce_call_hits():
    paths = []

    def org(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "t", "instance_url": "https://sf.test"})
        paths.append(req.url.raw_path.decode())
        return httpx.Response(200, json={"records": [{"Id": "500A", "CaseNumber": "1", "Subject": "s", "Status": "New"}]}) if req.method == "GET" else httpx.Response(204)
    sf = SalesforceAdapter(SalesforceConfig("cid", "u@x.com", "KEY"), httpx.AsyncClient(transport=httpx.MockTransport(org)))
    sf._assertion = lambda: "jwt"
    await sf.create_case("003A", "x", "y", "../../Account/001A?x=1")
    patched = next(p for p in paths if "Call_Id__c" in p and "query" not in p)
    assert "/Account/" not in patched and "%2F" in patched.upper()


# ---------------------------------------------------------------- limits found by the review
async def test_a_caller_cannot_make_the_agent_text_the_account_holder_again_and_again():
    from agent.crm.memory import MemoryAdapter
    from agent.state_machine import CallSession
    from agent.tools.core import Tools
    sent = []

    async def sms(to, text): sent.append(to)
    t = Tools(MemoryAdapter(), CallSession(phone="01711000101"), sms)
    await t.identify_customer()
    results = [await t.send_otp() for _ in range(5)]
    assert [r["ok"] for r in results] == [True, True, True, False, False] and len(sent) == 3
    assert "human agent" in results[3]["error"]
    # a failed send does not use one up
    from agent.sms import SmsError

    async def down(to, text): raise SmsError("sms gateway returned 503")
    t2 = Tools(MemoryAdapter(), CallSession(phone="01711000101"), down)
    await t2.identify_customer()
    r = await t2.send_otp()
    assert r["ok"] is False and r["error"] == "crm_unavailable" and t2.s.otp_sends == 0


async def test_a_human_takeover_also_stops_knowledge_base_answers():
    from agent.crm.memory import MemoryAdapter
    from agent.state_machine import CallSession
    from agent.tools.core import Tools

    async def sms(*a): pass

    async def kb(q): return [{"id": "KB-1", "text": "x"}]
    s = CallSession(phone="x")
    t = Tools(MemoryAdapter(), s, sms, kb_search=kb)
    assert (await t.search_knowledge_base("hours"))["passages"]
    s.paused = True
    assert (await t.search_knowledge_base("hours"))["ok"] is False


# ---------------------------------------------------------------- constant-time tokens and the unreadable kill switch
async def test_static_tokens_are_matched_exactly_whatever_the_input_looks_like():
    auth = StaticAuth({"alpha-token-1": "admin", "alpha-token-2": "viewer"})
    assert (await auth.authenticate("alpha-token-1")).role == "admin" and (await auth.authenticate("alpha-token-2")).role == "viewer"
    for wrong in ("alpha-token-", "alpha-token-12", "ALPHA-TOKEN-1", "alpha-token-1 ", "ক", "a" * 5000):
        with pytest.raises(AuthError):
            await auth.authenticate(wrong)


async def test_an_unreadable_kill_switch_follows_the_setting():
    from agent.crm.base import CrmError
    from agent.flags import KILL_SWITCH, PgFlags, build_flags

    class Down:
        def guard(self): raise CrmError("db down")
    assert await PgFlags(Down()).is_on(KILL_SWITCH) is False  # default: carry on
    assert await PgFlags(Down(), if_unreadable=True).is_on(KILL_SWITCH) is True
    cfg = {"data": {"source": "postgres"}, "kill_switch": {"if_unreadable": "handoff"}}
    assert build_flags(cfg, pool=Down()).if_unreadable is True and build_flags({"data": {"source": "postgres"}}, pool=Down()).if_unreadable is False


# ---------------------------------------------------------------- whose orders a verified caller may hear about
async def test_order_scope_decides_between_the_whole_account_and_only_the_caller():
    seen = []

    def org(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "t", "instance_url": "https://sf.test"})
        seen.append(req.url.params["q"])
        return httpx.Response(200, json={"records": [{"OrderNumber": "50218", "Status": "Shipped", "EffectiveDate": "2026-11-20"}]})

    async def query_for(**cfg):
        sf = SalesforceAdapter(SalesforceConfig("cid", "u@x.com", "KEY", **cfg), httpx.AsyncClient(transport=httpx.MockTransport(org)))
        sf._assertion = lambda: "jwt"
        await sf.get_order_or_case("003A", "50218")
        return seen[-1]
    assert "Account.Id IN (SELECT AccountId FROM Contact WHERE Id = '003A')" in await query_for()  # default: unchanged
    q = await query_for(order_scope="contact")
    assert "BillToContactId = '003A'" in q and "Account.Id" not in q
    assert "Custom_Buyer__c = '003A'" in await query_for(order_scope="contact", order_contact_field="Custom_Buyer__c")
    with pytest.raises(ValueError):
        SalesforceConfig("cid", "u@x.com", "KEY", order_scope="everyone")
    with pytest.raises(ValueError):
        SalesforceConfig("cid", "u@x.com", "KEY", order_scope="contact", order_contact_field="X' OR Id != '")  # nothing but a field name reaches the query
