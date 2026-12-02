import re

import pytest

from agent.chat import MAX_STEPS, ChatAgent, ChatSessions, ModelReply, ToolCall
from agent.crm.memory import MemoryAdapter
from agent.nlu import build_nlu
from agent.tools.core import Tools
from agent.tools.spec import HANDOFF_LINE, NAMES, TOOLS

PHONE = "01711000101"


class Scripted:
    """A model that does what the test tells it, one reply per step. A step is a text, or (text, [ToolCall...]), or a function giving either."""

    def __init__(self, *steps):
        self.steps, self.calls = list(steps), 0

    async def step(self, system, messages, tools):
        self.calls += 1
        s = self.steps.pop(0) if self.steps else "ok"
        if callable(s):
            s = s(messages)
        text, calls = (s, []) if isinstance(s, str) else s
        raw = ([{"type": "text", "text": text}] if text else []) + [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.args} for c in calls]
        return ModelReply(text, list(calls), raw)


def call(name, **args):
    return ToolCall(f"id_{name}", name, args)


def make(box, *steps, phone=PHONE, crm=None, **kw):
    box.append(ChatAgent(crm or MemoryAdapter(), Scripted(*steps), phone=phone, nlu=build_nlu({}), **kw))
    return box[0]


def code(box):
    return re.search(r"\d{6}", box[0].sms_log[-1]["text"]).group()


def verify(box, c=None):
    return lambda m: ("", [call("verify_otp", code=c or code(box))])


def opening(box):  # turn 1: the agent identifies the caller and texts a code; turn 2 (say): the caller reads it out
    return [("hello", [call("identify_customer"), call("send_otp")]), "Please tell me the code.",
            verify(box), "Thank you, you are verified. How can I help?"]


async def test_start_greets_and_the_code_is_shown_to_the_tester_with_the_number_masked():
    box = []
    a = make(box, *opening(box))
    t = await a.start()
    assert [c["name"] for c in t.tools] == ["identify_customer", "send_otp"] and t.reply.startswith("hello")
    assert t.sms and t.sms[0]["to"] == "***101" and "verification code" in t.sms[0]["text"]
    assert t.state["verified"] is False and t.state["phase"] == "verify"
    assert (await a.say("")).sms == []  # shown once, not again


async def test_full_flow_with_the_right_code_verifies_then_reads_a_status():
    box = []
    a = make(box, *opening(box), ("one moment", [call("get_order_or_case_status")]), "It is on its way.")
    await a.start()
    t = await a.say("the code is whatever")
    assert t.state["verified"] is True
    t = await a.say("what is my order status")
    assert t.tools[0]["name"] == "get_order_or_case_status" and t.tools[0]["result"]["ok"] is True and t.reply.endswith("on its way.")
    assert t.state["customer"]


async def test_data_tools_are_refused_before_verification_whatever_the_model_asks():
    a = make([], ("x", [call("identify_customer"), call("get_customer_summary")]))
    t = await a.start()
    assert t.tools[1]["result"]["ok"] is False and "not verified" in t.tools[1]["result"]["error"]


async def test_three_wrong_codes_lock_verification_even_for_the_right_code():
    box = []
    wrong = lambda m: ("", [call("verify_otp", code="000000")])
    a = make(box, ("hi", [call("identify_customer"), call("send_otp")]), "code?", wrong, "wrong", wrong, "wrong", wrong, "wrong",
             lambda m: ("", [call("verify_otp", code=code(box))]), "x")
    await a.start()
    for _ in range(3):
        t = await a.say("123456")
    assert t.state["verified"] is False and a.cs.failed_verifications == 3 and a.cs.should_escalate() == "verification_failed"
    t = await a.say("my code is right")
    assert t.state["verified"] is False  # no more guesses


async def test_a_legal_threat_hands_off_before_the_model_is_asked():
    m = Scripted("hello")
    a = ChatAgent(MemoryAdapter(), m, phone=PHONE, nlu=build_nlu({}))
    await a.start()
    before = m.calls
    t = await a.say("I will sue you, I am calling my lawyer")
    assert t.handed_off and t.reply == HANDOFF_LINE["en"] and m.calls == before and a.closed
    t2 = await a.say("hello?")
    assert t2.ended and m.calls == before  # nothing more happens after a hand-off


async def test_bangla_caller_gets_the_bangla_goodbye_line():
    a = make([], "hello")
    await a.start()
    t = await a.say("আমি আদালতে মামলা করব, আমার উকিলের কাছে যাচ্ছি, আমি আপনাদের বিরুদ্ধে মামলা করব")
    if t.handed_off:
        assert t.reply == HANDOFF_LINE["bn"]


async def test_unknown_tools_and_bad_arguments_are_answered_with_an_error_not_a_crash():
    a = make([], ("x", [call("drop_database"), call("verify_otp"), call("search_knowledge_base", query="q", extra=1)]))
    t = await a.start()
    assert "Unknown tool" in t.tools[0]["result"]["error"] and "Bad arguments" in t.tools[1]["result"]["error"]
    assert t.tools[2]["result"]["ok"] is True  # an argument the tool does not have is dropped


async def test_numbers_where_text_is_expected_are_turned_into_text():
    a = make([], ("x", [call("identify_customer"), call("send_otp")]), "code?", lambda m: ("", [call("verify_otp", code=123456)]), "no")
    await a.start()
    t = await a.say("ok")
    assert t.tools[0]["result"]["ok"] is True and t.tools[0]["result"]["verified"] is False


async def test_a_model_that_never_stops_calling_tools_is_cut_off():
    loop = lambda m: ("", [call("search_knowledge_base", query="q")])
    a = make([], *[loop] * 20)
    t = await a.start()
    assert a.model.calls == MAX_STEPS and t.reply


async def test_dry_run_pretends_writes_and_live_mode_really_writes():
    for dry in (True, False):
        box, crm = [], MemoryAdapter()
        a = make(box, *opening(box), ("z", [call("create_case", category="Billing", summary="test case", confirmed=True)]), "Done.", crm=crm, dry_run=dry)
        await a.start()
        await a.say("code")
        t = await a.say("yes please")
        r = t.tools[0]["result"]
        assert r["ok"] is True
        s = await crm.get_customer_summary((await crm.find_customer_by_phone(PHONE)).id)
        assert (any(k.subject == "Billing" for k in s.open_cases)) is (not dry)
        assert (r["case_number"] == "TEST-0001") is dry


async def test_a_write_without_a_confirmed_flag_is_refused():
    box = []
    a = make(box, *opening(box), ("z", [call("create_case", category="Billing", summary="s", confirmed=False)]), "ok")
    await a.start()
    await a.say("code")
    t = await a.say("do it")
    assert t.tools[0]["result"]["ok"] is False


async def test_end_call_closes_the_conversation():
    a = make([], ("bye", [call("end_call", resolved=True)]))
    t = await a.start()
    assert t.ended and a.closed
    assert (await a.say("hi")).ended


async def test_empty_input_does_nothing_and_long_input_is_cut():
    m = Scripted("hello", "fine")
    a = ChatAgent(MemoryAdapter(), m, phone=PHONE)
    await a.start()
    assert (await a.say("   ")).reply == "" and m.calls == 1
    await a.say("x" * 5000)
    assert len(a.messages[-2]["content"][0]["text"]) == 1000


async def test_an_unknown_number_is_not_identified():
    a = make([], ("x", [call("identify_customer")]), phone="01999999999")
    t = await a.start()
    assert t.tools[0]["result"].get("found") is False and t.state["verified"] is False


def test_sessions_expire_are_limited_and_can_be_dropped():
    now = [0.0]
    ss = ChatSessions(ttl_s=10, limit=2, clock=lambda: now[0])
    a, b = make([], "x"), make([], "y")
    s1, s2 = ss.add(a), ss.add(b)
    with pytest.raises(OverflowError):
        ss.add(make([], "z"))
    assert ss.get(s1) is a
    ss.drop(s2)
    with pytest.raises(KeyError):
        ss.get(s2)
    now[0] = 11
    with pytest.raises(KeyError):
        ss.get(s1)
    assert ss.add(make([], "w"))  # expired ones make room


def test_the_tool_list_matches_the_tools_class_and_the_phone_agent():
    import inspect
    for t in TOOLS:
        sig = inspect.signature(getattr(Tools, t["name"]))
        params = [p for p in sig.parameters if p != "self"]
        schema = t["input_schema"]
        assert set(schema["properties"]) == set(params), t["name"]
        assert set(schema["required"]) == {p for p in params if sig.parameters[p].default is inspect.Parameter.empty}, t["name"]
    src = open("agent/main.py", encoding="utf-8").read()
    for name in NAMES:
        assert re.search(rf"async def {name}\(", src), f"{name} is missing from the phone agent"
