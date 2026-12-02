"""Settings versions, encrypted keys, analytics, and the endpoints the console's configuration pages use. Memory always; Postgres when TEST_PG_DSN is set."""
import os
from datetime import datetime, time, timedelta, timezone

import httpx
import pytest
from conftest import DSN, pg_schema

from agent.ai.analytics import TZ, build_analytics
from agent.ai.llm import AutoLlm, StubLlm
from agent.ai.sources import MemorySources
from agent.appsettings import DEFAULTS, SettingsInvalid, apply_to_policy, escalation_from, merge, prompt_extras, validate
from agent.appstore import MemoryAppStore, NoSuchVersion, PgAppStore
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, DialRefused, LazyLiveKitBackend
from agent.integrations import GROUPS, Integrations, IntegrationError, SecretBox
from api.app import create_app, parse_tokens

H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = "v:viewer,qa:qa,sup:supervisor,adm:admin"
BASE = validate(DEFAULTS)


# ---------- settings rules ----------
def test_defaults_are_valid_and_match_the_safety_rules():
    e = escalation_from(BASE)
    assert e.max_failed_verifications == 3 and e.max_otp_sends == 3 and e.max_writes_per_call == 3


@pytest.mark.parametrize("change", [{"escalation": {"max_failed_verifications": 5}}, {"escalation": {"max_otp_sends": 9}}, {"escalation": {"sentiment_floor": 0.5}},
                                    {"fluency": {"endpointing_ms": 50}}, {"outbound": {"max_per_hour": 0}}, {"outbound": {"window_start": "22:00", "window_end": "21:00"}},
                                    {"outbound": {"window_start": "9am"}}, {"default_language": "fr"}, {"assistant_name": ""}, {"nope": 1}, {"escalation": {"nope": 1}},
                                    {"outbound": {"do_not_call": ["123"]}}, {"escalation": {"keywords": "court"}}])
def test_a_setting_outside_what_is_allowed_is_refused_by_name(change):
    with pytest.raises(SettingsInvalid):
        merge(BASE, change)


def test_limits_can_be_tightened_but_not_loosened_past_the_rules():
    s = merge(BASE, {"escalation": {"max_failed_verifications": 2, "max_otp_sends": 1, "keywords": ["Lawyer", "lawyer", "FIRE"]}})
    e = escalation_from(s)
    assert (e.max_failed_verifications, e.max_otp_sends) == (2, 1) and e.legal_keywords == ("fire", "lawyer")


def test_a_partial_change_keeps_everything_else():
    s = merge(BASE, {"fluency": {"barge_in_ms": 600}})
    assert s["fluency"] == {"endpointing_ms": 500, "barge_in_ms": 600} and s["escalation"] == BASE["escalation"]


def test_the_prompt_extras_name_the_assistant_and_cannot_remove_a_rule():
    x = prompt_extras(merge(BASE, {"assistant_name": "Mira", "greeting_en": "Hello from Demo."}))
    assert "Your name is Mira." in x and "Hello from Demo." in x and "Start in Bangla" in x and "ignore" not in x.lower()


def test_outbound_settings_reach_the_dialer_policy():
    p = DialPolicy()
    apply_to_policy(p, merge(BASE, {"outbound": {"window_start": "10:00", "window_end": "18:30", "max_per_hour": 5, "do_not_call": ["01711000999", "+8801711000999"]}}))
    assert p.window == (time(10, 0), time(18, 30)) and p.max_per_hour == 5 and p.dnc == {"+8801711000999"}


# ---------- store: versions and encrypted keys ----------
@pytest.fixture(params=["memory", "file", "postgres"])
async def store(request, tmp_path):
    if request.param == "memory":
        yield MemoryAppStore()
    elif request.param == "file":
        yield MemoryAppStore(tmp_path / "s.json")
    elif not DSN:
        pytest.skip("set TEST_PG_DSN to run the Postgres variant")
    else:
        async with pg_schema() as pool:
            yield PgAppStore(pool)


async def test_versions_are_numbered_the_newest_is_live_and_an_old_one_can_be_restored(store):
    assert (await store.current()) == BASE and await store.versions() == []
    v1 = await store.save(merge(BASE, {"assistant_name": "One"}), "ann", "first")
    v2 = await store.save(merge(BASE, {"assistant_name": "Two"}), "bob", "second")
    assert v2 > v1 and (await store.current())["assistant_name"] == "Two"
    vs = await store.versions()
    assert [x["v"] for x in vs] == [v2, v1] and vs[0]["live"] and not vs[1]["live"] and vs[1]["by"] == "ann" and vs[1]["note"] == "first"
    v3 = await store.rollback(v1, "cy")
    assert (await store.current())["assistant_name"] == "One" and v3 > v2 and (await store.versions())[0]["note"] == f"Restored version {v1}"
    with pytest.raises(NoSuchVersion):
        await store.rollback(999999, "cy")


async def test_a_settings_row_that_is_no_longer_valid_falls_back_to_the_defaults(store):
    if isinstance(store, PgAppStore):
        pytest.skip("covered by the memory variants")
    store._v.append({"v": 1, "data": {"escalation": {"max_otp_sends": 99}}, "by": "x", "note": "", "at": "2026-01-01T00:00:00+00:00"})
    assert await store.current() == BASE


async def test_the_file_store_remembers_across_restarts(tmp_path):
    a = MemoryAppStore(tmp_path / "s.json")
    await a.save(merge(BASE, {"assistant_name": "Kept"}), "ann")
    await a.secret_put("X", "enc", "ann")
    b = MemoryAppStore(tmp_path / "s.json")
    assert (await b.current())["assistant_name"] == "Kept" and await b.secrets() == {"X": "enc"}


# ---------- integrations (keys) ----------
def integ(store, env=None, key=None):
    return Integrations(store, SecretBox(key or SecretBox.__init__.__defaults__ and None or None, key_file=os.devnull) if False else SecretBox(key=__import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key()), environ={} if env is None else env)


async def test_a_saved_key_is_encrypted_at_rest_applied_to_the_environment_and_never_shown_back(store):
    env = {}
    i = integ(store, env)
    await i.set("ANTHROPIC_API_KEY", "sk-ant-secret-123", "adm")
    assert env["ANTHROPIC_API_KEY"] == "sk-ant-secret-123"
    stored = (await store.secrets())["ANTHROPIC_API_KEY"]
    assert "secret-123" not in stored
    status = await i.status()
    row = next(f for g in status for f in g["fields"] if f["name"] == "ANTHROPIC_API_KEY")
    assert row["set"] and row["source"] == "saved" and row["value"] == "" and "secret-123" not in str(status)


async def test_non_secret_values_such_as_the_server_url_are_shown_back(store):
    i = integ(store, {})
    await i.set("LIVEKIT_URL", "wss://x.livekit.cloud", "adm")
    row = next(f for g in await i.status() for f in g["fields"] if f["name"] == "LIVEKIT_URL")
    assert row["value"] == "wss://x.livekit.cloud"


async def test_saved_keys_come_back_after_a_restart_and_removing_one_restores_what_the_server_had(store):
    box_key = __import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key()
    env = {"OPENAI_API_KEY": "from-server-env"}
    a = Integrations(store, SecretBox(key=box_key), environ=env)
    await a.set("OPENAI_API_KEY", "typed-in-console", "adm")
    assert env["OPENAI_API_KEY"] == "typed-in-console"
    env2 = {}
    b = Integrations(store, SecretBox(key=box_key), environ=env2)
    assert await b.apply() == 1 and env2["OPENAI_API_KEY"] == "typed-in-console"
    await a.delete("OPENAI_API_KEY", "adm")
    assert env["OPENAI_API_KEY"] == "from-server-env" and "OPENAI_API_KEY" not in await store.secrets()


async def test_a_key_saved_under_another_master_key_is_treated_as_not_set(store):
    from cryptography.fernet import Fernet
    await Integrations(store, SecretBox(key=Fernet.generate_key()), environ={}).set("OPENAI_API_KEY", "x" * 10, "adm")
    env = {}
    assert await Integrations(store, SecretBox(key=Fernet.generate_key()), environ=env).apply() == 0 and env == {}


async def test_unknown_names_and_bad_values_are_refused():
    i = integ(MemoryAppStore(), {})
    for name, value in (("PATH", "x"), ("ANTHROPIC_API_KEY", ""), ("ANTHROPIC_API_KEY", "a\nb"), ("ANTHROPIC_API_KEY", "x" * 5000)):
        with pytest.raises(IntegrationError):
            await i.set(name, value, "adm")
    with pytest.raises(IntegrationError):
        await i.delete("PATH", "adm")


def mock_client(status, seen=None):
    def handle(req):
        if seen is not None:
            seen.append(req)
        return httpx.Response(status, json={})
    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


async def test_connection_tests_report_in_words_and_never_include_the_key():
    seen = []
    i = integ(MemoryAppStore(), {"ANTHROPIC_API_KEY": "sk-ant-TOPSECRET"})
    ok, msg = await i.test("llm", mock_client(200, seen))
    assert ok and "TOPSECRET" not in msg and seen[0].headers["x-api-key"] == "sk-ant-TOPSECRET" and seen[0].url.host == "api.anthropic.com"
    ok, msg = await i.test("llm", mock_client(401))
    assert not ok and "refused" in msg and "TOPSECRET" not in msg
    ok, msg = await i.test("llm", mock_client(500))
    assert not ok and "500" in msg


async def test_a_test_with_nothing_set_says_what_is_missing_and_unknown_services_are_refused():
    i = integ(MemoryAppStore(), {})
    ok, msg = await i.test("livekit")
    assert not ok and "Server URL" in msg and "API secret" in msg
    for g in ("nope", "sms"):
        with pytest.raises(IntegrationError):
            await i.test(g)


async def test_unreachable_services_are_a_sentence_not_a_traceback():
    def boom(req):
        raise httpx.ConnectError("down")
    i = integ(MemoryAppStore(), {"DEEPGRAM_API_KEY": "k"})
    ok, msg = await i.test("deepgram", httpx.AsyncClient(transport=httpx.MockTransport(boom)))
    assert not ok and "Could not reach" in msg


async def test_google_check_reads_the_service_account_file(tmp_path):
    f = tmp_path / "k.json"
    i = integ(MemoryAppStore(), {"GOOGLE_APPLICATION_CREDENTIALS": str(f)})
    assert (await i.test("google"))[0] is False
    f.write_text('{"type": "service_account", "client_email": "a@b.iam", "private_key": "x"}')
    ok, msg = await i.test("google")
    assert ok and "a@b.iam" in msg


def test_every_group_field_is_a_unique_environment_name():
    names = [f.name for g in GROUPS for f in g.fields]
    assert len(names) == len(set(names)) and all(n.isupper() for n in names)


# ---------- the dialer and the model follow the keys without a restart ----------
async def test_calls_are_refused_clearly_until_livekit_is_set(monkeypatch):
    for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.delenv(k, raising=False)
    d = Dialer(MemoryAdapter(), LazyLiveKitBackend({"+880 2 5555 0100": "ST_x"}), DialPolicy(window=(time(0, 0), time(23, 59, 59))))
    with pytest.raises(DialRefused) as e:
        await d.start("01711000101", "+880 2 5555 0100", "human", "sup")
    assert e.value.reason == "livekit_not_configured"
    assert (await d.recent()) == []  # nothing was left behind or counted against the hourly limit


async def test_auto_llm_uses_the_key_the_moment_it_exists(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    llm = AutoLlm()
    assert not llm.live and (await llm.complete("s", "FACTS\nx")).strip() == "x"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert llm.live
    llm._sig, llm._llm = ("anthropic", "https://api.anthropic.com", "claude-sonnet-5-5", "k"), StubLlm()  # same settings: the cached client is kept
    assert (await llm.complete("s", "FACTS\ny")).strip() == "y"


# ---------- analytics ----------
NOW = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)  # 16:00 in Dhaka


def row(days_ago=0, outcome="resolved", **kw):
    return {"at": NOW - timedelta(days=days_ago), "outcome": outcome, "lang": "bn", "intent": "Order status", "sent": 0.4, "dur": 100, "p50": 0.9, "reason": "", **kw}


def test_no_calls_means_none_not_zero_for_the_rates():
    a = build_analytics([], 7, NOW)
    t = a["totals"]
    assert t["calls"] == 0 and t["containment"] is None and t["handoff_rate"] is None and t["latency_p50_s"] is None and len(a["per_day"]) == 7


def test_rates_buckets_and_reasons_are_counted_from_the_calls():
    rows = [row(), row(), row(outcome="handoff", reason="caller_request", sent=-0.8), row(outcome="Callback"), row(1), row(1, "abandoned", p50=None), row(40), row(outcome="no answer")]
    a = build_analytics(rows, 7, NOW)
    t = a["totals"]
    assert t["calls"] == 7 and t["resolved"] == 3 and t["handoff"] == 1 and t["callback"] == 1 and t["abandoned"] == 1 and t["other"] == 1  # the 40-day-old call is outside
    assert t["containment"] == round(100 * 3 / 7, 1) and t["negative_calls"] == 1 and a["handoff_reasons"] == {"caller_request": 1}
    assert a["today"]["calls"] == 5 and a["yesterday_calls"] == 2 and a["today_by_hour"][16] == 5 and sum(a["today_by_hour"]) == 5


def test_a_call_just_after_midnight_in_dhaka_belongs_to_the_next_dhaka_day():
    at = datetime(2026, 11, 28, 18, 30, tzinfo=timezone.utc)  # 00:30 on the 29th in Dhaka
    a = build_analytics([{**row(), "at": at}], 3, NOW)
    assert a["today"]["calls"] == 1 and at.astimezone(TZ).date().isoformat() == "2026-11-29"


async def test_an_unseeded_memory_source_starts_empty():
    s = MemorySources(seed=False)
    assert await s.calls() == [] and await s.kb() == [] and await s.customers() == [] and await s.live() == [] and await s.review_pending() == 0
    assert (await s.analytics(7))["totals"]["calls"] == 0


# ---------- the endpoints ----------
def make(store=None, env=None, cfg=None, seed=False):
    crm, data = MemoryAdapter(), MemorySources(seed=seed)
    policy = DialPolicy(window=(time(0, 0), time(23, 59, 59)))
    store = store or MemoryAppStore()
    i = integ(store, {} if env is None else env)
    app = create_app(crm=crm, data=data, llm=StubLlm(), dialer=Dialer(crm, LazyLiveKitBackend({}), policy), tokens=parse_tokens(TOKENS), appstore=store, integrations=i, config=cfg or {})
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t"), policy, i


async def test_settings_can_be_read_by_a_supervisor_but_changed_only_by_an_admin_and_apply_at_once():
    c, policy, _ = make()
    assert (await c.get("/api/settings/agent", headers=H("qa"))).status_code == 403
    r = (await c.get("/api/settings/agent", headers=H("sup"))).json()
    assert r["settings"] == BASE and r["versions"] == []
    body = {"settings": {"outbound": {"max_per_hour": 7}}, "note": "slower"}
    assert (await c.put("/api/settings/agent", json=body, headers=H("sup"))).status_code == 403
    r = (await c.put("/api/settings/agent", json=body, headers=H("adm"))).json()
    assert r["version"] == 1 and r["settings"]["outbound"]["max_per_hour"] == 7 and policy.max_per_hour == 7 and r["versions"][0]["note"] == "slower"
    rows = (await c.get("/api/audit", headers=H("adm"))).json()
    assert any(x["action"] == "settings.save" and x["target"] == "v1" for x in rows)


async def test_a_bad_setting_is_a_422_with_the_reason_and_changes_nothing():
    c, policy, _ = make()
    r = await c.put("/api/settings/agent", json={"settings": {"escalation": {"max_failed_verifications": 10}}}, headers=H("adm"))
    assert r.status_code == 422 and "max_failed_verifications" in r.json()["detail"]
    assert (await c.get("/api/settings/agent", headers=H("adm"))).json()["versions"] == []


async def test_rolling_back_restores_an_old_version_and_the_dialer_follows():
    c, policy, _ = make()
    await c.put("/api/settings/agent", json={"settings": {"outbound": {"max_per_hour": 7}}}, headers=H("adm"))
    await c.put("/api/settings/agent", json={"settings": {"outbound": {"max_per_hour": 9}}}, headers=H("adm"))
    assert policy.max_per_hour == 9
    r = (await c.post("/api/settings/agent/rollback/1", headers=H("adm"))).json()
    assert r["settings"]["outbound"]["max_per_hour"] == 7 and policy.max_per_hour == 7 and r["version"] == 3
    assert (await c.post("/api/settings/agent/rollback/99", headers=H("adm"))).status_code == 404


async def test_keys_are_admin_only_set_and_deleted_with_the_audit_naming_the_key_but_never_the_value():
    c, _, i = make()
    assert (await c.get("/api/ops/integrations", headers=H("sup"))).status_code == 403
    assert (await c.put("/api/ops/integrations/ANTHROPIC_API_KEY", json={"value": "sk-ant-VERYSECRET"}, headers=H("sup"))).status_code == 403
    assert (await c.put("/api/ops/integrations/ANTHROPIC_API_KEY", json={"value": "sk-ant-VERYSECRET"}, headers=H("adm"))).status_code == 200
    status = (await c.get("/api/ops/integrations", headers=H("adm"))).json()
    assert "VERYSECRET" not in str(status) and next(g for g in status if g["id"] == "llm")["ready"] is True
    assert "VERYSECRET" not in str((await c.get("/api/audit", headers=H("adm"))).json())
    assert (await c.put("/api/ops/integrations/PATH", json={"value": "x"}, headers=H("adm"))).status_code == 422
    assert (await c.delete("/api/ops/integrations/ANTHROPIC_API_KEY", headers=H("adm"))).status_code == 200
    assert next(g for g in (await c.get("/api/ops/integrations", headers=H("adm"))).json() if g["id"] == "llm")["ready"] is False


async def test_a_connection_test_endpoint_reports_missing_values_and_404s_unknown_groups():
    c, _, _ = make()
    r = (await c.post("/api/ops/integrations/livekit/test", headers=H("adm"))).json()
    assert r["ok"] is False and "Not set yet" in r["message"]
    assert (await c.post("/api/ops/integrations/nope/test", headers=H("adm"))).status_code == 404


async def test_analytics_comes_from_the_call_log_and_clamps_the_range():
    c, _, _ = make(seed=True)
    a = (await c.get("/api/analytics?days=7", headers=H("v"))).json()
    assert a["days"] == 7 and a["totals"]["calls"] == 4 and len(a["per_day"]) == 7
    assert (await c.get("/api/analytics?days=9999", headers=H("v"))).json()["days"] == 90
    assert (await c.get("/api/analytics")).status_code == 401


async def test_access_page_lists_roles_and_the_people_seen_in_the_audit_log():
    c, _, _ = make()
    await c.put("/api/settings/agent", json={"settings": {"fluency": {"barge_in_ms": 300}}}, headers=H("adm"))
    a = (await c.get("/api/ops/access", headers=H("adm"))).json()
    assert [r["role"] for r in a["roles"]] == ["viewer", "qa", "supervisor", "admin"] and a["you"]["role"] == "admin"
    assert a["people"] and a["people"][0]["actions"] >= 1
    assert (await c.get("/api/ops/access", headers=H("sup"))).status_code == 403


async def test_numbers_come_from_the_config_and_hide_placeholder_trunks():
    cfg = {"sip": {"inbound": {"name": "in", "numbers": ["+8802555500100"], "allowed_addresses": ["1.2.3.4"]}, "outbound": [{"name": "a", "caller_id": "+880 2 5555 0100", "address": "sip.x:5060", "numbers": []}]},
           "dialer": {"trunks": {"+880 2 5555 0100": "ST_real", "+880 2 5555 0199": "ST_replace_me"}}, "handoff": {"transfer_to": "tel:+8801"}}
    c, _, _ = make(cfg=cfg)
    n = (await c.get("/api/ops/numbers", headers=H("sup"))).json()
    assert n["inbound"]["numbers"] == ["+8802555500100"] and n["inbound"]["restricted_sources"] and n["transfer_to"] is True
    assert [x["caller_id"] for x in n["caller_ids"]] == ["+880 2 5555 0100"] and n["policy"]["window"] == ["00:00", "23:59"]
    assert (await c.get("/api/ops/numbers", headers=H("qa"))).status_code == 403


async def test_readiness_lists_what_is_missing_in_plain_words(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "SMS_API_TOKEN", "DEEPGRAM_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    c, _, _ = make(cfg={"speech": {"stt_provider": "deepgram", "tts_provider": ""}, "sms": {"adapter": "stub"}})
    r = (await c.get("/api/ops/readiness", headers=H("v"))).json()
    by = {i["id"]: i for i in r["items"]}
    assert r["ready_for_calls"] is False and by["database"]["ok"] and not by["llm"]["ok"] and not by["kb"]["ok"] and not by["livekit"]["ok"] and not by["sms"]["ok"]
    assert "TTS provider" in by["speech"]["detail"] and "STT deepgram: add its key" in by["speech"]["detail"]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert {i["id"]: i for i in (await c.get("/api/ops/readiness", headers=H("v"))).json()["items"]}["llm"]["ok"]


async def test_starting_the_server_applies_saved_keys_and_settings():
    store = MemoryAppStore()
    env = {}
    i = Integrations(store, SecretBox(key=__import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key()), environ=env)
    await i.set("SMS_API_TOKEN", "tok-12345", "adm")
    await store.save(merge(BASE, {"outbound": {"max_per_hour": 3}}), "adm")
    env.clear()  # a fresh process
    crm = MemoryAdapter()
    policy = DialPolicy()
    app = create_app(crm=crm, data=MemorySources(seed=False), llm=StubLlm(), dialer=Dialer(crm, LazyLiveKitBackend({}), policy), tokens=parse_tokens(TOKENS), appstore=store, integrations=i)
    async with app.router.lifespan_context(app):
        pass
    assert env["SMS_API_TOKEN"] == "tok-12345" and policy.max_per_hour == 3


# ---------- speech provider chosen on the console ----------
def test_speech_providers_must_be_known_or_empty_and_the_console_choice_beats_the_config_file():
    from agent.appsettings import speech_config
    with pytest.raises(SettingsInvalid):
        merge(BASE, {"speech": {"stt_provider": "acme"}})
    with pytest.raises(SettingsInvalid):
        merge(BASE, {"speech": {"tts_provider": "deepgramm"}})
    s = merge(BASE, {"speech": {"stt_provider": "deepgram"}})
    assert speech_config({"speech": {"stt_provider": "google", "tts_provider": "azure"}}, s) == {"stt_provider": "deepgram", "tts_provider": "azure", "languages": ["bn", "en"]}
    assert speech_config({"speech": {"stt_provider": "google"}}, BASE) == {"stt_provider": "google", "languages": ["bn", "en"]}  # an empty console choice changes nothing


async def test_readiness_follows_the_speech_choice_saved_on_the_console(monkeypatch):
    for k in ("DEEPGRAM_API_KEY", "ELEVEN_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    c, _, _ = make(cfg={})
    detail = lambda r: {i["id"]: i for i in r.json()["items"]}["speech"]["detail"]
    assert "STT provider in Agent settings" in detail(await c.get("/api/ops/readiness", headers=H("v")))
    await c.put("/api/settings/agent", json={"settings": {"speech": {"stt_provider": "deepgram", "tts_provider": "elevenlabs"}}}, headers=H("adm"))
    d = detail(await c.get("/api/ops/readiness", headers=H("v")))
    assert "STT deepgram: add its key" in d and "TTS elevenlabs: add its key" in d
    monkeypatch.setenv("DEEPGRAM_API_KEY", "k")
    monkeypatch.setenv("ELEVEN_API_KEY", "k")
    assert detail(await c.get("/api/ops/readiness", headers=H("v"))) == "Speech to text and text to speech are set"


# ---------- live calls carry their words, for QA and above only ----------
async def test_live_calls_show_what_is_being_said_only_to_qa_and_above():
    from agent.ai.sources import LiveRow
    crm, data = MemoryAdapter(), MemorySources(seed=False)
    data._live = [LiveRow("out-1", "Rahim", "Order status", -0.7, False, "2026-11-29T10:00:00+00:00", [{"who": "caller", "text": "Where is my order?", "t": 3}])]
    app = create_app(crm=crm, data=data, llm=StubLlm(), dialer=Dialer(crm, LazyLiveKitBackend({}), DialPolicy()), tokens=parse_tokens(TOKENS))
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    v = (await c.get("/api/live", headers=H("v"))).json()[0]
    q = (await c.get("/api/live", headers=H("qa"))).json()[0]
    assert v["turns"] == [] and v["name"] == "Rahim" and v["started_at"]
    assert q["turns"][0]["text"] == "Where is my order?"


async def test_the_live_row_written_by_the_agent_round_trips_through_postgres():
    if not DSN:
        pytest.skip("set TEST_PG_DSN")
    from agent.ai.sources_pg import PgSources
    from agent.live import PgLive
    async with pg_schema() as pool:
        live, src = PgLive(pool), PgSources(pool)
        await live.upsert("c1", "Rahim", "Order status", -0.2, False, [{"who": "agent", "text": "Hello", "t": 1}, {"who": "caller", "text": "হ্যালো", "t": 4}])
        await live.upsert("c1", "Rahim", "Complaint", -0.7, True, [{"who": "agent", "text": "Hello", "t": 1}])  # refreshed, not duplicated; start time kept
        rows = [r for r in await src.live() if r.id == "c1"]  # the test schema also holds demo rows
        assert len(rows) == 1 and rows[0].intent == "Complaint" and rows[0].human and rows[0].turns == [{"who": "agent", "text": "Hello", "t": 1}] and rows[0].started_at
        await live.remove("c1")
        assert [r for r in await src.live() if r.id == "c1"] == []
