"""Phase 5: kill switch, audit trail, metrics, OIDC. Runs on memory always and on Postgres when TEST_PG_DSN is set."""
import time
from datetime import datetime, time as dtime, timezone

import httpx
import jwt
import pytest
from conftest import DSN, pg_schema
from cryptography.hazmat.primitives.asymmetric import rsa

from agent import metrics
from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.crm.base import CallRecord, CrmError
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, FakeBackend
from agent.flags import KILL_SWITCH
from agent.state_machine import CallSession
from agent.tools.core import Tools
from api.app import create_app, parse_tokens
from api.auth import AuthError, OidcAuth

NOON = datetime(2026, 11, 25, 6, 0, tzinfo=timezone.utc)
H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = "v:viewer,qa:qa,sup:supervisor,adm:admin"


def app_for(data, **kw):
    crm = MemoryAdapter()
    d = Dialer(crm, FakeBackend(), DialPolicy(window=(dtime(0, 0), dtime(23, 59, 59))), clock=lambda: NOON)
    app = create_app(crm=crm, data=data, llm=StubLlm(), dialer=d, tokens=parse_tokens(TOKENS), **kw)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t"), d


@pytest.fixture(params=["memory", "postgres"])
async def api(request):
    if request.param == "memory":
        c, d = app_for(MemorySources(), metrics_token="scrape")
        yield c
        await c.aclose()
    elif not DSN:
        pytest.skip("set TEST_PG_DSN to run the Postgres variant")
    else:
        from agent.ai.sources_pg import PgSources
        from agent.flags import PgFlags
        async with pg_schema() as pool:
            c, d = app_for(PgSources(pool), flags=PgFlags(pool), metrics_token="scrape")
            yield c
            await c.aclose()


async def test_kill_switch_stops_ai_calls_but_not_human_calls_and_is_audited(api):
    start = lambda mode, to: api.post("/api/dialer/calls", json={"to": to, "from_number": "x", "mode": mode}, headers=H("sup"))
    assert (await api.get("/api/ops/kill-switch", headers=H("v"))).json()["on"] is False
    assert (await api.post("/api/ops/kill-switch", json={"on": True}, headers=H("sup"))).status_code == 403  # admin only
    on = (await api.post("/api/ops/kill-switch", json={"on": True}, headers=H("adm"))).json()
    assert on["on"] is True and on["updated_by"]
    refused = await start("ai", "01711000101")
    assert refused.status_code == 422 and refused.json()["detail"] == {"refused": "kill_switch_on"}
    assert (await start("human", "01811000214")).status_code == 201  # a person can still call
    await api.post("/api/ops/kill-switch", json={"on": False}, headers=H("adm"))
    assert (await start("ai", "01711000101")).status_code == 201
    actions = [a["action"] for a in (await api.get("/api/audit", headers=H("adm"))).json()]
    assert actions.count("killswitch.on") == 1 and actions.count("killswitch.off") == 1 and "dialer.refused" in actions


async def test_audit_trail_is_admin_only_masks_numbers_and_skips_notes(api):
    r = await api.post("/api/dialer/calls", json={"to": "01711000101", "from_number": "x", "mode": "ai"}, headers=H("sup"))
    cid = r.json()["id"]
    await api.post("/api/reviews/1040", json={"accuracy": 4, "tone": 3, "escalation": "ok", "comment": "private remark"}, headers=H("qa"))
    await api.post("/api/kb", json={"title": "T", "status": "Draft"}, headers=H("qa"))
    assert (await api.get("/api/audit", headers=H("qa"))).status_code == 403
    rows = (await api.get("/api/audit", headers=H("adm"))).json()
    assert {"dialer.start", "review.save", "kb.create"} <= {x["action"] for x in rows}
    text = str(rows)
    assert "01711000101" not in text and "8801711000101" not in text and "private remark" not in text  # no full number, no free text
    start = next(x for x in rows if x["action"] == "dialer.start")
    assert start["target"] == cid and start["detail"]["to"].startswith("+88017") and "••••" in start["detail"]["to"]
    assert [x["action"] for x in (await api.get("/api/audit?action=kb.", headers=H("adm"))).json()] == ["kb.create"]


async def test_metrics_need_their_own_token_and_show_the_last_day(api):
    assert (await api.get("/metrics")).status_code == 401
    assert (await api.get("/metrics", headers=H("adm"))).status_code == 401  # a user token is not the scrape token
    body = (await api.get("/metrics", headers=H("scrape"))).text
    assert "voice_kill_switch_on 0" in body and 'voice_http_requests_total{status="2xx"}' in body
    assert "# TYPE voice_http_request_seconds histogram" in body and "voice_handoff_ratio_24h" in body
    await api.post("/api/ops/kill-switch", json={"on": True}, headers=H("adm"))
    assert "voice_kill_switch_on 1" in (await api.get("/metrics", headers=H("scrape"))).text


async def test_metrics_are_off_without_a_token():
    c, _ = app_for(MemorySources())
    assert (await c.get("/metrics")).status_code == 404
    await c.aclose()


async def test_security_headers_and_no_cache_on_api_responses(api):
    r = await api.get("/api/calls", headers=H("v"))
    assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"


@pytest.mark.skipif(not DSN, reason="set TEST_PG_DSN")
async def test_postgres_summary_counts_call_stats_and_retry_queue():
    from agent.ai.sources_pg import PgSources
    from agent.crm.builtin_pg import PgAdapter
    from agent.crm.retry import PgRetryQueue
    async with pg_schema() as pool:
        adapter, now = PgAdapter(pool), datetime.now(timezone.utc)
        before = await PgSources(pool).ops_summary()  # the demo seed calls may fall inside the 24-hour window, so compare changes
        for i, (outcome, lat, tc, ce, sp) in enumerate([("handoff", [0.8, 1.2], 4, 1, {"stt": 2}), ("resolved", [0.6], 6, 0, {})]):
            await adapter.log_call(CallRecord(f"s{i}", now, 30, "+8801711000101", None, "bn", outcome,
                                              stats={"turn_latency_s": lat, "tool_calls": tc, "crm_errors": ce, "speech_errors": sp}))
        await PgRetryQueue(pool).enqueue("log_call", "k1", {"x": 1})
        s = await PgSources(pool).ops_summary()
        diff = lambda k: s["calls_24h"].get(k, 0) - before["calls_24h"].get(k, 0)
        assert diff("handoff") == 1 and diff("resolved") == 1 and s["total_calls"] == before["total_calls"] + 2
        assert s["tool_calls"] == 10 and s["crm_errors"] == 1 and s["speech_errors"] == {"stt": 2}
        assert s["first_audio_p95"] == pytest.approx(1.17, abs=0.05) and s["retry_queue"] == {"pending": 1}


async def test_pg_flags_roundtrip_and_fail_open():
    if not DSN:
        pytest.skip("set TEST_PG_DSN")
    from agent.flags import PgFlags
    async with pg_schema() as pool:
        f = PgFlags(pool)
        assert (await f.get(KILL_SWITCH))["on"] is False
        await f.set(KILL_SWITCH, True, "adm")
        assert await f.is_on(KILL_SWITCH) is True and (await f.get(KILL_SWITCH))["updated_by"] == "adm"

    class Down:
        def guard(self): raise CrmError("db down")
    assert await PgFlags(Down()).is_on(KILL_SWITCH) is False  # a database blip must not stop every call


# ---------- agent side ----------
async def test_handoff_transfers_and_a_failed_transfer_tells_the_caller_what_to_say():
    calls = []

    async def ok(): calls.append("transferred")

    async def bad(): raise RuntimeError("carrier refused")
    async def sms(*a): pass
    t = Tools(MemoryAdapter(), CallSession(phone="x"), sms, transfer=ok)
    assert (await t.handoff_to_human("caller_request"))["transfer"] is True and calls == ["transferred"]
    t2 = Tools(MemoryAdapter(), CallSession(phone="x"), sms, transfer=bad)
    r = await t2.handoff_to_human("caller_request")
    assert r["ok"] is True and r["transfer"] is False and "call them back" in r["say"] and t2.s.outcome == "handoff"


def test_call_stats_are_saved_with_the_call_log():
    s = CallSession(phone="x")
    s.turn_latency_s += [0.8123456, 1.4]
    s.speech_errors["tts"] = 1
    s.tools_used += ["identify_customer", "send_otp"]
    s.tool_failures = 1
    assert s.stats() == {"turn_latency_s": [0.812, 1.4], "tool_calls": 2, "crm_errors": 1, "speech_errors": {"tts": 1}, "intent_confidence": None,
                         "usage": {"llm_in": 0, "llm_out": 0, "tts_chars": 0, "stt_s": 0.0}, "csat": None}


def test_latency_tracker_adds_the_three_delays_per_turn():
    seen = []
    tr = metrics.LatencyTracker(seen.append)
    M = lambda type_, sid, **kw: type("M", (), {"type": type_, "speech_id": sid, **kw})()
    tr.feed(M("eou_metrics", "s1", end_of_utterance_delay=0.4))
    tr.feed(M("llm_metrics", "s1", ttft=0.35))
    assert seen == []  # still waiting for the speech piece
    tr.feed(M("tts_metrics", "s1", ttfb=0.15))
    assert seen == [pytest.approx(0.9)]
    tr.feed(M("stt_metrics", "s2"))  # other metric kinds are ignored
    tr.feed(M("llm_metrics", None, ttft=1))
    assert seen == [pytest.approx(0.9)]


def test_registry_renders_prometheus_text_and_escapes_labels():
    r = metrics.Registry()
    c, g, h = r.counter("t_total", "help", ("k",)), r.gauge("t_gauge", "help"), r.histogram("t_seconds", "help", buckets=(1.0, 2.0))
    c('a"b'); c('a"b'); g(3.5); h(0.5); h(1.5); h(9)
    out = r.render()
    assert 't_total{k="a\\"b"} 2' in out and "t_gauge 3.5" in out
    assert 't_seconds_bucket{le="1.0"} 1' in out and 't_seconds_bucket{le="2.0"} 2' in out and 't_seconds_bucket{le="+Inf"} 3' in out
    assert "t_seconds_sum 11" in out and "t_seconds_count 3" in out


# ---------- OIDC ----------
ISS, AUD, KID = "https://idp.test/", "voice-console", "k1"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwks(*pairs):
    import json
    return {"keys": [{**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(k.public_key())), "kid": kid, "alg": "RS256", "use": "sig"} for kid, k in pairs]}


def token(roles=("voice-admin",), key=KEY, kid=KID, **over):
    now = int(time.time())
    claims = {"iss": ISS, "aud": AUD, "sub": "u-1", "email": "farzana@demo.co", "iat": now, "exp": now + 600, "roles": list(roles), **over}
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256", headers={"kid": kid})


def oidc(keys=None, fetches=None):
    keys = keys if keys is not None else [(KID, KEY)]

    def handle(req):
        if fetches is not None:
            fetches.append(1)
        return httpx.Response(200, json=jwks(*keys))
    return OidcAuth(issuer=ISS, audience=AUD, jwks_url="https://idp.test/jwks", role_map={"voice-admin": "admin", "voice-qa": "qa", "voice-viewer": "viewer"},
                    http=httpx.AsyncClient(transport=httpx.MockTransport(handle)))


async def test_oidc_accepts_a_valid_token_and_takes_the_highest_mapped_role():
    p = await oidc().authenticate(token(roles=["voice-viewer", "voice-qa", "unrelated-group"]))
    assert p.role == "qa" and p.name == "farzana@demo.co"


@pytest.mark.parametrize("bad,why", [
    (lambda: token(exp=int(time.time()) - 3600), "expired"),
    (lambda: token(aud="someone-else"), "wrong audience"),
    (lambda: token(iss="https://evil.test/"), "wrong issuer"),
    (lambda: token(key=OTHER), "signed with a different key"),
    (lambda: token(sub=None), "no subject"),
    (lambda: "not.a.jwt", "garbage"),
    (lambda: jwt.encode({"iss": ISS, "aud": AUD, "sub": "x", "exp": int(time.time()) + 600, "roles": ["voice-admin"]}, "secret" * 8, algorithm="HS256", headers={"kid": KID}), "shared-secret algorithm"),
])
async def test_oidc_rejects_bad_tokens(bad, why):
    with pytest.raises(AuthError) as e:
        await oidc().authenticate(bad())
    assert e.value.status == 401, why


async def test_oidc_refuses_unsigned_tokens():
    import base64, json
    b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    forged = f'{b64({"alg": "none", "kid": KID})}.{b64({"iss": ISS, "aud": AUD, "sub": "x", "exp": int(time.time()) + 600, "roles": ["voice-admin"]})}.'
    with pytest.raises(AuthError) as e:
        await oidc().authenticate(forged)
    assert e.value.status == 401


async def test_oidc_user_without_a_mapped_role_gets_403_not_a_default():
    with pytest.raises(AuthError) as e:
        await oidc().authenticate(token(roles=["marketing"]))
    assert e.value.status == 403


async def test_oidc_refetches_keys_once_for_an_unknown_kid_but_not_on_every_bad_token():
    fetches = []
    a = oidc(fetches=fetches)
    await a.authenticate(token())
    assert len(fetches) == 1
    with pytest.raises(AuthError):
        await a.authenticate(token(kid="rotated"))  # unknown key id: one refetch is allowed if the last fetch is old
    with pytest.raises(AuthError):
        await a.authenticate(token(kid="rotated"))
    assert len(fetches) <= 2  # a flood of unknown key ids cannot hammer the identity provider


async def test_oidc_key_rotation_is_picked_up():
    keys = [(KID, KEY)]
    a = oidc(keys=keys)
    a.clock = lambda: 10_000  # pretend the first fetch is long ago
    await a.authenticate(token())
    keys.append(("k2", OTHER))
    a.clock = lambda: 20_000
    assert (await a.authenticate(token(key=OTHER, kid="k2"))).role == "admin"


async def test_api_uses_oidc_roles_and_rejects_the_old_static_tokens():
    c, _ = app_for(MemorySources(), auth=oidc())
    assert (await c.get("/api/calls", headers=H(token(roles=["voice-viewer"])))).status_code == 200
    assert (await c.post("/api/ops/kill-switch", json={"on": True}, headers=H(token(roles=["voice-qa"])))).status_code == 403
    assert (await c.post("/api/ops/kill-switch", json={"on": True}, headers=H(token(roles=["voice-admin"])))).status_code == 200
    assert (await c.get("/api/calls", headers=H("adm"))).status_code == 401  # API_TOKENS mean nothing in oidc mode
    assert (await c.get("/api/calls", headers=H(token(roles=["marketing"])))).status_code == 403
    rows = (await c.get("/api/audit", headers=H(token(roles=["voice-admin"])))).json()
    assert rows[0]["actor"] == "farzana@demo.co"  # the audit trail names the person, not a token prefix
    await c.aclose()
