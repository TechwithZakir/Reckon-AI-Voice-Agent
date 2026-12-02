"""Open-source speech on your own server (any OpenAI-audio-compatible endpoint), and the region that decides bn-BD or bn-IN."""
import httpx
import pytest
from cryptography.fernet import Fernet

from agent import appsettings as aset
from agent.appstore import MemoryAppStore
from agent.integrations import Integrations, SecretBox
from agent.speech import stt, tts
from agent.speech.stt import SpeechConfigError


class Plugin:
    def __init__(self, seen, tag):
        self.seen, self.tag = seen, tag

    def STT(self, **kw):
        self.seen[self.tag + "stt"] = kw

    def TTS(self, **kw):
        self.seen[self.tag + "tts"] = kw


@pytest.fixture
def seen(monkeypatch):
    got = {}
    monkeypatch.setattr(stt, "plugin", lambda name: Plugin(got, name))
    monkeypatch.setattr(tts, "plugin", lambda name: Plugin(got, name))
    for k in ("SPEECH_SELFHOSTED_STT_URL", "SPEECH_SELFHOSTED_TTS_URL", "SPEECH_SELFHOSTED_STT_MODEL", "SPEECH_SELFHOSTED_TTS_MODEL", "SPEECH_SELFHOSTED_TTS_VOICE", "SPEECH_SELFHOSTED_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AZURE_SPEECH_KEY", "k")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "southeastasia")
    return got


def test_self_hosted_is_a_known_provider_and_the_region_must_be_known():
    assert "selfhosted" in aset.STT_PROVIDERS and "selfhosted" in aset.TTS_PROVIDERS
    s = aset.validate({**aset.DEFAULTS, "speech": {"stt_provider": "selfhosted", "tts_provider": "selfhosted", "region": "in"}})
    assert s["speech"]["region"] == "IN" and s["speech"]["stt_provider"] == "selfhosted"
    assert aset.validate(aset.DEFAULTS)["speech"]["region"] == ""
    with pytest.raises(aset.SettingsInvalid, match="speech.region"):
        aset.validate({**aset.DEFAULTS, "speech": {"region": "XX"}})


def test_bangladesh_comes_first_and_west_bengal_is_a_choice():
    assert aset.speech_locale(None, "bn") == "bn-BD" and aset.speech_locale("", "bn") == "bn-BD" and aset.speech_locale("BD", "bn") == "bn-BD"
    assert aset.speech_locale("IN", "bn") == "bn-IN" and aset.speech_locale("IN", "en") == "en-IN" and aset.speech_locale("BD", "en") == "en-US"
    assert aset.speech_locale("nonsense", "bn") == "bn-BD"


def test_the_region_picks_the_language_code_and_azure_voice(seen):
    base = {"stt_provider": "azure", "tts_provider": "azure"}
    stt.build_stt(base)
    tts.build_tts(base)
    assert seen["azurestt"]["language"] == "bn-IN" and seen["azuretts"]["language"] == "bn-BD" and seen["azuretts"]["voice"] == "bn-BD-NabanitaNeural"
    stt.build_stt({**base, "region": "IN"})
    tts.build_tts({**base, "region": "IN"})
    assert seen["azurestt"]["language"] == "bn-IN" and seen["azuretts"]["voice"] == "bn-IN-TanishaaNeural"
    tts.build_tts({**base, "languages": ["en"], "region": "IN"})
    assert seen["azuretts"]["language"] == "en-IN" and seen["azuretts"]["voice"] == "en-IN-NeerjaNeural"
    tts.build_tts({**base, "tts_voice": "bn-BD-PradeepNeural"})
    assert seen["azuretts"]["voice"] == "bn-BD-PradeepNeural"  # a voice chosen on the console wins


def test_self_hosted_speech_to_text_talks_to_your_server_with_the_model_you_loaded(seen, monkeypatch):
    with pytest.raises(SpeechConfigError, match="SPEECH_SELFHOSTED_STT_URL"):
        stt.build_stt({"stt_provider": "selfhosted"})
    monkeypatch.setenv("SPEECH_SELFHOSTED_STT_URL", "http://127.0.0.1:8000/v1")
    stt.build_stt({"stt_provider": "selfhosted"})
    kw = seen["openaistt"]
    assert kw["base_url"] == "http://127.0.0.1:8000/v1" and kw["language"] == "bn" and kw["model"] == "whisper" and kw["api_key"] == "none"
    monkeypatch.setenv("SPEECH_SELFHOSTED_STT_MODEL", "my/bengali-whisper")
    monkeypatch.setenv("SPEECH_SELFHOSTED_API_KEY", "secret")
    stt.build_stt({"stt_provider": "selfhosted", "languages": ["en"]})
    kw = seen["openaistt"]
    assert kw["model"] == "my/bengali-whisper" and kw["api_key"] == "secret" and kw["language"] == "en"


def test_self_hosted_text_to_speech_needs_its_own_address_and_takes_the_console_voice(seen, monkeypatch):
    with pytest.raises(SpeechConfigError, match="SPEECH_SELFHOSTED_TTS_URL"):
        tts.build_tts({"tts_provider": "selfhosted"})
    monkeypatch.setenv("SPEECH_SELFHOSTED_TTS_URL", "http://127.0.0.1:8001/v1")
    tts.build_tts({"tts_provider": "selfhosted"})
    assert seen["openaitts"]["base_url"] == "http://127.0.0.1:8001/v1" and seen["openaitts"]["voice"] == "female" and seen["openaitts"]["model"] == "bangla-vits" and seen["openaitts"]["response_format"] == "wav"
    monkeypatch.setenv("SPEECH_SELFHOSTED_TTS_VOICE", "bn_female_1")
    tts.build_tts({"tts_provider": "selfhosted"})
    assert seen["openaitts"]["voice"] == "bn_female_1"
    tts.build_tts({"tts_provider": "selfhosted", "tts_voice": "picked-on-console"})
    assert seen["openaitts"]["voice"] == "picked-on-console"


async def test_the_integrations_page_has_the_self_hosted_group_and_its_connection_test(monkeypatch):
    for k in ("SPEECH_SELFHOSTED_STT_URL", "SPEECH_SELFHOSTED_TTS_URL"):
        monkeypatch.delenv(k, raising=False)
    i = Integrations(MemoryAppStore(), SecretBox(key=Fernet.generate_key()), environ={})
    g = next(x for x in await i.status() if x["id"] == "selfhosted")
    assert not g["ready"] and "SPEECH_SELFHOSTED_STT_URL" in [f["name"] for f in g["fields"]]
    ok, msg = await i.test("selfhosted")
    assert not ok and "Not set yet" in msg
    with pytest.raises(Exception, match="http"):
        await i.set("SPEECH_SELFHOSTED_STT_URL", "127.0.0.1:8000", "adm")
    await i.set("SPEECH_SELFHOSTED_STT_URL", "http://stt.local/v1/", "adm")
    assert next(x for x in await i.status() if x["id"] == "selfhosted")["ready"]
    calls = []

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, json={"data": []})
    ok, msg = await i.test("selfhosted", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert ok and calls == ["http://stt.local/v1/models"] and "speech to text" in msg
    ok, msg = await i.test("selfhosted", httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))))
    assert not ok and "404" in msg
