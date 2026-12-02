"""Call recording (storage, playback links, retention), what a call costs, and the satisfaction rating. Memory always; Postgres where it matters and TEST_PG_DSN is set."""
import json
import re
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from conftest import DSN, pg_schema

from agent.ai.analytics import build_extras
from agent.ai.cost import call_cost, has_prices
from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.appsettings import DEFAULTS, SettingsInvalid, merge, prompt_extras, validate
from agent.appstore import MemoryAppStore
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, FakeBackend
from agent.integrations import Integrations, SecretBox
from agent.metrics import add_usage
from agent.recording import RecordingStore, S3Config, note_recording, presign_get, purge_recordings, recording_key, signed_headers, start_egress
from agent.state_machine import CallSession
from agent.tools.core import Tools
from api.app import create_app, parse_tokens

H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = "v:viewer,qa:qa,sup:supervisor,adm:admin"
BASE = validate(DEFAULTS)
AWS = S3Config(bucket="examplebucket", region="us-east-1", access_key="AKIAIOSFODNN7EXAMPLE", secret="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
WHEN = datetime(2013, 5, 24, 0, 0, 0, tzinfo=timezone.utc)


# ---------- signing ----------
def test_the_signature_matches_amazons_published_example():
    url = presign_get(AWS, "test.txt", expires=86400, now=WHEN)
    assert url.endswith("aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404")
    q = parse_qs(urlparse(url).query)
    assert q["X-Amz-Expires"] == ["86400"] and q["X-Amz-SignedHeaders"] == ["host"] and q["X-Amz-Credential"][0].startswith("AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/")


def test_custom_endpoints_use_path_style_and_the_link_never_contains_the_secret():
    r2 = S3Config("calls", "auto", "AK", "TOPSECRET", "https://acct.r2.cloudflarestorage.com/")
    url = presign_get(r2, "recordings/out 1.ogg", now=WHEN)
    assert url.startswith("https://acct.r2.cloudflarestorage.com/calls/recordings/out%201.ogg?") and "TOPSECRET" not in url
    assert presign_get(S3Config("b", "ap-southeast-1", "AK", "S"), "k.ogg", now=WHEN).startswith("https://b.s3.ap-southeast-1.amazonaws.com/k.ogg?")


def test_a_link_expires_when_asked_and_differs_for_each_object():
    a, b = presign_get(AWS, "a.ogg", now=WHEN), presign_get(AWS, "b.ogg", now=WHEN)
    assert a != b and "X-Amz-Expires=900" in a
    assert presign_get(AWS, "a.ogg", expires=60, now=WHEN) != a


def test_header_signed_requests_carry_a_credential_scope_and_the_payload_hash():
    url, h = signed_headers(AWS, "PUT", "x.ogg", b"data", now=WHEN)
    assert url == "https://examplebucket.s3.amazonaws.com/x.ogg" and h["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request")
    assert h["x-amz-content-sha256"] == "3a6eb0790f39ac87c94f3856b2dd2c5d110e6811602261a9a923d3bb23adc8b7"
    assert "wJalr" not in str(h)


def test_the_bucket_settings_come_from_the_environment_only_when_complete():
    env = {"RECORDING_S3_BUCKET": "b", "RECORDING_S3_REGION": "r", "RECORDING_S3_ACCESS_KEY": "a", "RECORDING_S3_SECRET": "s"}
    assert S3Config.from_env(env).endpoint == "" and S3Config.from_env({**env, "RECORDING_S3_ENDPOINT": "https://x/"}).endpoint == "https://x"
    assert S3Config.from_env({**env, "RECORDING_S3_SECRET": ""}) is None and S3Config.from_env({}) is None


# ---------- storage ----------
def mock_store(handler):
    return RecordingStore(AWS, httpx.AsyncClient(transport=httpx.MockTransport(handler)), clock=lambda: WHEN)


async def test_the_storage_check_writes_reads_back_through_a_signed_link_and_deletes():
    seen = []

    def h(req):
        seen.append((req.method, str(req.url)))
        return httpx.Response(200 if req.method in ("PUT", "GET") else 204)
    ok, msg = await mock_store(h).check()
    assert ok and "signed link" in msg and [m for m, _ in seen] == ["PUT", "GET", "DELETE"]
    assert "X-Amz-Signature" in seen[1][1] and "connection-test/" in seen[0][1]


@pytest.mark.parametrize("status,word", [(403, "refused these keys"), (404, "bucket name"), (500, "500")])
async def test_a_storage_refusal_is_explained(status, word):
    ok, msg = await mock_store(lambda r: httpx.Response(status)).check()
    assert not ok and word in msg


async def test_an_unreachable_storage_is_a_sentence():
    def boom(req):
        raise httpx.ConnectError("down")
    ok, msg = await mock_store(boom).check()
    assert not ok and "Could not reach" in msg


async def test_the_integrations_page_lists_the_storage_fields_and_tests_them():
    i = Integrations(MemoryAppStore(), SecretBox(key=__import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key()), environ={})
    g = next(x for x in await i.status() if x["id"] == "recording")
    assert [f["name"] for f in g["fields"]] == ["RECORDING_STORAGE", "RECORDING_S3_BUCKET", "RECORDING_S3_REGION", "RECORDING_S3_ENDPOINT", "RECORDING_S3_ACCESS_KEY", "RECORDING_S3_SECRET", "RECORDING_LOCAL_DIR"] and not g["ready"]
    assert [f["secret"] for f in g["fields"]] == [False, False, False, False, True, True, False]
    ok, msg = await i.test("recording")
    assert not ok and "Not set yet" in msg
    for k, v in (("RECORDING_S3_BUCKET", "b"), ("RECORDING_S3_REGION", "r"), ("RECORDING_S3_ACCESS_KEY", "a"), ("RECORDING_S3_SECRET", "s")):
        await i.set(k, v, "adm")
    assert next(x for x in await i.status() if x["id"] == "recording")["ready"]  # the endpoint is optional
    ok, msg = await i.test("recording", httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200 if r.method in ("PUT", "GET") else 204))))
    assert ok


# ---------- starting a recording ----------
async def test_the_egress_request_records_audio_only_as_ogg_into_the_bucket_under_the_call_id():
    seen = {}

    class Egress:
        async def start_room_composite_egress(self, req):
            seen["req"] = req
            return SimpleNamespace(egress_id="EG_1")
    egress_id = await start_egress(SimpleNamespace(egress=Egress()), "room-9", "call-9", S3Config("b", "r", "AK", "SK", "https://minio.example.com"))
    req = seen["req"]
    out = req.file_outputs[0]
    assert egress_id == "EG_1" and req.room_name == "room-9" and req.audio_only is True and out.filepath == "recordings/call-9.ogg"
    assert out.s3.bucket == "b" and out.s3.endpoint == "https://minio.example.com" and out.s3.force_path_style is True and out.s3.access_key == "AK"
    assert recording_key("call-9") == "recordings/call-9.ogg"


# ---------- retention ----------
async def test_old_recordings_are_deleted_from_the_bucket_and_the_table_and_a_failed_delete_is_retried_next_time():
    if not DSN:
        pytest.skip("set TEST_PG_DSN")
    async with pg_schema() as pool:
        async with pool.guard() as con:
            await con.execute("INSERT INTO call_recordings (call_id, object_key, started_at) VALUES ('old1', 'recordings/old1.ogg', now() - interval '200 days'), ('old2', 'recordings/old2.ogg', now() - interval '200 days'), ('new1', 'recordings/new1.ogg', now())")
        deleted = []

        def h(req):
            if req.url.path.endswith("old2.ogg"):
                return httpx.Response(500)
            deleted.append(req.url.path)
            return httpx.Response(204)
        store = mock_store(h)
        assert (await purge_recordings(pool, store, 90, dry_run=True)) == {"recordings_would_delete": 2, "older_than_days": 90}
        assert deleted == []
        r = await purge_recordings(pool, store, 90)
        assert r["recordings_deleted"] == 1 and deleted == ["/recordings/old1.ogg"]
        async with pool.guard() as con:
            left = sorted(x["call_id"] for x in await con.fetch("SELECT call_id FROM call_recordings"))
            audited = await con.fetchval("SELECT count(*) FROM audit_log WHERE action = 'retention.recording'")
        assert left == ["new1", "old2"] and audited == 1
        with pytest.raises(ValueError):
            await purge_recordings(pool, store, 3)


async def test_the_recording_row_is_written_once_per_call():
    if not DSN:
        pytest.skip("set TEST_PG_DSN")
    async with pg_schema() as pool:
        await note_recording(pool, "c1", "EG_1")
        await note_recording(pool, "c1", "EG_2")
        async with pool.guard() as con:
            rows = await con.fetch("SELECT * FROM call_recordings WHERE call_id = 'c1'")
        assert len(rows) == 1 and rows[0]["egress_id"] == "EG_2" and rows[0]["object_key"] == "recordings/c1.ogg"


# ---------- API ----------
def make(store=None, env=None):
    crm, data = MemoryAdapter(), MemorySources()
    app = create_app(crm=crm, data=data, llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy(window=(time(0, 0), time(23, 59, 59)))), tokens=parse_tokens(TOKENS), appstore=store or MemoryAppStore())
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t"), data


STORAGE = {"RECORDING_S3_BUCKET": "bucket", "RECORDING_S3_REGION": "ap-southeast-1", "RECORDING_S3_ACCESS_KEY": "AK", "RECORDING_S3_SECRET": "SECRETVALUE"}


async def test_a_recorded_call_gives_qa_a_signed_link_and_the_listen_is_audited(monkeypatch):
    for k, v in STORAGE.items():
        monkeypatch.setenv(k, v)
    c, data = make()
    await data.recording_add("1042", "recordings/1042.ogg", "EG")
    assert (await c.get("/api/calls/1042/audio", headers=H("v"))).status_code == 403
    r = (await c.get("/api/calls/1042/audio", headers=H("qa"))).json()
    assert r["url"].startswith("https://bucket.s3.ap-southeast-1.amazonaws.com/recordings/1042.ogg?") and "SECRETVALUE" not in r["url"] and r["expires_in"] == 900
    assert (await c.get("/api/calls/1042", headers=H("qa"))).json()["has_audio"] is True
    rows = (await c.get("/api/audit", headers=H("adm"))).json()
    assert any(x["action"] == "calls.audio" and x["target"] == "1042" for x in rows) and "SECRETVALUE" not in str(rows)


async def test_a_call_that_was_not_recorded_or_storage_that_is_missing_is_said_plainly(monkeypatch):
    for k in STORAGE:
        monkeypatch.delenv(k, raising=False)
    c, data = make()
    r = await c.get("/api/calls/1042/audio", headers=H("qa"))
    assert r.status_code == 404 and "not recorded" in r.json()["detail"]
    assert (await c.get("/api/calls/1042", headers=H("qa"))).json()["has_audio"] is False
    await data.recording_add("1042", "recordings/1042.ogg", "EG")
    r = await c.get("/api/calls/1042/audio", headers=H("qa"))
    assert r.status_code == 503 and "Integrations" in r.json()["detail"]
    assert (await c.get("/api/calls/nope/audio", headers=H("qa"))).status_code == 404


async def test_readiness_reports_recording_without_making_it_required_for_calls(monkeypatch):
    for k in list(STORAGE) + ["LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"]:
        monkeypatch.delenv(k, raising=False)
    store = MemoryAppStore()
    c, _ = make(store)

    def item(r):
        return next(i for i in r.json()["items"] if i["id"] == "recording")
    r = await c.get("/api/ops/readiness", headers=H("v"))
    assert item(r)["ok"] and item(r)["detail"] == "Recording is off"
    await c.put("/api/settings/agent", json={"settings": {"recording": {"enabled": True}}}, headers=H("adm"))
    r = await c.get("/api/ops/readiness", headers=H("v"))
    assert not item(r)["ok"] and "not recording" in item(r)["detail"].replace("are not being recorded", "not recording")
    for k, v in STORAGE.items():
        monkeypatch.setenv(k, v)
    for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.setenv(k, "x")
    assert item(await c.get("/api/ops/readiness", headers=H("v")))["ok"]


# ---------- settings ----------
def test_recording_survey_and_prices_are_settings_with_safe_defaults_and_limits():
    assert BASE["recording"] == {"enabled": False} and BASE["survey"] == {"enabled": False} and BASE["pricing"]["telephony_per_min"] == 0
    s = merge(BASE, {"recording": {"enabled": True}, "survey": {"enabled": True}, "pricing": {"currency": "BDT", "telephony_per_min": 1.25}})
    assert s["recording"]["enabled"] and s["pricing"]["telephony_per_min"] == 1.25 and s["pricing"]["stt_per_min"] == 0
    for bad in ({"pricing": {"telephony_per_min": -1}}, {"pricing": {"stt_per_min": "lots"}}, {"pricing": {"currency": ""}}, {"pricing": {"llm_in_per_1m": 5_000_000}}):
        with pytest.raises(SettingsInvalid):
            merge(BASE, bad)


def test_the_prompt_tells_the_agent_about_recording_and_the_survey_only_when_they_are_on():
    off = prompt_extras(BASE)
    assert "recorded" not in off and "record_satisfaction" not in off
    on = prompt_extras(merge(BASE, {"recording": {"enabled": True}, "survey": {"enabled": True}}))
    assert "call is recorded" in on and "record_satisfaction" in on and "never ask for a rating on a call you are handing" in on.lower().replace("never ask", "never ask")


# ---------- cost ----------
PRICES = {"currency": "৳", "telephony_per_min": 1.0, "stt_per_min": 0.5, "tts_per_1k_chars": 2.0, "llm_in_per_1m": 100.0, "llm_out_per_1m": 300.0}


def test_no_prices_means_no_cost_figure():
    assert not has_prices(BASE["pricing"]) and call_cost(BASE["pricing"], 120, {"llm_in": 5000}) is None and call_cost(None, 60, {}) is None


def test_a_calls_cost_is_the_sum_of_what_it_used_at_the_entered_prices():
    c = call_cost(PRICES, 180, {"llm_in": 20000, "llm_out": 2000, "tts_chars": 1500, "stt_s": 120})
    assert c["parts"] == {"telephony": 3.0, "speech_to_text": 1.0, "text_to_speech": 3.0, "language_model": 2.6} and c["total"] == 9.6 and c["currency"] == "৳"
    assert call_cost(PRICES, 60, {})["parts"]["speech_to_text"] == 0.5  # speech heard unknown: the call length is used


def test_usage_is_added_up_from_the_metrics_events_and_odd_events_are_ignored():
    u = {"llm_in": 0, "llm_out": 0, "tts_chars": 0, "stt_s": 0.0}
    for m in (SimpleNamespace(type="llm_metrics", prompt_tokens=100, completion_tokens=20), SimpleNamespace(type="llm_metrics", prompt_tokens=50, completion_tokens=None),
              SimpleNamespace(type="tts_metrics", characters_count=80), SimpleNamespace(type="stt_metrics", audio_duration=3.5), SimpleNamespace(type="eou_metrics"),
              SimpleNamespace(type="llm_metrics", prompt_tokens="x", completion_tokens=1)):
        add_usage(u, m)
    assert u == {"llm_in": 150, "llm_out": 20, "tts_chars": 80, "stt_s": 3.5}
    s = CallSession(phone="x")
    add_usage(s.usage, SimpleNamespace(type="tts_metrics", characters_count=10))
    assert s.stats()["usage"]["tts_chars"] == 10 and s.stats()["csat"] is None


NOW = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)


def test_cost_per_call_and_the_daily_series_are_computed_only_when_prices_exist():
    rows = [{"lang": "bn", "p50": 1.0, "reviewed": False, "defects": [], "at": NOW, "dur": 60, "usage": {}, "csat": 5},
            {"lang": "bn", "p50": 1.0, "reviewed": False, "defects": [], "at": NOW - timedelta(days=1), "dur": 120, "usage": {}, "csat": 4},
            {"lang": "bn", "p50": 1.0, "reviewed": False, "defects": [], "at": NOW, "dur": 60, "usage": {}, "csat": None}]
    x = build_extras(rows, 0, PRICES, 3, NOW)
    assert x["cost"]["per_call"] == round((1.5 + 3.0 + 1.5) / 3, 2) and x["cost"]["total"] == 6.0 and [d["per_call"] for d in x["cost"]["per_day"]] == [None, 3.0, 1.5]
    assert x["csat"] == {"average": 4.5, "count": 2, "calls": 3}
    none = build_extras(rows, 0, None, 3, NOW)
    assert none["cost"] is None and none["csat"]["average"] == 4.5
    assert build_extras([], 0)["csat"] == {"average": None, "count": 0, "calls": 0}


async def test_the_cost_and_rating_reach_the_analytics_and_call_endpoints_through_postgres():
    if not DSN:
        pytest.skip("set TEST_PG_DSN")
    from agent.ai.sources_pg import PgSources
    async with pg_schema() as pool:
        async with pool.guard() as con:
            await con.execute("""UPDATE calls SET stats = jsonb_build_object('usage', jsonb_build_object('llm_in', 20000, 'llm_out', 2000, 'tts_chars', 1500, 'stt_s', 120), 'csat', 5),
                                 started_at = now(), duration_s = 180 WHERE call_id = (SELECT call_id FROM calls ORDER BY call_id LIMIT 1)""")
        x = await PgSources(pool).analytics_extras(7, PRICES)
        assert x["cost"]["calls"] >= 1 and x["cost"]["total"] >= 9.6 and x["csat"]["count"] == 1 and x["csat"]["average"] == 5.0
        d = await PgSources(pool).call_detail((await PgSources(pool).calls())[0].id)
        assert "usage" in d and "csat" in d


async def test_a_call_page_shows_its_estimated_cost_when_prices_are_set():
    store = MemoryAppStore()
    c, _ = make(store)
    first = (await c.get("/api/calls", headers=H("v"))).json()[0]["id"]
    assert (await c.get(f"/api/calls/{first}", headers=H("qa"))).json()["cost"] is None
    await c.put("/api/settings/agent", json={"settings": {"pricing": PRICES}}, headers=H("adm"))
    cost = (await c.get(f"/api/calls/{first}", headers=H("qa"))).json()["cost"]
    assert cost["currency"] == "৳" and cost["parts"]["telephony"] > 0
    a = (await c.get("/api/analytics?days=7", headers=H("v"))).json()
    assert "cost" in a and "csat" in a


# ---------- satisfaction rating ----------
async def make_tools():
    async def sms(to, text): ...
    s = CallSession(phone="01711000101")
    return Tools(MemoryAdapter(), s, sms), s


@pytest.mark.parametrize("score", [0, 6, -1, "abc", None])
async def test_a_rating_outside_one_to_five_is_refused(score):
    t, s = await make_tools()
    assert (await t.record_satisfaction(score))["ok"] is False and s.csat is None


async def test_a_rating_is_saved_once_and_works_before_verification_since_it_reveals_nothing():
    t, s = await make_tools()
    assert (await t.record_satisfaction("4")) == {"ok": True, "recorded": True} and s.csat == 4
    again = await t.record_satisfaction(1)
    assert again["recorded"] is False and s.csat == 4 and s.stats()["csat"] == 4


async def test_no_rating_is_taken_on_a_call_handed_to_a_person():
    t, s = await make_tools()
    await t.handoff_to_human("caller_request")
    assert (await t.record_satisfaction(5))["ok"] is False and s.csat is None


def test_the_phone_agent_and_the_text_chat_both_offer_the_rating_tool():
    from agent.tools.spec import NAMES
    assert "record_satisfaction" in NAMES
    assert re.search(r"async def record_satisfaction\(", open("agent/main.py", encoding="utf-8").read())
    assert json.dumps([t for t in __import__("agent.tools.spec", fromlist=["TOOLS"]).TOOLS if t["name"] == "record_satisfaction"][0]["input_schema"]["required"]) == '["score"]'
