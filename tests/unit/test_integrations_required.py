"""Which integrations the system needs: always the language model, LiveKit and the SMS gateway; a speech provider once it is chosen; storage once recording is on."""
import httpx
from cryptography.fernet import Fernet

from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.appstore import MemoryAppStore
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, FakeBackend
from agent.integrations import Integrations, SecretBox
from api.app import create_app, parse_tokens

H = lambda t: {"Authorization": f"Bearer {t}"}


def make(cfg=None):
    store = MemoryAppStore()
    crm = MemoryAdapter()
    i = Integrations(store, SecretBox(key=Fernet.generate_key()), environ={})
    app = create_app(crm=crm, data=MemorySources(seed=False), llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens("v:viewer,adm:admin"),
                     appstore=store, integrations=i, config=cfg or {})
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def groups(c):
    return {g["id"]: g for g in (await c.get("/api/ops/integrations", headers=H("adm"))).json()}


async def test_the_language_model_livekit_and_sms_are_always_required_and_everything_else_is_optional_until_chosen():
    g = await groups(make())
    assert {k for k, v in g.items() if v["need"] == "required"} == {"llm", "livekit", "sms"}
    assert all(v["why"] for v in g.values()) and "language model" in g["llm"]["why"] and "Verification codes" in g["sms"]["why"]
    for k in ("deepgram", "openai", "elevenlabs", "azure", "google", "recording"):
        assert g[k]["need"] == "optional"
    assert "You still have to choose a speech-to-text and a text-to-speech provider" in g["deepgram"]["why"]


async def test_a_speech_provider_becomes_required_once_it_is_chosen_for_the_role_it_will_play():
    c = make()
    await c.put("/api/settings/agent", json={"settings": {"speech": {"stt_provider": "deepgram", "tts_provider": "elevenlabs"}}}, headers=H("adm"))
    g = await groups(c)
    assert g["deepgram"]["need"] == "required" and g["deepgram"]["why"] == "You chose it for speech to text in Agent settings."
    assert g["elevenlabs"]["need"] == "required" and "text to speech" in g["elevenlabs"]["why"]
    assert g["azure"]["need"] == "optional" and "still have to choose" not in g["azure"]["why"]


async def test_one_provider_for_both_roles_says_so_and_a_choice_in_the_config_file_counts_too():
    c = make({"speech": {"stt_provider": "azure", "tts_provider": "azure"}})
    g = await groups(c)
    assert g["azure"]["need"] == "required" and g["azure"]["why"] == "You chose it for speech to text and text to speech in Agent settings."
    await c.put("/api/settings/agent", json={"settings": {"speech": {"tts_provider": "google"}}}, headers=H("adm"))  # the console choice wins over the file
    g = await groups(c)
    assert g["google"]["need"] == "required" and g["azure"]["need"] == "required" and "speech to text" in g["azure"]["why"] and "text to speech" not in g["azure"]["why"]


async def test_recording_storage_is_required_only_while_recording_is_on():
    c = make()
    assert (await groups(c))["recording"]["need"] == "optional"
    await c.put("/api/settings/agent", json={"settings": {"recording": {"enabled": True}}}, headers=H("adm"))
    g = await groups(c)
    assert g["recording"]["need"] == "required" and "switched on" in g["recording"]["why"]
    await c.put("/api/settings/agent", json={"settings": {"recording": {"enabled": False}}}, headers=H("adm"))
    assert (await groups(c))["recording"]["need"] == "optional"


async def test_the_sms_note_asks_for_the_gateway_setting_only_when_it_is_not_already_http():
    assert "sms.adapter: http" in (await groups(make({"sms": {"adapter": "stub"}})))["sms"]["why"]
    assert "sms.adapter: http" not in (await groups(make({"sms": {"adapter": "http"}})))["sms"]["why"]


async def test_the_marking_is_for_administrators_and_adds_fields_without_removing_any():
    c = make()
    assert (await c.get("/api/ops/integrations", headers=H("v"))).status_code == 403
    first = (await c.get("/api/ops/integrations", headers=H("adm"))).json()[0]
    assert {"id", "title", "purpose", "testable", "fields", "ready", "need", "why"} <= set(first)


# ---------- the Dashboard checklist uses the same marking ----------
async def readiness(c):
    return (await c.get("/api/ops/readiness", headers=H("v"))).json()


def need_of(r):
    return {i["id"]: i["need"] for i in r["items"]}


async def test_every_checklist_item_is_marked_and_the_required_ones_come_first(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "SMS_API_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    r = await readiness(make())
    n = need_of(r)
    assert n == {"database": "required", "llm": "required", "speech": "required", "livekit": "required", "numbers": "required", "sms": "required",
                 "kb": "recommended", "transfer": "recommended", "auth": "recommended", "recording": "optional"}
    order = [i["need"] for i in r["items"]]
    assert order == sorted(order, key=["required", "recommended", "optional"].index)
    assert r["ready_for_calls"] is False


async def test_only_the_required_items_decide_whether_the_system_is_ready_for_calls(monkeypatch):
    for k, v in {"ANTHROPIC_API_KEY": "k", "LIVEKIT_URL": "wss://x", "LIVEKIT_API_KEY": "k", "LIVEKIT_API_SECRET": "s", "SMS_API_TOKEN": "t", "DEEPGRAM_API_KEY": "k", "ELEVEN_API_KEY": "k"}.items():
        monkeypatch.setenv(k, v)
    cfg = {"speech": {"stt_provider": "deepgram", "tts_provider": "elevenlabs"}, "sms": {"adapter": "http"}, "sip": {"inbound": {"numbers": ["+8802555500100"]}}}
    r = await readiness(make(cfg))
    by = {i["id"]: i for i in r["items"]}
    assert not by["kb"]["ok"] and not by["transfer"]["ok"] and not by["auth"]["ok"]  # the recommended ones are still open
    assert all(by[k]["ok"] for k in ("database", "llm", "speech", "livekit", "numbers", "sms"))
    assert r["ready_for_calls"] is True  # ... and that does not hold the system back
    assert "colleague" in by["transfer"]["why"] or "callback" in by["transfer"]["why"]


async def test_one_missing_required_item_is_enough_to_say_not_ready(monkeypatch):
    for k, v in {"ANTHROPIC_API_KEY": "k", "LIVEKIT_URL": "wss://x", "LIVEKIT_API_KEY": "k", "LIVEKIT_API_SECRET": "s", "DEEPGRAM_API_KEY": "k", "ELEVEN_API_KEY": "k"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SMS_API_TOKEN", raising=False)
    cfg = {"speech": {"stt_provider": "deepgram", "tts_provider": "elevenlabs"}, "sms": {"adapter": "http"}, "sip": {"inbound": {"numbers": ["+8802555500100"]}}}
    r = await readiness(make(cfg))
    assert {i["id"] for i in r["items"] if i["need"] == "required" and not i["ok"]} == {"sms"} and r["ready_for_calls"] is False


async def test_recording_is_required_on_the_checklist_exactly_when_it_is_on_the_integrations_page():
    c = make()
    assert need_of(await readiness(c))["recording"] == "optional"
    await c.put("/api/settings/agent", json={"settings": {"recording": {"enabled": True}}}, headers=H("adm"))
    assert need_of(await readiness(c))["recording"] == "required" and (await groups(c))["recording"]["need"] == "required"
    assert [i for i in (await readiness(c))["items"] if i["id"] == "recording"][0]["ok"] is False  # switched on, but no bucket yet
