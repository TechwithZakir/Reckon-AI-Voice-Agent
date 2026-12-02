"""Call state, tool gating and escalation triggers. Pure Python so it is unit-testable without LiveKit."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

from .crm.base import Customer, CustomerSummary


class State(str, Enum):
    GREETING = "greeting"
    IDENTIFY = "identify"
    VERIFY = "verify"
    INTENT = "intent"
    RESOLVE = "resolve"
    CONFIRM = "confirm"
    CLOSE = "close"
    HANDOFF = "handoff"


# Tools allowed per state. HANDOFF-related tools are always allowed. Anything touching customer data needs verification too.
OPEN_TOOLS = {"search_knowledge_base", "handoff_to_human", "end_call", "identify_customer", "record_satisfaction"}
VERIFIED_TOOLS = {
    "get_customer_summary", "get_order_or_case_status", "create_case", "add_case_note",
    "list_available_slots", "book_or_reschedule_appointment",
}
VERIFY_TOOLS = {"send_otp", "verify_otp"}


@dataclass
class Escalation:
    max_unclear_turns: int = 2
    sentiment_floor: float = -0.6
    max_failed_verifications: int = 3
    max_otp_sends: int = 3  # codes sent by SMS in one call: a caller cannot make the agent text the account holder over and over
    max_tool_failures: int = 2
    max_writes_per_call: int = 3
    legal_keywords: tuple[str, ...] = ("lawyer", "legal action", "sue", "police", "court", "উকিল", "মামলা", "আদালত", "পুলিশ")


@dataclass
class CallSession:
    phone: str
    language: str = "bn-BD"
    direction: str = "inbound"  # inbound | outbound
    restricted: bool = False  # outbound to a number with no unique CRM match: no account details
    paused: bool = False  # a human took over; the agent must stay silent
    call_id: str = field(default_factory=lambda: f"call-{uuid.uuid4().hex[:16]}")
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    state: State = State.GREETING
    customer: Customer | None = None
    summary: CustomerSummary | None = None
    verified: bool = False
    otp_sent: bool = False
    otp_sends: int = 0
    failed_verifications: int = 0
    unclear_turns: int = 0
    tool_failures: int = 0
    writes: int = 0
    sentiment: float | None = None
    tools_used: list[str] = field(default_factory=list)
    handoff_reason: str | None = None
    intent: str | None = None
    intent_confidence: float | None = None
    turn_sentiment: list[float] = field(default_factory=list)  # one score per caller turn; `sentiment` is their running average
    outcome: str = "abandoned"
    esc: Escalation = field(default_factory=Escalation)
    transcript: list[dict] = field(default_factory=list)  # saved with the call log; who is "caller" | "agent"
    turn_latency_s: list[float] = field(default_factory=list)  # caller stopped speaking -> first agent audio, one per turn
    speech_errors: dict[str, int] = field(default_factory=dict)  # provider errors by kind: stt | tts | llm
    usage: dict = field(default_factory=lambda: {"llm_in": 0, "llm_out": 0, "tts_chars": 0, "stt_s": 0.0})  # what the call consumed: model tokens, spoken characters, heard seconds
    csat: int | None = None  # the caller's rating of the call, 1 to 5, when asked

    def apply_nlu(self, turn: int, sentiment: float, intent: str | None, confidence: float) -> None:
        """Record what the classifier made of caller turn `turn` (a later, better answer for the same turn replaces the earlier one).
        `sentiment` is a running average that leans on the latest turn, so one mildly cross turn does not end the call but a second does.
        A latest turn that is very unhappy on its own (at or below -0.6) is used as it is: a furious caller is not averaged away."""
        while len(self.turn_sentiment) <= turn:
            self.turn_sentiment.append(0.0)
        self.turn_sentiment[turn] = sentiment
        avg = None
        for x in self.turn_sentiment:
            avg = x if avg is None else 0.5 * x + 0.5 * avg
        self.sentiment = round(self.turn_sentiment[-1] if self.turn_sentiment[-1] <= -0.6 else avg, 3)
        if intent and confidence >= (self.intent_confidence or 0):  # keep the most confident reading of what the caller wants
            self.intent, self.intent_confidence = intent, confidence

    def stats(self) -> dict:
        """Numbers saved with the call log; the API turns them into metrics."""
        return {"turn_latency_s": [round(x, 3) for x in self.turn_latency_s[-60:]], "tool_calls": len(self.tools_used),
                "crm_errors": self.tool_failures, "speech_errors": dict(self.speech_errors),
                "intent_confidence": self.intent_confidence, "usage": dict(self.usage), "csat": self.csat}

    def allowed(self, tool: str) -> tuple[bool, str]:
        """Return (ok, reason). The reason is safe to hand back to the LLM as a tool result."""
        if self.paused and tool not in {"handoff_to_human", "end_call"}:
            return False, "A human has taken over this call."
        if self.restricted and tool == "identify_customer":
            return False, "This number has no unique customer match. Do not share account details; offer a callback."
        if tool in OPEN_TOOLS:
            return True, ""
        if tool in VERIFY_TOOLS:
            return (True, "") if self.customer else (False, "Identify the customer first.")
        if tool in VERIFIED_TOOLS:
            if not self.customer:
                return False, "Identify the customer first."
            if not self.verified:
                return False, "Caller is not verified. Run the OTP verification first."
            if tool in {"create_case", "add_case_note", "book_or_reschedule_appointment"} and self.writes >= self.esc.max_writes_per_call:
                return False, "Write limit reached for this call. Offer a human agent."
            return True, ""
        return False, f"Unknown tool {tool}."

    def mark_tool(self, tool: str, *, write: bool = False, failed: bool = False) -> None:
        self.tools_used.append(tool)
        if write and not failed:
            self.writes += 1
        if failed:
            self.tool_failures += 1

    def _elapsed(self) -> int:
        return max(0, int((datetime.now(timezone.utc) - self.started_at).total_seconds()))

    def caller_turn(self, text: str, *, understood: bool = True, sentiment: float | None = None) -> str | None:
        """Record what the caller said and return an escalation reason if a hard trigger fired.

        `understood` is False when speech recognition or the model could not make sense of the turn; only consecutive
        misunderstandings count. While a verification code is pending the words are not stored: the caller is reading it out.
        """
        awaiting_code = self.otp_sent and not self.verified
        self.transcript.append({"who": "caller", "text": "[verification code]" if awaiting_code else text, "t": self._elapsed()})
        self.unclear_turns = 0 if understood else self.unclear_turns + 1
        if sentiment is not None:
            self.sentiment = sentiment
        return self.should_escalate(text)

    def agent_turn(self, text: str) -> None:
        self.transcript.append({"who": "agent", "text": text, "t": self._elapsed()})

    def should_escalate(self, utterance: str | None = None) -> str | None:
        """Return a reason string if a hard escalation trigger fired, else None."""
        if self.failed_verifications >= self.esc.max_failed_verifications:
            return "verification_failed"
        if self.tool_failures >= self.esc.max_tool_failures:
            return "tool_failures"
        if self.unclear_turns >= self.esc.max_unclear_turns:
            return "unclear_turns"
        if self.sentiment is not None and self.sentiment < self.esc.sentiment_floor:
            return "negative_sentiment"
        if utterance:
            low = utterance.lower()
            if any(k in low for k in self.esc.legal_keywords):
                return "legal_or_safety"
        return None
