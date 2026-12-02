"""PII masking. Everything that goes to the LLM from the admin AI features passes through redact()."""
from __future__ import annotations

import re

_PHONE = re.compile(r"(?<!\d)(?:\+?880|0)?1[3-9]\d{8}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_OTP = re.compile(r"(?<!\d)\d{6}(?!\d)")


def mask_phone(p: str) -> str:
    d = re.sub(r"\D", "", p)
    return f"+{d[:5]}••••{d[-3:]}" if len(d) >= 10 else "•••"


def mask_email(e: str) -> str:
    u, _, dom = e.partition("@")
    return f"{u[:2]}•••@{dom}"


def redact(text: str) -> str:
    text = _EMAIL.sub(lambda m: mask_email(m.group()), text)
    text = _PHONE.sub(lambda m: mask_phone(m.group()), text)
    return _OTP.sub("[code]", text)
