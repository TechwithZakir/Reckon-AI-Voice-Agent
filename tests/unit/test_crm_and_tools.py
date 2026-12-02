import re
from datetime import datetime, timezone

import httpx
import pytest

from agent.crm.base import CallRecord, CrmAmbiguous, CrmAuthError, CrmNotFound, CrmTimeout, normalize_phone
from agent.crm.memory import MemoryAdapter
from agent.crm.reckon import ReckonAdapter, ReckonConfig
from agent.crm.salesforce import SalesforceAdapter, SalesforceConfig, soql_str
from agent.speech.text_normalizer_bn import normalize_bn
from agent.state_machine import CallSession
from agent.tools.core import Tools



def test_phone_normalize():
    for raw in ("01711000101", "+8801711000101", "008801711000101", "1711000101", "+880 1711-000101"):
        assert normalize_phone(raw) == "+8801711000101"


def test_soql_escape():
    assert soql_str("a' OR Name != '") == "a\\' OR Name != \\'"


def test_bn_normalizer():
    out = normalize_bn("৳1,500 due 2026-11-29 at 14:30")
    assert "টাকা" in out and "নভেম্বর" in out and "১৫০০" in out and "*" not in out


# ---------- Salesforce (mock transport) ----------
class SFServer:
    def __init__(self):
        self.log = []
        self.token_calls = 0
        self.expire_once = False
        self.cases = {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        self.log.append((req.method, req.url.path, req.url.params.get("q")))
        if url.endswith("/services/oauth2/token"):
            self.token_calls += 1
            return httpx.Response(200, json={"access_token": f"tok{self.token_calls}", "instance_url": "https://x.my.salesforce.com"})
        if self.expire_once and req.headers["authorization"] == "Bearer tok1":
            self.expire_once = False
            return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}])
        path, q = req.url.path, req.url.params.get("q", "")
        if path.endswith("/search"):
            return httpx.Response(200, json={"searchRecords": [{"Id": "003A", "Name": "Rahim Uddin", "MobilePhone": "01711000101", "AccountId": "001A"}]})
        if path.endswith("/query"):
            if "FROM Case WHERE Call_Id__c" in q:
                return httpx.Response(200, json={"records": [{"Id": "500A", "CaseNumber": "00001", "Subject": "Billing", "Status": "New"}]})
            if "FROM Case WHERE Id" in q:
                return httpx.Response(200, json={"records": [{"Id": "500A"}] if "003A" in q else []})
            if "FROM CaseComment" in q:
                return httpx.Response(200, json={"records": []})
            return httpx.Response(200, json={"records": []})
        if req.method == "PATCH" and "/sobjects/Case/Call_Id__c/" in path:
            return httpx.Response(204)
        if req.method == "POST" and path.endswith("/sobjects/CaseComment"):
            return httpx.Response(201, json={"id": "00a"})
        if req.method == "PATCH" and "/sobjects/Task/Call_Id__c/" in path:
            return httpx.Response(201, json={"id": "00T"})
        return httpx.Response(404)


def sf(server: SFServer) -> SalesforceAdapter:
    a = SalesforceAdapter(SalesforceConfig("cid", "u@x.com", "KEY"), httpx.AsyncClient(transport=httpx.MockTransport(server)))
    a._assertion = lambda: "jwt"  # RS256 signing is exercised separately with a real key (see test below)
    return a


async def test_sf_find_customer_and_ambiguity():
    s = SFServer()
    c = await sf(s).find_customer_by_phone("+8801711000101")
    assert c and c.id == "003A" and s.token_calls == 1
    s2 = SFServer()
    a = sf(s2)
    orig = s2.__call__
    def two(req):
        if req.url.path.endswith("/search"):
            return httpx.Response(200, json={"searchRecords": [{"Id": "1"}, {"Id": "2"}]})
        return orig(req)
    a._client = httpx.AsyncClient(transport=httpx.MockTransport(two))
    with pytest.raises(CrmAmbiguous):
        await a.find_customer_by_phone("01711000101")


async def test_sf_token_refresh_on_401():
    s = SFServer(); s.expire_once = True
    a = sf(s)
    assert await a.find_customer_by_phone("01711000101")
    assert s.token_calls == 2


async def test_sf_create_case_is_keyed_on_call_id_and_replay_safe():
    s = SFServer()
    a = sf(s)
    k1 = await a.create_case("003A", "Billing", "x", "call-1")
    k2 = await a.create_case("003A", "Billing", "x", "call-1")
    assert k1.id == k2.id == "500A"
    puts = [l for l in s.log if l[0] == "PATCH" and "Call_Id__c/call-1" in l[1]]
    assert len(puts) == 2  # same external-id URL both times: Salesforce upserts, no duplicate record


async def test_sf_note_ownership_enforced():
    s = SFServer()
    a = sf(s)
    await a.add_case_note("500A", "hello", "call-1", "003A")
    with pytest.raises(CrmNotFound):
        await a.add_case_note("500A", "hello", "call-1", "003OTHER")


async def test_sf_log_call_upserts_task():
    s = SFServer()
    await sf(s).log_call(CallRecord("call-9", datetime.now(timezone.utc), 61, "+8801711000101", "003A", "bn-BD", "resolved"))
    assert any("/sobjects/Task/Call_Id__c/call-9" in l[1] for l in s.log)


async def test_sf_auth_failure_maps():
    def deny(req):
        return httpx.Response(400, json={"error": "invalid_grant"})
    a = SalesforceAdapter(SalesforceConfig("c", "u", "k"), httpx.AsyncClient(transport=httpx.MockTransport(deny)))
    a._assertion = lambda: "jwt"
    with pytest.raises(CrmAuthError):
        await a.find_customer_by_phone("01711000101")


def test_sf_real_rs256_assertion():
    jwt = pytest.importorskip("jwt")
    rsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.rsa")
    from cryptography.hazmat.primitives import serialization
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    tok = SalesforceAdapter(SalesforceConfig("cid", "u@x.com", pem))._assertion()
    claims = jwt.decode(tok, key.public_key(), algorithms=["RS256"], audience="https://login.salesforce.com")
    assert claims["iss"] == "cid" and claims["sub"] == "u@x.com"


# ---------- Reckon (mock transport) ----------
def reckon(handler) -> ReckonAdapter:
    return ReckonAdapter(ReckonConfig("https://crm.test", "tok"), httpx.AsyncClient(base_url="https://crm.test", transport=httpx.MockTransport(handler)))


async def test_reckon_find_create_and_idempotency_header():
    seen = {}
    def h(req):
        if req.url.path == "/customers":
            assert req.url.params["phone"] == "+8801711000101"
            return httpx.Response(200, json={"items": [{"id": 7, "name": "Rahim", "phone": "+8801711000101"}]})
        if req.url.path == "/cases":
            seen["key"] = req.headers["idempotency-key"]
            return httpx.Response(201, json={"id": 9, "number": "K9", "subject": "Billing", "status": "New"})
        return httpx.Response(404)
    a = reckon(h)
    c = await a.find_customer_by_phone("01711000101")
    assert c.id == "7"
    k = await a.create_case("7", "Billing", "x", "call-5")
    assert k.number == "K9" and seen["key"] == "call-5"


async def test_reckon_lookup_404_is_none_and_retry_then_timeout():
    a = reckon(lambda r: httpx.Response(404))
    assert await a.get_order_or_case("7", "1") is None
    calls = {"n": 0}
    def boom(req):
        calls["n"] += 1
        raise httpx.ConnectTimeout("t")
    with pytest.raises(CrmTimeout):
        await reckon(boom).find_customer_by_phone("01711000101")
    assert calls["n"] == 2  # one retry


async def test_reckon_custom_paths():
    def h(req):
        assert req.url.path == "/v2/contacts"
        return httpx.Response(200, json={"items": []})
    a = ReckonAdapter(ReckonConfig("https://crm.test", "t", paths={"customers": "/v2/contacts"}),
                      httpx.AsyncClient(base_url="https://crm.test", transport=httpx.MockTransport(h)))
    assert await a.find_customer_by_phone("01711000101") is None


# ---------- Tools + gating (memory adapter) ----------
async def make_tools():
    sent = []
    async def sms(to, text): sent.append(text)
    s = CallSession(phone="01711000101")
    return Tools(MemoryAdapter(), s, sms), s, sent


async def test_gate_blocks_before_verification():
    t, s, _ = await make_tools()
    assert (await t.get_customer_summary())["ok"] is False
    await t.identify_customer()
    r = await t.get_customer_summary()
    assert r["ok"] is False and "not verified" in r["error"]


async def test_otp_flow_and_lockout():
    t, s, sent = await make_tools()
    assert (await t.identify_customer())["first_name"] == "Rahim"
    await t.send_otp()
    bad = await t.verify_otp("000000" if not sent[0].endswith("000000") else "111111")
    assert bad["verified"] is False and s.failed_verifications == 1
    for _ in range(2):
        await t.verify_otp("999999x")
    assert s.should_escalate() == "verification_failed"
    code = re.search(r"\d{6}", sent[0]).group()
    locked = await t.verify_otp(code)  # after three failures even the right code is refused: no more guesses
    assert locked["ok"] is False and not s.verified


async def verified():
    t, s, sent = await make_tools()
    await t.identify_customer(); await t.send_otp()
    await t.verify_otp(re.search(r"\d{6}", sent[0]).group())
    return t, s


async def test_write_needs_confirmation_and_is_idempotent():
    t, s = await verified()
    assert (await t.create_case("Billing", "x", confirmed=False))["ok"] is False
    a = await t.create_case("Billing", "x", confirmed=True)
    b = await t.create_case("Billing", "x", confirmed=True)
    assert a["case_number"] == b["case_number"]


async def test_note_only_on_own_open_cases():
    t, s = await verified()
    assert (await t.add_case_note("00003341", "hi", True))["ok"] is True
    assert (await t.add_case_note("99999999", "hi", True))["error"] == "not_found"


async def test_write_limit():
    t, s = await verified()
    s.esc.max_writes_per_call = 1
    await t.create_case("A", "x", True)
    assert (await t.add_case_note("00003341", "n", True))["ok"] is False


async def test_booking_flow():
    t, s = await verified()
    slots = (await t.list_available_slots("consultation", "2026-11-29", "2026-11-30"))["slots"]
    assert slots
    r = await t.book_or_reschedule_appointment("book", True, slot_id=slots[0]["slot_id"])
    assert r["ok"] and r["status"] == "booked"


async def test_crm_failure_counts_toward_escalation():
    class Down(MemoryAdapter):
        async def find_customer_by_phone(self, phone): raise CrmTimeout("x")
    async def sms(*a): pass
    s = CallSession(phone="01711000101"); t = Tools(Down(), s, sms)
    r = await t.identify_customer()
    assert r["ok"] is False and r["error"] == "crm_unavailable"
    await t.identify_customer()
    assert s.should_escalate() == "tool_failures"


def test_escalation_keywords_and_sentiment():
    s = CallSession(phone="x")
    assert s.should_escalate("I will sue you") == "legal_or_safety"
    s.sentiment = -0.8
    assert s.should_escalate() == "negative_sentiment"
