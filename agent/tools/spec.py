"""The agent's tools as a model sees them: name, what it is for, and its arguments. One list, used by the text chat (agent/chat.py).
The phone agent declares the same tools as decorated methods in agent/main.py; tests/unit/test_chat.py checks the two stay identical.
Every tool is a method of agent.tools.core.Tools, which enforces the rules (verification, read-back, ownership, limits) whatever a model asks for.
"""
from __future__ import annotations

S, B = {"type": "string"}, {"type": "boolean"}


def tool(name: str, description: str, props: dict | None = None, required: list[str] | None = None) -> dict:
    return {"name": name, "description": description, "input_schema": {"type": "object", "properties": props or {}, "required": required or []}}


TOOLS = [
    tool("identify_customer", "Look up the caller by the phone number they are calling from. Call once at the start."),
    tool("send_otp", "Send a 6-digit code by SMS to the number on file."),
    tool("verify_otp", "Check the code the caller reads out.", {"code": S}, ["code"]),
    tool("get_customer_summary", "Open cases and upcoming appointments for the verified caller."),
    tool("get_order_or_case_status", "Status of an order or case. Omit reference for the most recent.", {"reference": S}),
    tool("create_case", "Create a case. Set confirmed=true only after reading the details back and hearing a clear yes.", {"category": S, "summary": S, "confirmed": B}, ["category", "summary", "confirmed"]),
    tool("add_case_note", "Add a note to one of the caller's open cases. Needs a read-back and a yes.", {"case_number": S, "note": S, "confirmed": B}, ["case_number", "note", "confirmed"]),
    tool("list_available_slots", "Free appointment slots between two ISO dates (YYYY-MM-DD).", {"service": S, "date_from": S, "date_to": S}, ["service", "date_from", "date_to"]),
    tool("book_or_reschedule_appointment", "action is book, reschedule or cancel. Needs a read-back and a yes.",
         {"action": {"type": "string", "enum": ["book", "reschedule", "cancel"]}, "confirmed": B, "slot_id": S, "appointment_id": S}, ["action", "confirmed"]),
    tool("search_knowledge_base", "Search company policy and FAQ. If no passages come back, say you are not sure and offer a human.", {"query": S}, ["query"]),
    tool("handoff_to_human", "Transfer to a human agent. Use for refunds, exceptions, complaints, legal, or when stuck.", {"reason": S}, ["reason"]),
    tool("record_satisfaction", "Save the caller's rating of this call, from 1 (poor) to 5 (excellent). Only after asking them once.", {"score": {"type": "integer"}}, ["score"]),
    tool("end_call", "End the call after the caller confirms they need nothing else.", {"resolved": B}),
]
NAMES = [t["name"] for t in TOOLS]

# What the agent says just before a transfer that no model decides (a hard trigger such as a legal threat or a furious caller).
BUSY_LINE = {"bn": "আমাদের সব সহকারী এখন ব্যস্ত আছে। আমরা শীঘ্রই আপনাকে ফিরতি কল করব। ধন্যবাদ।", "en": "All our assistants are busy right now. We will call you back shortly. Thank you."}
TIME_LIMIT_LINE = {"bn": "এই কলের সময়সীমা শেষ হয়ে এসেছে। আমি আপনাকে একজন সহকর্মীর সাথে যুক্ত করছি।", "en": "We have reached the time limit for this call. I am connecting you to a colleague."}
HANDOFF_LINE = {"bn": "আমি এখন আপনাকে আমাদের একজন সহকর্মীর সাথে যুক্ত করছি। অনুগ্রহ করে একটু অপেক্ষা করুন।",
                "en": "I am connecting you to a colleague now. Please hold for a moment."}
