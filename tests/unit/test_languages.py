"""Bangla and English can each be switched off; at least one stays on, and everything that speaks follows what is on."""
import httpx
import pytest

from agent import appsettings as aset
from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.appstore import MemoryAppStore
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, FakeBackend
from agent.speech import stt, tts
from api.app import create_app, parse_tokens

H = {"Authorization": "Bearer adm"}


def S(**over):
    s = aset.validate({**aset.DEFAULTS, **over})
    return s


def test_both_languages_are_on_by_default_and_a_default_switches_when_its_language_is_turned_off():
    assert aset.DEFAULTS["languages"] == {"bn": True, "en": True} and aset.enabled_languages(S()) == ["bn", "en"]
    s = S(languages={"bn": False, "en": True}, default_language="bn")
    assert s["default_language"] == "en" and aset.call_language(s) == "en" and aset.enabled_languages(s) == ["en"]


def test_at_least_one_language_must_stay_on_and_nothing_else_is_accepted():
    with pytest.raises(aset.SettingsInvalid, match="At least one language"):
        S(languages={"bn": False, "en": False})
    with pytest.raises(aset.SettingsInvalid):
        S(languages={"bn": True, "fr": True})


def test_the_prompt_names_only_the_languages_that_are_on():
    both = aset.prompt_extras(S(greeting_bn="স্বাগতম", greeting_en="Welcome"))
    assert "স্বাগতম" in both and "Welcome" in both and "Start in Bangla" in both
    en = aset.prompt_extras(S(languages={"bn": False, "en": True}, greeting_bn="স্বাগতম", greeting_en="Welcome"))
    assert "স্বাগতম" not in en and "Welcome" in en and "Speak only English" in en and "Start in" not in en
    bn = aset.prompt_extras(S(languages={"bn": True, "en": False}))
    assert "Speak only Bangla" in bn


def test_a_line_is_spoken_in_the_callers_language_only_when_that_language_is_on():
    assert aset.pick_language(["bn", "en"], "bn", "I need help") == "en" and aset.pick_language(["bn", "en"], "en", "আমার সাহায্য দরকার") == "bn"
    assert aset.pick_language(["en"], "en", "আমার সাহায্য দরকার") == "en" and aset.pick_language(["bn"], "bn", "I need help") == "bn"
    assert aset.pick_language(["bn", "en"], "en", "12345") == "en"
    s = S(languages={"bn": False, "en": True})
    assert aset.closed_message(s, "bn") == aset.CLOSED_LINES["en"] and aset.closed_message(s) == aset.CLOSED_LINES["en"]


def test_speech_follows_the_languages_that_are_on(monkeypatch):
    seen = {}

    class Fake:
        def __init__(self, tag):
            self.tag = tag

        def STT(self, **kw):
            seen[self.tag + "stt"] = kw

        def TTS(self, **kw):
            seen[self.tag + "tts"] = kw
    for k in ("AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION", "DEEPGRAM_API_KEY"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setattr(stt, "plugin", lambda name: Fake(name))
    monkeypatch.setattr(tts, "plugin", lambda name: Fake(name))
    cfg = lambda **kw: {"stt_provider": "azure", "tts_provider": "azure", **kw}  # noqa: E731
    stt.build_stt(cfg()); tts.build_tts(cfg())
    assert seen["azurestt"]["language"] == "bn-IN" and seen["azuretts"]["language"] == "bn-BD"
    stt.build_stt(cfg(languages=["en"])); tts.build_tts(cfg(languages=["en"]))
    assert seen["azurestt"]["language"] == "en-US" and seen["azuretts"]["language"] == "en-US" and seen["azuretts"]["voice"] == "en-US-JennyNeural"
    stt.build_stt({"stt_provider": "deepgram", "languages": ["bn"]})
    assert seen["deepgramstt"]["language"] == "bn"
    stt.build_stt({"stt_provider": "deepgram"})
    assert seen["deepgramstt"]["language"] == "multi"
    assert aset.speech_config({}, S(languages={"bn": True, "en": False}))["languages"] == ["bn"]


async def test_the_console_saves_the_switches_and_refuses_to_turn_both_off():
    app = create_app(crm=MemoryAdapter(), data=MemorySources(seed=False), llm=StubLlm(), dialer=Dialer(MemoryAdapter(), FakeBackend(), DialPolicy()), tokens=parse_tokens("adm:admin"), appstore=MemoryAppStore())
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    r = await c.put("/api/settings/agent", json={"settings": {"languages": {"bn": False, "en": True}}}, headers=H)
    assert r.status_code == 200
    cur = (await c.get("/api/settings/agent", headers=H)).json()["settings"]
    assert cur["languages"] == {"bn": False, "en": True} and cur["default_language"] == "en"
    bad = await c.put("/api/settings/agent", json={"settings": {"languages": {"bn": False, "en": False}}}, headers=H)
    assert bad.status_code == 422 and "At least one language" in bad.text


async def test_a_test_chat_hands_off_in_the_only_language_that_is_on():
    from agent.chat import ChatAgent
    from agent.tools.spec import HANDOFF_LINE
    a = ChatAgent(MemoryAdapter(), model=None, phone="+8801700000000", languages=("en",), default_language="en")
    assert HANDOFF_LINE[aset.pick_language(a.languages, a.default_language, "আমি আইনি ব্যবস্থা নেব")] == HANDOFF_LINE["en"]


def test_a_tenant_config_can_start_a_deployment_with_fewer_languages(tmp_path):
    from agent.config import load_config
    saved = dict(aset.DEFAULTS["languages"]), aset.DEFAULTS["default_language"]
    try:
        f = tmp_path / "t.yaml"
        f.write_text("company: X\nagent_languages: [en]\n", encoding="utf-8")
        load_config(f)
        s = aset.validate(aset.DEFAULTS)
        assert s["languages"] == {"bn": False, "en": True} and s["default_language"] == "en" and aset.call_language(s) == "en"
        assert aset.validate({"languages": {"bn": True, "en": True}, "default_language": "bn"})["default_language"] == "bn"  # a saved choice wins
        f.write_text("company: X\nagent_languages: [fr]\n", encoding="utf-8")
        load_config(f)  # an unknown language is ignored, not an error
        assert aset.validate(aset.DEFAULTS)["languages"] == {"bn": False, "en": True}
    finally:
        aset.DEFAULTS["languages"], aset.DEFAULTS["default_language"] = saved
