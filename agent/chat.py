"""Talk to the agent in text, with no phone, no speech vendor and no telephony: the same prompt, the same tools and rules, the same hand-off triggers.

    set ANTHROPIC_API_KEY=...
    python -m agent.chat --phone 01711000101            # a test conversation as that caller; writes to the CRM are only pretended (dry run)
    python -m agent.chat --phone 01711000101 --live     # writes really happen (to whichever CRM the config selects)

The console's "Try the agent" page uses the same ChatAgent. The model decides what to say and which tools to call; every tool call goes through
agent.tools.core.Tools, which enforces verification, read-back, ownership and limits whatever the model asks for. Texts the agent sends (the
verification code) are shown to the tester instead of going to a phone: this is a test console, not a way to get codes.
It is the quickest way to try a prompt change, a new article or a new rule, and to rehearse the scenarios before a real call exists.
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

import httpx

from .crm.base import AppointmentInfo, CaseInfo
from .state_machine import CallSession, Escalation, State
from .tools.core import Tools
from .appsettings import pick_language
from .tools.spec import HANDOFF_LINE, NAMES, TOOLS

log = logging.getLogger("chat")
ROOT = Path(__file__).parent
MAX_STEPS = 6
GREET = ("[The call has just connected. Greet the caller in Bangla, say this call is handled by an AI assistant and may be recorded, then ask how you can help.]")
OUTBOUND = "[You placed this call. Greet the person, say you are an AI assistant calling for the company and the call may be recorded, and ask whether you are speaking to the right person. Reveal no account detail until they are verified.]"


class ChatModelError(Exception):
    pass


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class ModelReply:
    text: str
    tool_calls: list[ToolCall]
    raw: list[dict]  # the model's content blocks, put back into the history as they came


class ChatModel(Protocol):
    async def step(self, system: str, messages: list[dict], tools: list[dict]) -> ModelReply: ...


class AnthropicChatModel:
    def __init__(self, api_key: str | None = None, model: str = "claude-sonnet-5-5", temperature: float = 0.3, timeout_s: float = 40.0, client: httpx.AsyncClient | None = None,
                 base_url: str = "https://api.anthropic.com") -> None:
        self.key, self.model, self.temperature = api_key or os.environ["ANTHROPIC_API_KEY"], model, temperature
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    async def step(self, system: str, messages: list[dict], tools: list[dict]) -> ModelReply:
        try:
            r = await self._client.post(f"{self.base_url}/v1/messages", headers={"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                                        json={"model": self.model, "max_tokens": 700, "temperature": self.temperature, "system": system, "tools": tools, "messages": messages})
        except httpx.HTTPError as e:
            raise ChatModelError(f"could not reach the model ({type(e).__name__})") from None
        if r.status_code != 200:
            raise ChatModelError(f"the model service answered {r.status_code}" + (" (check the language-model key on the Integrations page)" if r.status_code in (401, 403) else ""))
        blocks = r.json().get("content", [])
        return ModelReply("".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip(),
                          [ToolCall(b["id"], b["name"], b.get("input") or {}) for b in blocks if b.get("type") == "tool_use"], blocks)


def to_openai_messages(system: str, messages: list[dict]) -> list[dict]:
    """The conversation is kept in Anthropic's format (text, tool_use and tool_result blocks); an OpenAI-compatible server gets it translated."""
    out: list[dict] = [{"role": "system", "content": system}]
    for m in messages:
        c = m["content"]
        if isinstance(c, str):
            out.append({"role": m["role"], "content": c})
            continue
        if m["role"] == "assistant":
            text = "".join(b.get("text", "") for b in c if b.get("type") == "text")
            calls = [{"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}} for b in c if b.get("type") == "tool_use"]
            out.append({"role": "assistant", "content": text or None, **({"tool_calls": calls} if calls else {})})
        else:
            for b in c:
                if b.get("type") == "tool_result":
                    out.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": b.get("content") if isinstance(b.get("content"), str) else json.dumps(b.get("content"), ensure_ascii=False)})
                elif b.get("type") == "text":
                    out.append({"role": "user", "content": b["text"]})
    return out


class OpenAiChatModel:
    """The same conversation with tool calling, against any OpenAI-compatible chat-completions server."""

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com/v1", temperature: float = 0.3, timeout_s: float = 60.0, client: httpx.AsyncClient | None = None) -> None:
        self.key, self.model, self.base_url, self.temperature = api_key, model, base_url.rstrip("/"), temperature
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    async def step(self, system: str, messages: list[dict], tools: list[dict]) -> ModelReply:
        spec = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}} for t in tools]
        try:
            r = await self._client.post(f"{self.base_url}/chat/completions", headers={"Authorization": f"Bearer {self.key}", "content-type": "application/json"},
                                        json={"model": self.model, "max_tokens": 700, "temperature": self.temperature, "tools": spec, "messages": to_openai_messages(system, messages)})
        except httpx.HTTPError as e:
            raise ChatModelError(f"could not reach the model ({type(e).__name__})") from None
        if r.status_code != 200:
            raise ChatModelError(f"the model service answered {r.status_code}" + (" (check the language-model key on the Integrations page)" if r.status_code in (401, 403) else ""))
        try:
            msg = r.json()["choices"][0]["message"]
        except (KeyError, IndexError, ValueError):
            raise ChatModelError("the model service sent an answer this console cannot read") from None
        text, calls, blocks = (msg.get("content") or "").strip(), [], []
        if text:
            blocks.append({"type": "text", "text": text})
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except ValueError:
                args = {}
            if not isinstance(args, dict):
                args = {}
            calls.append(ToolCall(tc["id"], tc["function"]["name"], args))
            blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["function"]["name"], "input": args})
        return ModelReply(text, calls, blocks)


def make_chat_model(settings, temperature: float = 0.3):
    if settings.provider == "openai":
        return OpenAiChatModel(settings.api_key, settings.model, settings.base_url, temperature)
    return AnthropicChatModel(api_key=settings.api_key, model=settings.model, temperature=temperature, base_url=settings.base_url)


class DryRunCrm:
    """Reads go to the real CRM; writes are only pretended, so a test conversation leaves nothing behind."""

    def __init__(self, inner) -> None:
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def create_case(self, customer_id, category, summary, call_id): return CaseInfo("TEST", "TEST-0001", category, "New")
    async def add_case_note(self, case_id, note, call_id, customer_id): return None
    async def book_appointment(self, customer_id, action, call_id, slot_id=None, appointment_id=None):
        return AppointmentInfo("TEST", datetime.now(timezone.utc), None, "test booking", "cancelled" if action == "cancel" else "booked")
    async def log_call(self, record): return None


@dataclass
class Turn:
    reply: str
    tools: list[dict] = field(default_factory=list)
    handed_off: bool = False
    ended: bool = False
    sms: list[dict] = field(default_factory=list)
    state: dict = field(default_factory=dict)

    def public(self) -> dict:
        return {"reply": self.reply, "tools": self.tools, "handed_off": self.handed_off, "ended": self.ended, "sms": self.sms, "state": self.state}


class ChatAgent:
    def __init__(self, crm, model: ChatModel, *, phone: str, company: str = "our company", kb_search=None, nlu=None, otp_limiter=None, dry_run: bool = True,
                 outbound: bool = False, esc: Escalation | None = None, prompt_extra: str = "", gate: tuple[str, str] | None = None,
                 languages=("bn", "en"), default_language: str = "bn") -> None:
        self.languages, self.default_language = tuple(languages), default_language
        self.sms_outbox: list[dict] = []  # texts not yet shown to the tester
        self.sms_log: list[dict] = []  # every text of this conversation

        async def send_sms(to: str, text: str) -> None:
            m = {"to": f"***{''.join(c for c in to if c.isdigit())[-3:]}", "text": text}
            self.sms_outbox.append(m)
            self.sms_log.append(m)
        self.cs = CallSession(phone=phone, direction="outbound" if outbound else "inbound", esc=esc or Escalation())
        self.tools = Tools(DryRunCrm(crm) if dry_run else crm, self.cs, send_sms, kb_search=kb_search, nlu=nlu, otp_limiter=otp_limiter)
        self.model, self.dry_run, self.outbound = model, dry_run, outbound
        text = (ROOT / "prompts" / "system.md").read_text(encoding="utf-8").replace("{{company}}", company)
        self.system = text + prompt_extra + "\nYou are being tested in a text chat window: write what you would say aloud, without markdown.\n"
        self.messages: list[dict] = []
        self.closed = False
        self.gate = gate  # ("message", text) or ("handoff", text): what a call outside business hours does before the model is involved

    # ---- one tool call, through the rules in Tools
    async def _run_tool(self, call: ToolCall) -> dict:
        if call.name not in NAMES:
            return {"ok": False, "error": f"Unknown tool {call.name}."}
        fn = getattr(self.tools, call.name)
        params = inspect.signature(fn).parameters
        args = {k: (str(v) if params[k].annotation in (str, "str") and not isinstance(v, str) else v) for k, v in call.args.items() if k in params}
        try:
            inspect.signature(fn).bind(**args)
        except TypeError as e:
            return {"ok": False, "error": f"Bad arguments: {e}"}
        try:
            return await fn(**args)
        except Exception:  # noqa: BLE001 - a bug in one tool must not end the conversation
            log.exception("tool %s failed", call.name)
            return {"ok": False, "error": "tool_error"}

    def _state(self) -> dict:
        c = self.cs
        return {"phase": c.state.value, "verified": c.verified, "customer": c.customer.name if c.customer else None, "sentiment": c.sentiment, "intent": c.intent,
                "intent_confidence": c.intent_confidence, "writes": c.writes, "outcome": c.outcome, "transcript_turns": len(c.transcript), "dry_run": self.dry_run}

    async def _converse(self) -> Turn:
        """Let the model speak and call tools until it has something to say to the caller."""
        shown, said = [], ""
        for _ in range(MAX_STEPS):
            r = await self.model.step(self.system, self.messages, TOOLS)
            self.messages.append({"role": "assistant", "content": r.raw or [{"type": "text", "text": r.text}]})
            said = (said + " " + r.text).strip() if r.text else said
            if not r.tool_calls:
                break
            results = []
            for call in r.tool_calls:
                out = await self._run_tool(call)
                shown.append({"name": call.name, "args": call.args, "result": out})
                results.append({"type": "tool_result", "tool_use_id": call.id, "content": json.dumps(out, ensure_ascii=False, default=str)})
            self.messages.append({"role": "user", "content": results})
            if self.cs.state in (State.HANDOFF, State.CLOSE):
                break
        else:
            said = said or "Sorry, I could not finish that. Let me connect you to a colleague."
        if said:
            self.cs.agent_turn(said)
        if self.cs.state == State.HANDOFF:
            self.closed = True
        ended = self.cs.state == State.CLOSE
        self.closed = self.closed or ended
        sms, self.sms_outbox = self.sms_outbox, []
        return Turn(said, shown, self.cs.state == State.HANDOFF, ended, sms, self._state())

    async def start(self) -> Turn:
        if self.gate and not self.outbound:  # closed, and the policy answers without the model, exactly as on a call
            kind, text = self.gate
            self.cs.agent_turn(text)
            if kind == "handoff":
                await self.tools.handoff_to_human("after_hours")
            else:
                await self.tools.end_call(False)
            self.closed = True
            return Turn(text, [], kind == "handoff", kind != "handoff", [], self._state())
        self.messages = [{"role": "user", "content": OUTBOUND if self.outbound else GREET}]
        return await self._converse()

    async def say(self, text: str) -> Turn:
        text = (text or "").strip()[:1000]
        if self.closed:
            return Turn("This conversation has ended. Start a new one.", handed_off=self.cs.state == State.HANDOFF, ended=True, state=self._state())
        if not text:
            return Turn("", state=self._state())
        last = next((x["text"] for x in reversed(self.cs.transcript) if x["who"] == "agent"), "")
        reason = await self.tools.after_caller_turn(text, handoff=False, last_agent_line=last)
        if reason:  # a hard trigger: no model involved, one fixed line, then the transfer (the same as on a call)
            line = HANDOFF_LINE[pick_language(self.languages, self.default_language, text)]
            self.cs.agent_turn(line)
            await self.tools.handoff_to_human(reason)
            self.closed = True
            return Turn(line, [{"name": "handoff_to_human", "args": {"reason": reason}, "result": {"ok": True, "transfer": True}}], True, False, [], self._state())
        self.messages.append({"role": "user", "content": [{"type": "text", "text": text}]})
        return await self._converse()


class ChatSessions:
    """Open test conversations, kept in this process for a while. With several API processes, a conversation continues only on the process that started it."""

    def __init__(self, ttl_s: float = 1800, limit: int = 50, clock=time.monotonic) -> None:
        self.ttl_s, self.limit, self.clock, self._s = ttl_s, limit, clock, {}

    def add(self, agent: ChatAgent) -> str:
        now = self.clock()
        self._s = {k: v for k, v in self._s.items() if now - v[0] < self.ttl_s}
        if len(self._s) >= self.limit:
            raise OverflowError("too many open test conversations")
        sid = secrets.token_urlsafe(12)
        self._s[sid] = (now, agent)
        return sid

    def get(self, sid: str) -> ChatAgent:
        now, item = self.clock(), self._s.get(sid)
        if not item or now - item[0] >= self.ttl_s:
            self._s.pop(sid, None)
            raise KeyError(sid)
        self._s[sid] = (now, item[1])
        return item[1]

    def drop(self, sid: str) -> None:
        self._s.pop(sid, None)


class ChatFactory:
    """Makes test conversations. It reads the language-model settings each time (they may be saved on the Integrations page after the server started), and takes the
    live console settings as an argument so a conversation behaves like a call that starts now."""

    def __init__(self, cfg: dict, crm, kb_search=None, otp_limiter=None) -> None:
        self.cfg, self.crm, self.kb_search, self.otp_limiter = cfg, crm, kb_search, otp_limiter
        self._model = None
        self._sig: tuple | None = None

    def ready(self) -> bool:
        from . import llmconfig
        return llmconfig.resolve(None, self.cfg.get("llm")) is not None

    def not_ready_message(self) -> str:
        from . import llmconfig
        return llmconfig.not_ready_message(None, self.cfg.get("llm")) or "The language model is not set up."

    def __call__(self, phone: str, dry_run: bool = True, outbound: bool = False, settings: dict | None = None) -> ChatAgent:
        from . import llmconfig
        from .appsettings import DEFAULTS, call_language, closed_message, closed_now, enabled_languages, escalation_from, prompt_extras, validate
        from .nlu import build_nlu
        from .tools.spec import HANDOFF_LINE
        st = llmconfig.resolve(None, self.cfg.get("llm"))
        if st is None:
            raise ChatModelError(self.not_ready_message())
        sig = (st.provider, st.base_url, st.model, st.api_key)
        if sig != self._sig:
            self._sig, self._model = sig, make_chat_model(st, self.cfg.get("llm", {}).get("temperature", 0.3))
        s = settings or validate(DEFAULTS)
        closed, lang = closed_now(s) and not outbound, call_language(s)
        gate = ("message", closed_message(s, lang)) if closed and s["hours"]["after_hours"] == "message" else ("handoff", HANDOFF_LINE[lang]) if closed and s["hours"]["after_hours"] == "handoff" else None
        return ChatAgent(self.crm, self._model, phone=phone, company=self.cfg.get("company", "our company"), kb_search=self.kb_search, nlu=build_nlu(self.cfg),
                         otp_limiter=self.otp_limiter, dry_run=dry_run, outbound=outbound, esc=escalation_from(s), prompt_extra=prompt_extras(s, closed=closed), gate=gate,
                         languages=enabled_languages(s), default_language=lang)


def build_chat_factory(cfg: dict, crm, kb_search=None, otp_limiter=None) -> ChatFactory:
    return ChatFactory(cfg, crm, kb_search, otp_limiter)


async def repl(make, phone: str, dry_run: bool) -> None:
    agent = make(phone, dry_run)

    def show(t: Turn) -> None:
        for c in t.tools:
            print(f"   [tool] {c['name']}({', '.join(f'{k}={v!r}' for k, v in c['args'].items())}) -> {json.dumps(c['result'], ensure_ascii=False)[:200]}")
        for m in t.sms:
            print(f"   [SMS to {m['to']}] {m['text']}")
        print(f"Agent: {t.reply}\n" if t.reply else "")
        if t.handed_off:
            print("   [the call would now be transferred to a person]\n")
        if t.ended:
            print("   [the call ended]\n")
    print(f"Test call as {phone} ({'dry run: writes are only pretended' if dry_run else 'LIVE: writes really happen'}). Type /quit to stop.\n")
    t = await agent.start()
    show(t)
    while not agent.closed:
        try:
            line = input("You: ")
        except (EOFError, KeyboardInterrupt):
            break
        if line.strip() in ("/quit", "/q"):
            break
        show(await agent.say(line))
    print("state:", json.dumps(agent._state(), ensure_ascii=False))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--phone", default="01711000101", help="the number the test caller rings from (a customer's number, or any other)")
    ap.add_argument("--live", action="store_true", help="really write to the CRM instead of pretending")
    a = ap.parse_args()
    from .config import load_config
    from .crm import build_adapter
    from .rag import build_kb_search
    cfg = load_config()
    make = build_chat_factory(cfg, build_adapter(cfg["crm"]), build_kb_search(cfg))
    if not make.ready():
        print(make.not_ready_message() + ", or set ANTHROPIC_API_KEY, to talk to the agent.")
        return 2
    asyncio.run(repl(make, a.phone, not a.live))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
