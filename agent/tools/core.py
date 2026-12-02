"""Framework-independent tool implementations. Each returns a short dict the LLM can speak from.

Rules enforced here, in code, not just in the prompt:
- verification gate and write limit (CallSession.allowed)
- ownership: every id the LLM passes is checked against the verified customer
- CRM failures become {"ok": False, "error": ...}, counted toward escalation, never raised into the call
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
from datetime import date
from typing import Awaitable, Callable

from ..crm.base import CrmAdapter, CrmAmbiguous, CrmError, CrmNotFound
from ..state_machine import CallSession, State

SmsSender = Callable[[str, str], Awaitable[None]]
log = logging.getLogger("tools")


class Tools:
    def __init__(self, crm: CrmAdapter, session: CallSession, send_sms: SmsSender, kb_search=None, otp_secret: bytes | None = None,
                 transfer: Callable[[], Awaitable[None]] | None = None, nlu=None, otp_limiter=None):
        self.crm, self.s, self.send_sms, self.kb_search = crm, session, send_sms, kb_search
        self.otp_limiter = otp_limiter  # agent.otp_limit: codes per phone number across calls; None means only the per-call limit applies
        self.nlu = nlu  # agent.nlu.Nlu: sentiment and intent of each caller turn; None leaves both unset
        self._background: set = set()
        self.transfer = transfer  # connects the caller to a person (SIP transfer); None in tests and development
        self._secret = otp_secret or secrets.token_bytes(16)
        self._otp_hash: str | None = None

    # ---- gate + failure handling ----
    async def _run(self, name: str, fn, *, write: bool = False):
        ok, why = self.s.allowed(name)
        if not ok:
            return {"ok": False, "error": why}
        try:
            out = await fn()
        except CrmAmbiguous:
            self.s.mark_tool(name, failed=True)
            return {"ok": False, "error": "ambiguous_customer", "hint": "Do not guess. Offer a human agent."}
        except CrmNotFound:
            return {"ok": False, "error": "not_found"}
        except CrmError as exc:
            self.s.mark_tool(name, failed=True)
            return {"ok": False, "error": "crm_unavailable", "detail": type(exc).__name__}
        self.s.mark_tool(name, write=write)
        return {"ok": True, **out}

    # ---- identify + verify ----
    async def identify_customer(self) -> dict:
        async def go():
            c = await self.crm.find_customer_by_phone(self.s.phone)
            if not c:
                return {"found": False}
            self.s.customer = c
            self.s.state = State.VERIFY
            first = c.name.split()[0] if c.name else ""
            return {"found": True, "first_name": first, "needs_verification": True}  # no other PII before OTP
        return await self._run("identify_customer", go)

    def _hash(self, code: str) -> str:
        return hmac.new(self._secret, f"{self.s.call_id}:{code}".encode(), hashlib.sha256).hexdigest()

    async def send_otp(self) -> dict:
        ok, _ = self.s.allowed("send_otp")
        if ok and self.s.otp_sends >= self.s.esc.max_otp_sends:
            return {"ok": False, "error": "Too many codes were sent on this call. Offer a human agent."}

        number = (self.s.customer.phone if self.s.customer else None) or self.s.phone
        ticket = None
        if ok and self.otp_limiter:  # take a slot first: the limit is per phone number, over all calls
            try:
                ticket = await self.otp_limiter.acquire(number)
            except CrmError:
                self.s.mark_tool("send_otp", failed=True)
                return {"ok": False, "error": "crm_unavailable"}
            if not ticket:  # a Denied: the number is over its allowance, or the whole system is
                log.warning("verification code refused (%s limit) for ***%s", getattr(ticket, "scope", "number"), "".join(c for c in number if c.isdigit())[-3:])
                if getattr(ticket, "scope", "number") == "global":
                    return {"ok": False, "error": "Verification codes are temporarily unavailable. Offer a human agent."}
                return {"ok": False, "error": "Too many verification codes were sent to this number recently. Offer a human agent."}
            ticket = str(ticket)

        async def go():
            code = f"{secrets.randbelow(10**6):06d}"
            self._otp_hash = self._hash(code)
            await self.send_sms(number, f"Your verification code is {code}")
            self.s.otp_sent = True
            self.s.otp_sends += 1
            return {"sent": True}
        result = await self._run("send_otp", go)
        if ticket is not None and not result.get("ok"):  # nothing was texted: give the slot back
            try:
                await self.otp_limiter.release(ticket)
            except CrmError:
                log.warning("could not give back a verification slot")
        return result

    async def verify_otp(self, code: str) -> dict:
        ok, why = self.s.allowed("verify_otp")
        if not ok:
            return {"ok": False, "error": why}
        if self.s.failed_verifications >= self.s.esc.max_failed_verifications:  # locked: no more guesses at a 6-digit code
            return {"ok": False, "error": "Too many wrong codes. Hand off to a human agent."}
        if not self._otp_hash:
            return {"ok": False, "error": "No code was sent yet."}
        digits = "".join(ch for ch in code if ch.isdigit())
        if hmac.compare_digest(self._hash(digits), self._otp_hash):
            self.s.verified = True
            self.s.state = State.INTENT
            self._otp_hash = None
            self.s.mark_tool("verify_otp")
            return {"ok": True, "verified": True}
        self.s.failed_verifications += 1
        self.s.mark_tool("verify_otp")
        left = self.s.esc.max_failed_verifications - self.s.failed_verifications
        return {"ok": True, "verified": False, "attempts_left": max(left, 0)}

    # ---- reads ----
    async def get_customer_summary(self) -> dict:
        async def go():
            if self.s.summary is None:  # cached for the whole call
                self.s.summary = await self.crm.get_customer_summary(self.s.customer.id)  # type: ignore[union-attr]
            sm = self.s.summary
            return {
                "name": sm.customer.name, "tier": sm.customer.tier,
                "open_cases": [{"number": k.number, "subject": k.subject, "status": k.status} for k in sm.open_cases],
                "upcoming": [{"id": a.id, "start": a.start.isoformat(), "service": a.service} for a in sm.upcoming],
            }
        return await self._run("get_customer_summary", go)

    async def get_order_or_case_status(self, reference: str | None = None) -> dict:
        async def go():
            r = await self.crm.get_order_or_case(self.s.customer.id, reference)  # type: ignore[union-attr]
            if not r:
                return {"found": False}
            return {"found": True, "kind": r.kind, "reference": r.reference, "status": r.status,
                    "next_step": r.next_step, "summary": r.spoken_summary}
        return await self._run("get_order_or_case_status", go)

    async def list_available_slots(self, service: str, date_from: str, date_to: str) -> dict:
        async def go():
            slots = await self.crm.list_slots(service, date.fromisoformat(date_from), date.fromisoformat(date_to))
            return {"slots": [{"slot_id": x.id, "start": x.start.isoformat(), "end": x.end.isoformat()} for x in slots[:4]]}
        return await self._run("list_available_slots", go)

    # ---- writes (caller must have read details back and heard "yes"; enforced via confirmed flag) ----
    async def create_case(self, category: str, summary: str, confirmed: bool) -> dict:
        if not confirmed:
            return {"ok": False, "error": "Read the details back and get a yes first."}
        async def go():
            k = await self.crm.create_case(self.s.customer.id, category, summary, self.s.call_id)  # type: ignore[union-attr]
            self.s.summary = None
            return {"case_number": k.number, "status": k.status}
        return await self._run("create_case", go, write=True)

    async def add_case_note(self, case_number: str, note: str, confirmed: bool) -> dict:
        if not confirmed:
            return {"ok": False, "error": "Read the details back and get a yes first."}
        async def go():
            sm = self.s.summary or await self.crm.get_customer_summary(self.s.customer.id)  # type: ignore[union-attr]
            case = next((k for k in sm.open_cases if k.number.lstrip("0") == case_number.lstrip("0")), None)
            if not case:
                raise CrmNotFound(case_number)  # only this customer's own open cases are addressable
            await self.crm.add_case_note(case.id, note, self.s.call_id, self.s.customer.id)  # type: ignore[union-attr]
            return {"added": True}
        return await self._run("add_case_note", go, write=True)

    async def book_or_reschedule_appointment(self, action: str, confirmed: bool, slot_id: str | None = None,
                                             appointment_id: str | None = None) -> dict:
        if action not in ("book", "reschedule", "cancel"):
            return {"ok": False, "error": "action must be book, reschedule or cancel"}
        if not confirmed:
            return {"ok": False, "error": "Read the details back and get a yes first."}
        async def go():
            a = await self.crm.book_appointment(self.s.customer.id, action, self.s.call_id, slot_id, appointment_id)  # type: ignore[union-attr]
            self.s.summary = None
            return {"appointment_id": a.id, "start": a.start.isoformat(), "status": a.status}
        return await self._run("book_or_reschedule_appointment", go, write=True)

    # ---- knowledge, handoff, end ----
    async def search_knowledge_base(self, query: str) -> dict:
        ok, why = self.s.allowed("search_knowledge_base")
        if not ok:  # for example a person has taken over the call
            return {"ok": False, "error": why}
        if not self.kb_search:
            return {"ok": True, "passages": []}
        passages = await self.kb_search(query)
        self.s.mark_tool("search_knowledge_base")
        return {"ok": True, "passages": passages[:4]}  # empty list => abstain, do not improvise

    async def after_caller_turn(self, text: str, *, understood: bool = True, sentiment: float | None = None, handoff: bool = True,
                                last_agent_line: str = "") -> str | None:
        """Call once per caller turn from the runtime. Records the turn, reads its sentiment and intent (instantly from word lists; a
        language model, if configured, improves the answer in the background for the next turn) and, when a hard escalation trigger fires
        (failed verification, tool failures, repeated misunderstandings, negative sentiment, legal words), hands off.
        Returns the reason, or None when the call can continue. With handoff=False the runtime says its goodbye line first and then calls
        handoff_to_human itself."""
        turn = len(self.s.turn_sentiment)
        if self.nlu and sentiment is None and understood:
            r = self.nlu.fast(text)
            self.s.apply_nlu(turn, r.sentiment, r.intent, r.confidence)
        reason = self.s.caller_turn(text, understood=understood, sentiment=sentiment)
        if self.nlu and understood and sentiment is None and not reason:
            self._refine_later(turn, text, last_agent_line)
        if reason and handoff and self.s.state != State.HANDOFF:
            await self.handoff_to_human(reason)
        return reason

    def _refine_later(self, turn: int, text: str, last_agent_line: str) -> None:
        async def go() -> None:
            try:
                r = await asyncio.wait_for(self.nlu.refine(text, last_agent_line), 4)
            except Exception:  # noqa: BLE001 - the instant answer already stands
                return
            if r and self.s.state != State.HANDOFF:
                self.s.apply_nlu(turn, r.sentiment, r.intent, r.confidence)
        task = asyncio.get_running_loop().create_task(go())
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def handoff_to_human(self, reason: str) -> dict:
        self.s.state = State.HANDOFF
        self.s.handoff_reason = reason
        self.s.outcome = "handoff"
        self.s.mark_tool("handoff_to_human")
        if self.transfer:
            try:
                await self.transfer()
            except Exception:  # noqa: BLE001 - the caller must not be left on a silent line
                log.exception("transfer to a person failed for %s", self.s.call_id)
                return {"ok": True, "transfer": False, "say": "Tell the caller a colleague will call them back shortly, then end the call."}
        return {"ok": True, "transfer": True}

    async def record_satisfaction(self, score: int) -> dict:
        try:
            n = int(score)
        except (TypeError, ValueError):
            return {"ok": False, "error": "The rating must be a number from 1 to 5."}
        if not 1 <= n <= 5:
            return {"ok": False, "error": "The rating must be a number from 1 to 5."}
        if self.s.state == State.HANDOFF:
            return {"ok": False, "error": "Do not ask for a rating on a call that is being handed to a person."}
        if self.s.csat is not None:
            return {"ok": True, "recorded": False, "note": "A rating was already saved. Do not ask again."}
        self.s.csat = n
        self.s.mark_tool("record_satisfaction")
        return {"ok": True, "recorded": True}

    async def end_call(self, resolved: bool = True) -> dict:
        self.s.state = State.CLOSE
        if self.s.outcome != "handoff":
            self.s.outcome = "resolved" if resolved else "callback"
        self.s.mark_tool("end_call")
        return {"ok": True}
