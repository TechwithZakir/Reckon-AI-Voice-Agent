"""The settings a supervisor changes from the console, and how they reach the agent.

Saved as numbered versions (agent.appstore): every save is a new version that is live at once, and an older one can be restored. New calls and new test
conversations read the live version when they start; calls in progress finish on the one they started with. Only what the code really honours is
here: nothing in this file is a decoration.

Limits can only be tightened from here, never loosened past the project's safety rules (a lock after 3 wrong codes, at most 3 texts and 3 writes per call).
"""
from __future__ import annotations

import copy
import re
from datetime import time
from typing import Any

from .crm.base import normalize_phone
from .state_machine import Escalation

DEFAULT_KEYWORDS = list(Escalation().legal_keywords)

DEFAULTS: dict[str, Any] = {
    "assistant_name": "Anika",
    "greeting_bn": "",
    "greeting_en": "",
    "default_language": "bn",
    "languages": {"bn": True, "en": True},
    "escalation": {"max_unclear_turns": 2, "sentiment_floor": -0.6, "max_failed_verifications": 3, "max_otp_sends": 3, "max_tool_failures": 2, "keywords": DEFAULT_KEYWORDS},
    "fluency": {"endpointing_ms": 500, "barge_in_ms": 400},
    "speech": {"stt_provider": "", "tts_provider": "", "tts_voice": "", "region": ""},
    "hours": {"enabled": False, "days": {d: {"open": d != "friday", "from": "09:00" if d != "friday" else "", "to": "18:00" if d != "friday" else ""} for d in ("saturday", "sunday", "monday", "tuesday", "wednesday", "thursday", "friday")},
              "after_hours": "callback", "closed_message_bn": "", "closed_message_en": ""},
    "routing": {"max_concurrent": 0, "max_call_minutes": 0},
    "recording": {"enabled": False},
    "survey": {"enabled": False},
    "pricing": {"currency": "৳", "telephony_per_min": 0.0, "stt_per_min": 0.0, "tts_per_1k_chars": 0.0, "llm_in_per_1m": 0.0, "llm_out_per_1m": 0.0},
    "outbound": {"window_start": "09:00", "window_end": "21:00", "max_per_hour": 60, "do_not_call": []},
}

# name -> (kind, low, high); ints and floats are range-checked, "text" is a length range
RANGES = {
    "escalation": {"max_unclear_turns": ("int", 1, 4), "sentiment_floor": ("float", -1.0, 0.0), "max_failed_verifications": ("int", 1, 3), "max_otp_sends": ("int", 1, 3), "max_tool_failures": ("int", 1, 5)},
    "fluency": {"endpointing_ms": ("int", 300, 900), "barge_in_ms": ("int", 200, 800)},
    "outbound": {"max_per_hour": ("int", 1, 1000)},
}


STT_PROVIDERS = ("google", "azure", "deepgram", "openai", "selfhosted")
TTS_PROVIDERS = ("azure", "google", "elevenlabs", "openai", "deepgram", "selfhosted")
# "selfhosted" is any server that speaks the OpenAI audio API (for example Speaches with faster-whisper): open-source models on your own machine.
SPEECH_REGIONS = {"BD": "Bangladesh", "IN": "India (West Bengal)"}
LOCALES = {"BD": {"bn": "bn-BD", "en": "en-US"}, "IN": {"bn": "bn-IN", "en": "en-IN"}}
AZURE_VOICES = {"bn-BD": "bn-BD-NabanitaNeural", "bn-IN": "bn-IN-TanishaaNeural", "en-US": "en-US-JennyNeural", "en-IN": "en-IN-NeerjaNeural"}


def speech_locale(region: str | None, lang: str) -> str:
    """The language code speech services expect for a region: Bangladesh first (bn-BD), West Bengal (bn-IN) when chosen."""
    return LOCALES.get((region or "BD").upper(), LOCALES["BD"])[lang]


DAYS = ("saturday", "sunday", "monday", "tuesday", "wednesday", "thursday", "friday")
AFTER_HOURS = ("callback", "message", "handoff")


class SettingsInvalid(ValueError):
    """A setting is out of range or malformed. The message names the setting and says what is allowed."""


def _num(group: str, key: str, value: Any) -> int | float:
    kind, lo, hi = RANGES[group][key]
    try:
        v = int(value) if kind == "int" else float(value)
        if isinstance(value, bool) or (kind == "int" and float(value) != v):
            raise ValueError
    except (TypeError, ValueError):
        raise SettingsInvalid(f"{group}.{key} must be a {'whole ' if kind == 'int' else ''}number between {lo} and {hi}") from None
    if not lo <= v <= hi:
        raise SettingsInvalid(f"{group}.{key} must be between {lo} and {hi}")
    return v


def _text(name: str, value: Any, lo: int, hi: int) -> str:
    if not isinstance(value, str) or not lo <= len(value.strip()) <= hi:
        raise SettingsInvalid(f"{name} must be text of {lo} to {hi} characters")
    return value.strip()


def _hhmm(name: str, value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise SettingsInvalid(f"{name} must be a time like 09:00")
    return value


def merge(current: dict, change: dict) -> dict:
    """`change` may hold any part of the settings; what it leaves out stays as it is. Unknown names are refused rather than ignored, so a typo is noticed."""
    out = copy.deepcopy(current)
    for k, v in change.items():
        if k not in DEFAULTS:
            raise SettingsInvalid(f"unknown setting {k!r}")
        if isinstance(DEFAULTS[k], dict):
            if not isinstance(v, dict):
                raise SettingsInvalid(f"{k} must be an object")
            for kk, vv in v.items():
                if kk not in DEFAULTS[k]:
                    raise SettingsInvalid(f"unknown setting {k}.{kk}")
                out[k][kk] = vv
        else:
            out[k] = v
    return validate(out)


def validate(s: dict) -> dict:
    out = copy.deepcopy(DEFAULTS)
    out["assistant_name"] = _text("assistant_name", s.get("assistant_name", DEFAULTS["assistant_name"]), 1, 40)
    out["greeting_bn"] = _text("greeting_bn", s.get("greeting_bn", ""), 0, 500)
    out["greeting_en"] = _text("greeting_en", s.get("greeting_en", ""), 0, 500)
    if s.get("default_language", DEFAULTS["default_language"]) not in ("bn", "en"):
        raise SettingsInvalid("default_language must be bn or en")
    langs = s.get("languages", DEFAULTS["languages"])
    if not isinstance(langs, dict) or set(langs) - {"bn", "en"}:
        raise SettingsInvalid("languages must switch bn and en on or off")
    out["languages"] = {k: bool(langs.get(k, True)) for k in ("bn", "en")}
    if not any(out["languages"].values()):
        raise SettingsInvalid("At least one language must stay on")
    dl = s.get("default_language", DEFAULTS["default_language"])
    out["default_language"] = dl if out["languages"][dl] else enabled_languages(out)[0]
    for group, keys in RANGES.items():
        src = s.get(group, {})
        for key in keys:
            out[group][key] = _num(group, key, src.get(key, DEFAULTS[group][key]))
    for key, allowed in (("stt_provider", STT_PROVIDERS), ("tts_provider", TTS_PROVIDERS)):
        v = s.get("speech", {}).get(key, "")
        if v not in ("", *allowed):
            raise SettingsInvalid(f"speech.{key} must be empty or one of: {', '.join(allowed)}")
        out["speech"][key] = v
    region = str(s.get("speech", {}).get("region", "") or "").upper()
    if region not in ("", *SPEECH_REGIONS):
        raise SettingsInvalid("speech.region must be empty or one of: " + ", ".join(SPEECH_REGIONS))
    out["speech"]["region"] = region
    out["speech"]["tts_voice"] = _text("speech.tts_voice", s.get("speech", {}).get("tts_voice", ""), 0, 120)
    out["recording"]["enabled"] = bool(s.get("recording", {}).get("enabled", False))
    out["survey"]["enabled"] = bool(s.get("survey", {}).get("enabled", False))
    pr = s.get("pricing", {})
    out["pricing"]["currency"] = _text("pricing.currency", pr.get("currency", "৳"), 1, 8)
    for key in ("telephony_per_min", "stt_per_min", "tts_per_1k_chars", "llm_in_per_1m", "llm_out_per_1m"):
        try:
            v = float(pr.get(key, 0))
        except (TypeError, ValueError):
            raise SettingsInvalid(f"pricing.{key} must be a number (0 means you have not entered a price)") from None
        if not 0 <= v <= 1_000_000:
            raise SettingsInvalid(f"pricing.{key} must be between 0 and 1000000")
        out["pricing"][key] = v
    r = s.get("routing", {})
    for key, hi in (("max_concurrent", 500), ("max_call_minutes", 60)):
        try:
            v = int(r.get(key, 0))
        except (TypeError, ValueError):
            raise SettingsInvalid(f"routing.{key} must be a whole number from 0 to {hi} (0 means no limit)") from None
        if not 0 <= v <= hi:
            raise SettingsInvalid(f"routing.{key} must be between 0 and {hi} (0 means no limit)")
        out["routing"][key] = v
    h = s.get("hours", {})
    out["hours"]["enabled"] = bool(h.get("enabled", False))
    if h.get("after_hours", "callback") not in AFTER_HOURS:
        raise SettingsInvalid("hours.after_hours must be callback, message or handoff")
    out["hours"]["after_hours"] = h.get("after_hours", "callback")
    out["hours"]["closed_message_bn"] = _text("hours.closed_message_bn", h.get("closed_message_bn", ""), 0, 400)
    out["hours"]["closed_message_en"] = _text("hours.closed_message_en", h.get("closed_message_en", ""), 0, 400)
    for d in DAYS:
        day = h.get("days", {}).get(d, DEFAULTS["hours"]["days"][d])
        is_open = bool(day.get("open"))
        if is_open:
            a, b = _hhmm(f"hours.{d} from", day.get("from")), _hhmm(f"hours.{d} to", day.get("to"))
            if a >= b:
                raise SettingsInvalid(f"hours.{d}: the opening time must be earlier than the closing time")
            out["hours"]["days"][d] = {"open": True, "from": a, "to": b}
        else:
            out["hours"]["days"][d] = {"open": False, "from": "", "to": ""}
    kw = s.get("escalation", {}).get("keywords", DEFAULT_KEYWORDS)
    if not isinstance(kw, list) or len(kw) > 60:
        raise SettingsInvalid("escalation.keywords must be a list of at most 60 words or phrases")
    out["escalation"]["keywords"] = sorted({_text("a keyword", k, 1, 60).lower() for k in kw})
    o = s.get("outbound", {})
    out["outbound"]["window_start"] = _hhmm("outbound.window_start", o.get("window_start", "09:00"))
    out["outbound"]["window_end"] = _hhmm("outbound.window_end", o.get("window_end", "21:00"))
    if out["outbound"]["window_start"] >= out["outbound"]["window_end"]:
        raise SettingsInvalid("outbound.window_start must be earlier than window_end")
    dnc = o.get("do_not_call", [])
    if not isinstance(dnc, list) or len(dnc) > 5000:
        raise SettingsInvalid("outbound.do_not_call must be a list of phone numbers")
    nums = []
    for n in dnc:
        n = normalize_phone(_text("a do-not-call number", n, 7, 20))
        if len(re.sub(r"\D", "", n)) < 10:
            raise SettingsInvalid(f"{n} is not a full phone number")
        nums.append(n)
    out["outbound"]["do_not_call"] = sorted(set(nums))
    return out


def escalation_from(s: dict) -> Escalation:
    e = s["escalation"]
    return Escalation(max_unclear_turns=e["max_unclear_turns"], sentiment_floor=e["sentiment_floor"], max_failed_verifications=e["max_failed_verifications"],
                      max_otp_sends=e["max_otp_sends"], max_tool_failures=e["max_tool_failures"], legal_keywords=tuple(e["keywords"]))


def closed_now(s: dict, now=None) -> bool:
    """True when business hours are on and the company is closed at `now` (Dhaka time). Without configured hours the company is never closed."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    h = s["hours"]
    if not h["enabled"]:
        return False
    now = (now or datetime.now(ZoneInfo("Asia/Dhaka"))).astimezone(ZoneInfo("Asia/Dhaka"))
    day = h["days"][DAYS[(now.weekday() + 2) % 7]]  # Monday is weekday 0; our week starts on Saturday
    return not (day["open"] and day["from"] <= now.strftime("%H:%M") < day["to"])


def hours_summary(s: dict) -> str:
    h = s["hours"]["days"]
    return ", ".join(f"{d.capitalize()} {h[d]['from']}-{h[d]['to']}" for d in DAYS if h[d]["open"]) or "no opening hours set"


CLOSED_LINES = {"bn": "আমরা এখন বন্ধ আছি। অনুগ্রহ করে আমাদের খোলা থাকার সময়ে আবার কল করুন। ধন্যবাদ।", "en": "We are closed right now. Please call again during our opening hours. Thank you."}


def apply_config_defaults(cfg: dict) -> None:
    """A deployment can start with fewer languages than the product default: `agent_languages: [en]` in the tenant config makes English the only language
    until someone saves other settings on the console (a saved version always wins)."""
    langs = [str(x).lower() for x in cfg.get("agent_languages") or []]
    if langs and all(x in ("bn", "en") for x in langs):
        DEFAULTS["languages"] = {k: k in langs for k in ("bn", "en")}
        DEFAULTS["default_language"] = langs[0]


def enabled_languages(s: dict) -> list[str]:
    """The languages switched on, Bangla first. Never empty."""
    return [k for k in ("bn", "en") if s.get("languages", {}).get(k, True)] or ["bn"]


def call_language(s: dict) -> str:
    """The language a call starts in: the default when it is on, otherwise the one that is."""
    on = enabled_languages(s)
    return s.get("default_language") if s.get("default_language") in on else on[0]


def pick_language(on, default: str, text: str = "") -> str:
    """The language of one spoken line: the caller's own when it is switched on (Bengali script means Bangla), otherwise the call's default."""
    on = list(on) or ["bn"]
    heard = "bn" if re.search("[ঀ-৿]", text or "") else ("en" if re.search("[A-Za-z]", text or "") else "")
    return heard if heard in on else (default if default in on else on[0])


def closed_message(s: dict, lang: str | None = None) -> str:
    lang = lang if lang in enabled_languages(s) else call_language(s)
    return s["hours"][f"closed_message_{lang}"] or CLOSED_LINES[lang]


def prompt_extras(s: dict, closed: bool = False) -> str:
    """Added to the end of the system prompt. It cannot loosen a rule above it: it only names the assistant, the opening and the default language."""
    lines = [f"Your name is {s['assistant_name']}."]
    on = enabled_languages(s)
    if "bn" in on and s["greeting_bn"]:
        lines.append(f"When you greet a Bangla speaker, say this (adapt only the wording around it): {s['greeting_bn']}")
    if "en" in on and s["greeting_en"]:
        lines.append(f"When you greet an English speaker, say this: {s['greeting_en']}")
    names = {"bn": "Bangla", "en": "English"}
    if len(on) == 1:
        lines.append(f"Speak only {names[on[0]]} on this call. Even if the caller speaks another language, answer in {names[on[0]]} and, if they cannot continue in it, offer to arrange a callback or a person who can help.")
    else:
        lines.append("Start in " + names[call_language(s)] + " unless the caller speaks the other language.")
    if s["recording"]["enabled"]:
        lines.append("This call is being recorded. In your greeting, say clearly that the call is recorded.")
    if s["survey"]["enabled"]:
        lines.append("At the end of the call, after the caller says they need nothing else and before you end it, ask once for a rating from 1 (poor) to 5 (excellent) "
                     "and call record_satisfaction with the number they say. If they decline, do not ask again. Never ask for a rating on a call you are handing to a person.")
    if closed and s["hours"]["after_hours"] == "callback":
        lines.append(f"The company is closed right now (opening hours: {hours_summary(s)}). Do not transfer to a person. Help with what you can from the knowledge base; "
                     "for anything that needs staff, create a case (after reading it back and getting a yes) and tell the caller the team will call back when they open.")
    return "\n" + "\n".join(lines) + "\n"


def speech_config(cfg: dict, s: dict) -> dict:
    """The speech settings in force: what an administrator chose on the console wins over the config file."""
    return {**cfg.get("speech", {}), **{k: v for k, v in s.get("speech", {}).items() if v}, "languages": enabled_languages(s)}


def apply_to_policy(policy, s: dict) -> None:
    """Outbound rules for the dialer, taking effect for the next call placed."""
    o = s["outbound"]
    h1, m1 = map(int, o["window_start"].split(":"))
    h2, m2 = map(int, o["window_end"].split(":"))
    policy.window = (time(h1, m1), time(h2, m2))
    policy.max_per_hour = o["max_per_hour"]
    policy.dnc = set(o["do_not_call"])
