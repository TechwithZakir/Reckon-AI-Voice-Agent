"""The language model is chosen on the Integrations page: Anthropic, or any OpenAI-compatible server, each with its own endpoint, model and key."""
import json

import httpx
import pytest

from agent import llmconfig
from agent.ai.llm import AnthropicLlm, AutoLlm, LlmError, OpenAiCompatLlm, make_llm
from agent.appstore import MemoryAppStore
from agent.chat import AnthropicChatModel, ChatFactory, ChatModelError, OpenAiChatModel, to_openai_messages
from agent.integrations import IntegrationError, Integrations, SecretBox
from agent.tools.spec import TOOLS


def box():
    from cryptography.fernet import Fernet
    return SecretBox(key=Fernet.generate_key())


# ---------- settings ----------
def test_anthropic_is_the_default_with_the_standard_endpoint_and_the_config_model():
    st = llmconfig.resolve({"ANTHROPIC_API_KEY": "k"}, {"model": "claude-x"})
    assert (st.provider, st.base_url, st.model, st.api_key) == ("anthropic", "https://api.anthropic.com", "claude-x", "k")
    assert llmconfig.resolve({"ANTHROPIC_API_KEY": "k"}).model == "claude-sonnet-5-5"


def test_the_console_values_beat_the_config_and_a_custom_endpoint_loses_its_trailing_slash():
    st = llmconfig.resolve({"ANTHROPIC_API_KEY": "k", "ANTHROPIC_MODEL": "my-model", "ANTHROPIC_BASE_URL": "https://proxy.example.com/"}, {"model": "claude-x"})
    assert (st.model, st.base_url) == ("my-model", "https://proxy.example.com")


def test_an_openai_compatible_server_needs_a_key_and_a_model_but_has_a_default_endpoint():
    env = {"LLM_PROVIDER": "openai", "LLM_OPENAI_API_KEY": "k"}
    assert llmconfig.resolve(env) is None and "the model name" in llmconfig.missing(env)
    st = llmconfig.resolve({**env, "LLM_OPENAI_MODEL": "gpt-4o"})
    assert (st.provider, st.base_url, st.model) == ("openai", "https://api.openai.com/v1", "gpt-4o")
    ollama = llmconfig.resolve({**env, "LLM_OPENAI_MODEL": "llama3", "LLM_OPENAI_BASE_URL": "http://localhost:11434/v1/"})
    assert ollama.base_url == "http://localhost:11434/v1" and "OpenAI-compatible" in ollama.label


def test_the_other_providers_keys_are_ignored_and_an_unknown_provider_falls_back_to_anthropic():
    assert llmconfig.resolve({"LLM_PROVIDER": "openai", "ANTHROPIC_API_KEY": "k"}) is None
    assert llmconfig.provider({"LLM_PROVIDER": "nonsense"}) == "anthropic"
    assert llmconfig.resolve({"LLM_PROVIDER": "anthropic", "LLM_OPENAI_API_KEY": "k", "LLM_OPENAI_MODEL": "m"}) is None
    assert "Integrations" in llmconfig.not_ready_message({})


# ---------- one-shot clients ----------
async def test_the_anthropic_client_uses_the_configured_endpoint_and_model():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"content": [{"type": "text", "text": " hi "}]})
    c = AnthropicLlm("k", "my-model", client=httpx.AsyncClient(transport=httpx.MockTransport(h)), base_url="https://proxy.example.com/")
    assert await c.complete("sys", "hello") == "hi"
    assert str(seen[0].url) == "https://proxy.example.com/v1/messages" and json.loads(seen[0].content)["model"] == "my-model" and seen[0].headers["x-api-key"] == "k"


async def test_the_openai_compatible_client_sends_a_chat_completion_and_reads_the_reply():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": " hello there "}}]})
    c = OpenAiCompatLlm("secret", "gpt-4o", "http://localhost:11434/v1/", client=httpx.AsyncClient(transport=httpx.MockTransport(h)))
    assert await c.complete("be brief", "hi") == "hello there"
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "http://localhost:11434/v1/chat/completions" and seen[0].headers["authorization"] == "Bearer secret"
    assert body["model"] == "gpt-4o" and body["messages"] == [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]


@pytest.mark.parametrize("response", [httpx.Response(500), httpx.Response(200, json={"nope": 1}), httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})])
async def test_a_bad_openai_compatible_answer_is_an_error_not_a_crash(response):
    c = OpenAiCompatLlm("k", "m", client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: response)))
    with pytest.raises(LlmError):
        await c.complete("s", "u")


def test_the_model_client_follows_the_provider_in_force(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "LLM_OPENAI_API_KEY", "LLM_OPENAI_MODEL", "LLM_PROVIDER", "ANTHROPIC_MODEL"):
        monkeypatch.delenv(k, raising=False)
    auto = AutoLlm()
    assert not auto.live
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert auto.live and isinstance(make_llm(llmconfig.resolve()), AnthropicLlm)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert not auto.live  # the OpenAI-compatible side is not filled in yet
    monkeypatch.setenv("LLM_OPENAI_API_KEY", "k2")
    monkeypatch.setenv("LLM_OPENAI_MODEL", "m")
    assert auto.live and isinstance(make_llm(llmconfig.resolve()), OpenAiCompatLlm)


# ---------- tool-calling chat ----------
def test_the_conversation_is_translated_to_the_openai_format_including_tool_calls_and_results():
    history = [{"role": "user", "content": [{"type": "text", "text": "hi"}]},
               {"role": "assistant", "content": [{"type": "text", "text": "checking"}, {"type": "tool_use", "id": "t1", "name": "identify_customer", "input": {}}]},
               {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": json.dumps({"ok": True})}]}]
    m = to_openai_messages("SYS", history)
    assert m[0] == {"role": "system", "content": "SYS"} and m[1] == {"role": "user", "content": "hi"}
    assert m[2]["role"] == "assistant" and m[2]["content"] == "checking" and m[2]["tool_calls"][0]["function"] == {"name": "identify_customer", "arguments": "{}"} and m[2]["tool_calls"][0]["id"] == "t1"
    assert m[3] == {"role": "tool", "tool_call_id": "t1", "content": json.dumps({"ok": True})}


async def test_the_openai_chat_model_sends_the_tools_and_hands_back_tool_calls_in_the_conversation_format():
    seen = []

    def h(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [{"id": "c9", "type": "function", "function": {"name": "verify_otp", "arguments": "{\"code\": \"123456\"}"}}]}}]})
    m = OpenAiChatModel("k", "gpt-4o", "http://s/v1", client=httpx.AsyncClient(transport=httpx.MockTransport(h)))
    r = await m.step("SYS", [{"role": "user", "content": "the code is 123456"}], TOOLS)
    assert [t["function"]["name"] for t in seen[0]["tools"]] == [t["name"] for t in TOOLS] and seen[0]["tools"][0]["type"] == "function"
    assert r.text == "" and r.tool_calls[0].name == "verify_otp" and r.tool_calls[0].args == {"code": "123456"} and r.tool_calls[0].id == "c9"
    assert r.raw == [{"type": "tool_use", "id": "c9", "name": "verify_otp", "input": {"code": "123456"}}]


async def test_garbled_tool_arguments_become_empty_arguments_and_errors_are_readable():
    bad = httpx.Response(200, json={"choices": [{"message": {"content": "ok", "tool_calls": [{"id": "x", "type": "function", "function": {"name": "end_call", "arguments": "{not json"}}]}}]})
    m = OpenAiChatModel("k", "m", client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: bad)))
    assert (await m.step("s", [{"role": "user", "content": "x"}], TOOLS)).tool_calls[0].args == {}
    for status, word in ((401, "language-model key"), (500, "500")):
        m = OpenAiChatModel("k", "m", client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r, s=status: httpx.Response(s))))
        with pytest.raises(ChatModelError, match=word):
            await m.step("s", [{"role": "user", "content": "x"}], TOOLS)


def test_the_chat_factory_builds_the_model_for_the_provider_in_force(monkeypatch):
    from agent.crm.memory import MemoryAdapter
    for k in ("ANTHROPIC_API_KEY", "LLM_OPENAI_API_KEY", "LLM_OPENAI_MODEL", "LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    f = ChatFactory({}, MemoryAdapter())
    assert not f.ready() and "Integrations" in f.not_ready_message()
    with pytest.raises(ChatModelError):
        f("01711000101")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert f.ready() and isinstance(f("01711000101").model, AnthropicChatModel)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert not f.ready()
    monkeypatch.setenv("LLM_OPENAI_API_KEY", "k")
    monkeypatch.setenv("LLM_OPENAI_MODEL", "gpt-4o")
    assert f.ready() and isinstance(f("01711000101").model, OpenAiChatModel)


# ---------- the Integrations page ----------
def client_for(status=200, body=None, seen=None):
    def h(req):
        if seen is not None:
            seen.append(req)
        return httpx.Response(status, json=body if body is not None else {})
    return httpx.AsyncClient(transport=httpx.MockTransport(h))


async def test_the_language_model_group_lists_provider_endpoint_model_and_key_for_both_kinds_and_follows_the_provider():
    i = Integrations(MemoryAppStore(), box(), environ={})
    g = next(x for x in await i.status() if x["id"] == "llm")
    assert [f["name"] for f in g["fields"]] == ["LLM_PROVIDER", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "LLM_OPENAI_API_KEY", "LLM_OPENAI_BASE_URL", "LLM_OPENAI_MODEL"]
    assert g["fields"][0]["choices"] == [["anthropic", "Anthropic"], ["openai", "OpenAI-compatible"]] and not g["ready"]
    await i.set("ANTHROPIC_API_KEY", "sk-ant-x", "adm")
    assert next(x for x in await i.status() if x["id"] == "llm")["ready"]
    await i.set("LLM_PROVIDER", "openai", "adm")
    assert not next(x for x in await i.status() if x["id"] == "llm")["ready"]  # the OpenAI-compatible side is empty
    await i.set("LLM_OPENAI_API_KEY", "k", "adm")
    await i.set("LLM_OPENAI_MODEL", "gpt-4o", "adm")
    assert next(x for x in await i.status() if x["id"] == "llm")["ready"]


async def test_the_provider_must_be_a_listed_choice_and_an_endpoint_must_be_a_web_address():
    i = Integrations(MemoryAppStore(), box(), environ={})
    for name, value in (("LLM_PROVIDER", "gemini"), ("LLM_OPENAI_BASE_URL", "localhost:11434"), ("ANTHROPIC_BASE_URL", "ftp://x")):
        with pytest.raises(IntegrationError):
            await i.set(name, value, "adm")
    await i.set("LLM_OPENAI_BASE_URL", "http://localhost:11434/v1", "adm")


async def test_the_connection_test_asks_the_chosen_provider_at_the_configured_endpoint():
    seen = []
    a = Integrations(MemoryAppStore(), box(), environ={"ANTHROPIC_API_KEY": "sk-ant-TOP", "ANTHROPIC_BASE_URL": "https://proxy.example.com", "ANTHROPIC_MODEL": "m1"})
    ok, msg = await a.test("llm", client_for(200, seen=seen))
    assert ok and "m1" in msg and "TOP" not in msg and str(seen[0].url) == "https://proxy.example.com/v1/models" and seen[0].headers["x-api-key"] == "sk-ant-TOP"
    seen.clear()
    o = Integrations(MemoryAppStore(), box(), environ={"LLM_PROVIDER": "openai", "LLM_OPENAI_API_KEY": "KEY", "LLM_OPENAI_MODEL": "llama3", "LLM_OPENAI_BASE_URL": "http://localhost:11434/v1"})
    ok, msg = await o.test("llm", client_for(200, {"data": [{"id": "llama3"}, {"id": "other"}]}, seen))
    assert ok and "llama3" in msg and str(seen[0].url) == "http://localhost:11434/v1/models" and seen[0].headers["authorization"] == "Bearer KEY"


async def test_the_openai_test_says_what_is_wrong_in_words():
    env = {"LLM_PROVIDER": "openai", "LLM_OPENAI_API_KEY": "KEY", "LLM_OPENAI_MODEL": "gpt-4o"}
    i = Integrations(MemoryAppStore(), box(), environ=env)
    ok, msg = await i.test("llm", client_for(200, {"data": [{"id": "gpt-3.5"}]}))
    assert not ok and "does not list a model called gpt-4o" in msg
    ok, msg = await i.test("llm", client_for(401))
    assert not ok and "refused the key" in msg and "KEY" not in msg
    ok, msg = await i.test("llm", client_for(404))
    assert not ok and "/v1" in msg
    ok, msg = await Integrations(MemoryAppStore(), box(), environ={"LLM_PROVIDER": "openai", "LLM_OPENAI_API_KEY": "k"}).test("llm")
    assert not ok and "model name" in msg


async def test_readiness_and_the_chat_page_name_the_model_in_use_or_what_is_missing(monkeypatch):
    from agent.ai.llm import StubLlm
    from agent.ai.sources import MemorySources
    from agent.crm.memory import MemoryAdapter
    from agent.dialer import DialPolicy, Dialer, FakeBackend
    from api.app import create_app, parse_tokens
    for k in ("ANTHROPIC_API_KEY", "LLM_OPENAI_API_KEY", "LLM_OPENAI_MODEL", "LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    crm = MemoryAdapter()
    app = create_app(crm=crm, data=MemorySources(seed=False), llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens("t:admin"), chat_factory=ChatFactory({}, crm))
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    H = {"Authorization": "Bearer t"}

    def item(r):
        return next(i for i in r.json()["items"] if i["id"] == "llm")
    r = await c.get("/api/ops/readiness", headers=H)
    assert not item(r)["ok"] and "Anthropic API key" in item(r)["detail"]
    assert "Anthropic API key" in (await c.get("/api/agent/chat", headers=H)).json()["message"]
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_OPENAI_API_KEY", "k")
    monkeypatch.setenv("LLM_OPENAI_MODEL", "gpt-4o")
    r = await c.get("/api/ops/readiness", headers=H)
    assert item(r)["ok"] and "OpenAI-compatible gpt-4o" in item(r)["detail"]
    assert (await c.get("/api/agent/chat", headers=H)).json()["available"] is True


def test_the_phone_agent_builds_the_plugin_for_the_chosen_provider(monkeypatch):
    pytest.importorskip("livekit.agents")
    from agent import main as m
    for k in ("ANTHROPIC_API_KEY", "LLM_OPENAI_API_KEY", "LLM_OPENAI_MODEL", "LLM_PROVIDER", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match="Integrations"):
        m.build_llm({"llm": {}})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://proxy.example.com")
    a = m.build_llm({"llm": {"model": "claude-x"}})
    assert type(a).__module__.startswith("livekit.plugins.anthropic") and a.model == "claude-x"
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_OPENAI_API_KEY", "k")
    monkeypatch.setenv("LLM_OPENAI_MODEL", "gpt-4o")
    monkeypatch.setenv("LLM_OPENAI_BASE_URL", "http://localhost:11434/v1")
    o = m.build_llm({"llm": {}})
    assert type(o).__module__.startswith("livekit.plugins.openai") and o.model == "gpt-4o"
