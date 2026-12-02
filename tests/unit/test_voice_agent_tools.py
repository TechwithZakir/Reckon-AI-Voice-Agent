"""The phone agent (LiveKit) and the text chat must offer the model exactly the same tools: same names, same arguments, same required ones."""
import pytest

llm = pytest.importorskip("livekit.agents.llm")  # livekit-agents needs Python 3.12; skipped where it is not installed

from agent.crm.memory import MemoryAdapter  # noqa: E402
from agent.state_machine import CallSession  # noqa: E402
from agent.tools.core import Tools  # noqa: E402
from agent.tools.spec import TOOLS  # noqa: E402


def phone_tools():
    from agent.main import VoiceAgent

    async def sms(to, text): ...
    cs = CallSession(phone="01711000101")
    agent = VoiceAgent(Tools(MemoryAdapter(), cs, sms), cs, "instructions")
    return {s["name"]: s for s in (llm.utils.build_legacy_openai_schema(t, internally_tagged=True) for t in agent.tools)}


def kinds(schema) -> set:
    """The JSON types an argument accepts, ignoring null (an optional argument) and however the schema writer spells an enum or an optional value."""
    found = {schema["type"]} if "type" in schema else set()
    for sub in schema.get("anyOf", []) + schema.get("oneOf", []):
        found |= kinds(sub)
    if "enum" in schema and not found:
        found = {"string"}
    return found - {"null"}


def test_the_phone_agent_offers_the_same_tools_as_the_text_chat():
    phone = phone_tools()
    assert set(phone) == {t["name"] for t in TOOLS}
    for t in TOOLS:
        p = phone[t["name"]]["parameters"]
        assert set(p["properties"]) == set(t["input_schema"]["properties"]), t["name"]
        assert set(p.get("required", [])) == set(t["input_schema"]["required"]), t["name"]
        for arg, spec in t["input_schema"]["properties"].items():
            assert kinds(p["properties"][arg]) == {spec["type"]}, f"{t['name']}.{arg}"


def test_each_tool_is_described_the_same_way_to_both():
    phone = phone_tools()
    for t in TOOLS:
        assert phone[t["name"]]["description"].strip() == t["description"].strip(), t["name"]
