"""LiveKit Agents entrypoint. NOT yet run against a live LiveKit server: verify against the livekit-agents version you pin.

Run:  python -m agent.main dev      (local, console/dev)   |   python -m agent.main start   (production worker)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from livekit import agents
from livekit.agents import Agent, AgentSession, JobContext, StopResponse, WorkerOptions, cli, function_tool
from livekit.plugins import silero
from livekit.plugins.turn_detector.multilingual import MultilingualModel

from .appsettings import call_language, closed_message, closed_now, enabled_languages, escalation_from, pick_language, prompt_extras, speech_config
from .appstore import build_app_store
from .config import load_config
from .integrations import Integrations, SecretBox
from .live import build_live
from .crm import build_adapter
from .flags import KILL_SWITCH, build_flags
from .handoff import build_transfer
from .metrics import LatencyTracker, add_usage
from .nlu import build_nlu
from .otp_limit import build_otp_limiter
from .rag import build_kb_search
from .sms import build_sms
from .crm.base import CallRecord
from .speech.stream import speakable
from .speech.stt import build_stt
from .speech.tts import build_tts
from .state_machine import CallSession
from .tools.spec import BUSY_LINE, HANDOFF_LINE, TIME_LIMIT_LINE
from .tools.core import Tools

log = logging.getLogger("voice-agent")
ROOT = Path(__file__).parent


def build_llm(cfg: dict):
    """The language model chosen on the Integrations page: Anthropic, or any OpenAI-compatible server (agent.llmconfig)."""
    from . import llmconfig
    st = llmconfig.resolve(None, cfg.get("llm"))
    if st is None:
        raise RuntimeError(llmconfig.not_ready_message(None, cfg.get("llm")) or "the language model is not set up")
    temperature = cfg.get("llm", {}).get("temperature", 0.3)
    if st.provider == "openai":
        from livekit.plugins import openai
        return openai.LLM(model=st.model, api_key=st.api_key, base_url=st.base_url, temperature=temperature)
    from livekit.plugins import anthropic
    return anthropic.LLM(model=st.model, api_key=st.api_key, base_url=st.base_url, temperature=temperature)


MIN_TRANSCRIPT_CONFIDENCE = 0.5  # below this the speech recogniser was not sure what it heard: counts as a misunderstanding


class VoiceAgent(Agent):
    def __init__(self, tools: Tools, session_state: CallSession, instructions: str, languages=("bn", "en"), default_language: str = "bn") -> None:
        super().__init__(instructions=instructions)
        self.t, self.cs, self.languages, self.default_language = tools, session_state, tuple(languages), default_language

    async def tts_node(self, text, model_settings):
        """Numbers, amounts and dates are spelled out the way they are spoken before the voice reads them."""
        return Agent.default.tts_node(self, speakable(text), model_settings)

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        """Runs after every caller turn, before the model answers: records it, reads sentiment and intent, and hands off on a hard trigger."""
        text = new_message.text_content or ""
        conf = getattr(new_message, "transcript_confidence", None)
        understood = len(text.strip()) >= 2 and (conf is None or conf >= MIN_TRANSCRIPT_CONFIDENCE)
        last = next((x["text"] for x in reversed(self.cs.transcript) if x["who"] == "agent"), "")
        reason = await self.t.after_caller_turn(text, understood=understood, handoff=False, last_agent_line=last)
        if reason:
            if self.cs.state.value != "handoff":
                await self.session.say(HANDOFF_LINE[pick_language(self.languages, self.default_language, text)], allow_interruptions=False)
                await self.t.handoff_to_human(reason)
            raise StopResponse()  # the model must not also answer this turn

    @function_tool
    async def identify_customer(self) -> dict:
        """Look up the caller by the phone number they are calling from. Call once at the start."""
        return await self.t.identify_customer()

    @function_tool
    async def send_otp(self) -> dict:
        """Send a 6-digit code by SMS to the number on file."""
        return await self.t.send_otp()

    @function_tool
    async def verify_otp(self, code: str) -> dict:
        """Check the code the caller reads out."""
        return await self.t.verify_otp(code)

    @function_tool
    async def get_customer_summary(self) -> dict:
        """Open cases and upcoming appointments for the verified caller."""
        return await self.t.get_customer_summary()

    @function_tool
    async def get_order_or_case_status(self, reference: str | None = None) -> dict:
        """Status of an order or case. Omit reference for the most recent."""
        return await self.t.get_order_or_case_status(reference)

    @function_tool
    async def create_case(self, category: str, summary: str, confirmed: bool) -> dict:
        """Create a case. Set confirmed=true only after reading the details back and hearing a clear yes."""
        return await self.t.create_case(category, summary, confirmed)

    @function_tool
    async def add_case_note(self, case_number: str, note: str, confirmed: bool) -> dict:
        """Add a note to one of the caller's open cases. Needs a read-back and a yes."""
        return await self.t.add_case_note(case_number, note, confirmed)

    @function_tool
    async def list_available_slots(self, service: str, date_from: str, date_to: str) -> dict:
        """Free appointment slots between two ISO dates (YYYY-MM-DD)."""
        return await self.t.list_available_slots(service, date_from, date_to)

    @function_tool
    async def book_or_reschedule_appointment(self, action: str, confirmed: bool, slot_id: str | None = None,
                                             appointment_id: str | None = None) -> dict:
        """action is book, reschedule or cancel. Needs a read-back and a yes."""
        return await self.t.book_or_reschedule_appointment(action, confirmed, slot_id, appointment_id)

    @function_tool
    async def search_knowledge_base(self, query: str) -> dict:
        """Search company policy and FAQ. If no passages come back, say you are not sure and offer a human."""
        return await self.t.search_knowledge_base(query)

    @function_tool
    async def handoff_to_human(self, reason: str) -> dict:
        """Transfer to a human agent. Use for refunds, exceptions, complaints, legal, or when stuck."""
        return await self.t.handoff_to_human(reason)

    @function_tool
    async def record_satisfaction(self, score: int) -> dict:
        """Save the caller's rating of this call, from 1 (poor) to 5 (excellent). Only after asking them once."""
        return await self.t.record_satisfaction(score)

    @function_tool
    async def end_call(self, resolved: bool = True) -> dict:
        """End the call after the caller confirms they need nothing else."""
        return await self.t.end_call(resolved)


async def wait_until_answered(ctx: JobContext, participant, timeout_s: float = 60.0) -> bool:
    """A SIP callee joins the room as soon as the call is placed (sip.callStatus "dialing"); the greeting must wait for "active"."""
    status = lambda p: p.attributes.get("sip.callStatus")  # noqa: E731
    if status(participant) == "active":
        return True
    done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()

    def on_change(_changed, p) -> None:
        if p.identity == participant.identity and not done.done() and status(p) in ("active", "hangup"):
            done.set_result(status(p) == "active")

    ctx.room.on("participant_attributes_changed", on_change)
    try:
        return await asyncio.wait_for(done, timeout_s)
    except asyncio.TimeoutError:
        return False
    finally:
        ctx.room.off("participant_attributes_changed", on_change)


async def entrypoint(ctx: JobContext) -> None:
    cfg = load_config(os.environ.get("TENANT_CONFIG", ROOT.parent / "config" / "demo-co.yaml"))  # the same file wherever the worker is started from
    await ctx.connect()
    meta = json.loads(ctx.job.metadata or "{}")  # set by the dialer for outbound calls
    outbound = meta.get("direction") == "outbound"
    participant = await ctx.wait_for_participant()
    if outbound and not await wait_until_answered(ctx, participant):
        log.info("outbound call %s was not answered; ending the job", meta.get("call_id"))
        ctx.shutdown()
        return
    phone = meta.get("to", "") if outbound else (participant.attributes.get("sip.phoneNumber", "") or meta.get("phone", ""))  # LiveKit SIP sets this on inbound calls; a browser voice test names the number itself
    from .db import PgPool
    shared = PgPool(timeout_s=3.0) if cfg.get("data", {}).get("source", "memory") == "postgres" else None  # one connection pool for the whole call
    store = build_app_store(shared)
    try:
        await Integrations(store, SecretBox()).apply()  # keys entered on the console's Integrations page
        S = await store.current()  # the settings version that is live when this call starts
    except Exception:  # noqa: BLE001 - a settings outage must not stop a call: fall back to the defaults
        log.exception("could not read the console settings; using the defaults")
        from .appsettings import DEFAULTS, validate
        S = validate(DEFAULTS)
    cs = CallSession(phone=phone, language=cfg["languages"][0], direction="outbound" if outbound else "inbound",
                     restricted=bool(meta.get("restricted")), **({"call_id": meta["call_id"]} if meta.get("call_id") else {}), esc=escalation_from(S))
    crm = build_adapter(cfg["crm"], sync=cfg.get("sync", {}).get("enabled", False))
    if meta.get("test") and meta.get("dry_run", True):  # a voice test from the console: cases, notes and bookings are only pretended
        from .chat import DryRunCrm
        crm = DryRunCrm(crm)
    live = build_live(shared)
    closed = closed_now(S) and not outbound  # outside business hours (outbound calls follow their own calling hours)
    lang = call_language(S)  # the language a call starts in: the default when it is switched on, otherwise the one that is
    on_langs = enabled_languages(S)
    lname = {"bn": "Bangla", "en": "English"}[lang]
    kill = await build_flags(cfg, shared).is_on(KILL_SWITCH)  # an admin routed every new call to humans
    kb_search = build_kb_search(cfg, shared)
    warm = asyncio.create_task(kb_search.warm())  # passages are loaded while the greeting plays, not during the first question
    tools = Tools(crm, cs, build_sms(cfg.get("sms", {})), kb_search=kb_search, nlu=build_nlu(cfg), otp_limiter=build_otp_limiter(cfg, shared),
                  transfer=build_transfer(ctx.api, ctx.room.name, participant.identity, cfg.get("handoff", {}).get("transfer_to")))
    prompt = (ROOT / "prompts" / "system.md").read_text(encoding="utf-8").replace("{{company}}", cfg.get("company", "our company")) + prompt_extras(S, closed=closed)
    if outbound:
        prompt += "\n" + (ROOT / "prompts" / "outbound.md").read_text().replace("{{first_name}}", meta.get("first_name") or "").replace("{{company}}", cfg.get("company", "our company"))

    session = AgentSession(
        vad=ctx.proc.userdata.get("vad") or silero.VAD.load(),
        stt=build_stt(speech_config(cfg, S)),
        llm=build_llm(cfg),
        tts=build_tts(speech_config(cfg, S)),
        turn_handling={  # livekit-agents 1.9: the older turn_detection / min_endpointing_delay / preemptive_generation arguments are deprecated
            "turn_detection": MultilingualModel(),
            "endpointing": {"min_delay": S["fluency"]["endpointing_ms"] / 1000},
            "interruption": {"min_duration": S["fluency"]["barge_in_ms"] / 1000},
            "preemptive_generation": {"enabled": True},
        },
    )

    voice = VoiceAgent(tools, cs, prompt, on_langs, lang)

    def push_live() -> None:  # the console's Live calls page: who, intent, sentiment, the last turns and the room (for call controls)
        asyncio.get_running_loop().create_task(live.upsert(  # noqa: RUF006
            cs.call_id, cs.customer.name if cs.customer else "Unknown caller", cs.intent or "—", cs.sentiment or 0.0, cs.paused,
            [{"who": x["who"], "text": x["text"][:300], "t": x.get("t", 0)} for x in cs.transcript[-14:]], ctx.room.name))

    async def finish() -> None:
        rec = CallRecord(
            call_id=cs.call_id, started_at=cs.started_at,
            duration_s=int((datetime.now(timezone.utc) - cs.started_at).total_seconds()),
            caller_phone=phone, customer_id=cs.customer.id if cs.customer else None, language=cs.language,
            outcome=cs.outcome, intent=cs.intent, sentiment=cs.sentiment, handoff_reason=cs.handoff_reason,
            tools_used=cs.tools_used, direction=cs.direction, transcript=cs.transcript, stats=cs.stats(),
        )
        for delay in (0, 2, 10):  # async log with retry; a failure here must never touch the live call
            try:
                await asyncio.sleep(delay)
                await crm.log_call(rec)
                break
            except Exception:  # noqa: BLE001
                log.exception("log_call failed (attempt delay=%s)", delay)
        warm.cancel()
        await live.remove(cs.call_id)
        await crm.aclose()
        if shared:
            await shared.close()

    @ctx.room.on("data_received")
    def _on_control(pkt) -> None:  # takeover from the console: pause_agent / resume_agent (verify against your livekit version)
        if getattr(pkt, "topic", "") != "control":
            return
        try:
            msg = json.loads(pkt.data)
        except ValueError:
            return
        if msg.get("cmd") == "whisper" and str(msg.get("text", "")).strip():  # a supervisor's note: the agent reads it before its next reply; the caller never hears it
            note = str(msg["text"]).strip()[:500]

            async def inject() -> None:
                chat = voice.chat_ctx.copy()
                chat.add_message(role="system", content=f"A supervisor sent you this note. The caller cannot hear it. Take it into account in your next reply: {note}")
                await voice.update_chat_ctx(chat)
            asyncio.get_running_loop().create_task(inject())  # noqa: RUF006
            return
        if msg.get("cmd") in ("pause_agent", "resume_agent"):
            cs.paused = msg["cmd"] == "pause_agent"
            push_live()
            try:
                session.input.set_audio_enabled(not cs.paused)
                if cs.paused:
                    session.interrupt()
            except AttributeError:
                log.warning("this livekit-agents version lacks session.input.set_audio_enabled; pause is prompt-level only")

    latency = LatencyTracker(cs.turn_latency_s.append)
    session.on("metrics_collected", lambda ev: (latency.feed(ev.metrics), add_usage(cs.usage, ev.metrics)))

    def on_error(ev) -> None:  # provider failures are counted with the call and become an alert
        from livekit.agents import llm as lk_llm, stt as lk_stt, tts as lk_tts
        kind = "stt" if isinstance(ev.source, lk_stt.STT) else "tts" if isinstance(ev.source, lk_tts.TTS) else "llm" if isinstance(ev.source, lk_llm.LLM) else "other"
        cs.speech_errors[kind] = cs.speech_errors.get(kind, 0) + 1
    session.on("error", on_error)

    def on_item(ev) -> None:  # what the agent said goes into the transcript (the caller's side is recorded in on_user_turn_completed)
        item = ev.item
        if getattr(item, "role", None) == "assistant" and getattr(item, "text_content", None):
            cs.agent_turn(item.text_content)
        push_live()
    session.on("conversation_item_added", on_item)

    ctx.add_shutdown_callback(finish)
    await session.start(room=ctx.room, agent=voice)
    if kill:  # no model involved: say one fixed line and transfer
        await session.say("আমি এখন আপনাকে আমাদের একজন সহকর্মীর সাথে যুক্ত করছি। অনুগ্রহ করে একটু অপেক্ষা করুন।", allow_interruptions=False)
        await tools.handoff_to_human("kill_switch")
        return
    if not outbound:  # calls that must not reach the model: the line is full, or the company is closed and the policy says so
        cap = S["routing"]["max_concurrent"]
        if cap and await live.count(exclude=cs.call_id) >= cap:
            await session.say(BUSY_LINE[lang], allow_interruptions=False)
            await tools.end_call(False)
            ctx.shutdown()
            return
        if closed and S["hours"]["after_hours"] == "message":
            await session.say(closed_message(S, lang), allow_interruptions=False)
            await tools.end_call(False)
            ctx.shutdown()
            return
        if closed and S["hours"]["after_hours"] == "handoff":
            await session.say(HANDOFF_LINE[lang], allow_interruptions=False)
            await tools.handoff_to_human("after_hours")
            return
    if S["recording"]["enabled"]:  # the call is recorded to your storage bucket; a failure here never touches the call
        async def record() -> None:
            from .recording import build_store, note_recording, start_egress
            bucket = build_store()
            if bucket is None:
                log.warning("recording is switched on but the storage settings are incomplete: this call is not recorded")
                return
            try:
                egress_id = await start_egress(ctx.api, ctx.room.name, cs.call_id, bucket)
                if shared is not None:
                    await note_recording(shared, cs.call_id, egress_id)
            except Exception:  # noqa: BLE001
                log.exception("could not start recording call %s", cs.call_id)
        asyncio.create_task(record())  # noqa: RUF006
    limit = S["routing"]["max_call_minutes"]
    if limit:
        async def time_limit() -> None:  # a call that runs past the limit is offered to a person
            await asyncio.sleep(limit * 60)
            if cs.state.value not in ("handoff", "close") and not cs.paused:
                await session.say(TIME_LIMIT_LINE[lang], allow_interruptions=False)
                await tools.handoff_to_human("time_limit")
        limit_task = asyncio.create_task(time_limit())
        ctx.add_shutdown_callback(lambda: limit_task.cancel())
    if outbound:
        await session.generate_reply(instructions=f"You placed this call. In {lname}, greet, say you are an AI assistant calling for the company and the call may be recorded, "
                                                  "and ask whether you are speaking to the right person. Do not reveal any account detail until they are verified.")
    else:
        await session.generate_reply(instructions=f"Greet the caller in {lname}, say this call is handled by an AI assistant and may be recorded, then ask how you can help.")


def prewarm(proc: agents.JobProcess) -> None:
    """Runs once when a worker process starts, before any call: load the voice-activity model here instead of during a caller's greeting."""
    proc.userdata["vad"] = silero.VAD.load()


if __name__ == "__main__":
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, prewarm_fnc=prewarm, agent_name="voice-agent"))  # explicit dispatch: the dialer and SIP dispatch rules name this agent
