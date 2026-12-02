import logging

import httpx
import pytest

from agent.crm.memory import MemoryAdapter
from agent.sms import HttpSms, SmsError, StubSms, build_sms, mask
from agent.state_machine import CallSession
from agent.tools.core import Tools

CODE_TEXT = "Your verification code is 482915"
CFG = {"url": "https://gw.test/send", "to_field": "msisdn", "text_field": "body", "extra": {"sender_id": "DemoCo"}}


def gateway(status=200, seen=None):
    def handle(req: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(req)
        return httpx.Response(status, json={"error": CODE_TEXT} if status >= 300 else {"ok": True})
    return httpx.MockTransport(handle)


async def test_http_sms_sends_the_configured_fields_with_the_token():
    seen = []
    await HttpSms(CFG, token="s3cret", transport=gateway(seen=seen))("+8801711000101", CODE_TEXT)
    import json
    req = seen[0]
    assert json.loads(req.content) == {"sender_id": "DemoCo", "msisdn": "+8801711000101", "body": CODE_TEXT}
    assert req.headers["authorization"] == "Bearer s3cret"


async def test_form_body_and_custom_token_header():
    seen = []
    await HttpSms({**CFG, "body": "form", "token_header": "X-Api-Key", "token_scheme": ""}, token="k", transport=gateway(seen=seen))("+880171", "hi")
    assert b"msisdn=%2B880171" in seen[0].content and seen[0].headers["x-api-key"] == "k"


async def test_failures_never_leak_the_text_or_token(caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(SmsError) as e:
        await HttpSms(CFG, token="s3cret", transport=gateway(status=500))("+8801711000101", CODE_TEXT)
    assert "500" in str(e.value) and "482915" not in str(e.value) and "s3cret" not in str(e.value)

    def boom(req): raise httpx.ConnectTimeout("timed out", request=req)
    with pytest.raises(SmsError) as e2:
        await HttpSms(CFG, token="s3cret", transport=httpx.MockTransport(boom))("+8801711000101", CODE_TEXT)
    assert "482915" not in str(e2.value) and e2.value.__cause__ is None
    assert "482915" not in caplog.text and "s3cret" not in caplog.text and "01711000101" not in caplog.text


async def test_stub_keeps_messages_but_logs_no_text(caplog):
    caplog.set_level(logging.INFO)
    s = StubSms()
    await s("+8801711000101", CODE_TEXT)
    assert s.sent == [("+8801711000101", CODE_TEXT)] and "482915" not in caplog.text and mask("+8801711000101") in caplog.text


def test_build_from_config():
    assert isinstance(build_sms({}), StubSms)
    assert isinstance(build_sms({"adapter": "http", "http": CFG}), HttpSms)
    with pytest.raises(SmsError):
        build_sms({"adapter": "pigeon"})


async def test_a_failed_otp_send_is_a_failed_tool_not_a_crashed_call():
    async def down(to, text): raise SmsError("sms gateway returned 503")
    s = CallSession(phone="01711000101")
    t = Tools(MemoryAdapter(), s, down)
    await t.identify_customer()
    r = await t.send_otp()
    assert r["ok"] is False and r["error"] == "crm_unavailable" and s.tool_failures == 1 and not s.otp_sent
