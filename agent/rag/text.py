"""Tokenizing and chunking for Bangla, English and Banglish text.

Python's \\w drops Bangla vowel signs (they are combining marks, not letters), which would cut words in pieces, so
tokens are split on whitespace and punctuation only.
"""
from __future__ import annotations

import re

_SPLIT = re.compile(r"[\s.,;:!?()\[\]{}\"'“”‘’|/\\\-–—।॥]+")
_SENT = re.compile(r"(?<=[.!?।])\s+")
STOP = frozenset("""a an the and or of to in on at for is are was were be do does did you your we our i me my it this that with about
what how when where which who can could will would should please tell have has there any some from by as
আমি আমার আপনি আপনার আপনাদের আমাদের কি কী কেন কখন কোথায় কত কোন এই সেই ও এবং বা যে করে করা হয় হবে আছে নেই একটু""".split())


def tokens(text: str) -> list[str]:
    """Lower-cased terms without stop words. English plurals are folded (returns -> return)."""
    out = []
    for t in _SPLIT.split(text.lower()):
        if not t or t in STOP:
            continue
        if t.isascii() and len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
            t = t[:-1]
        out.append(t)
    return out


def chunk_text(text: str, max_chars: int = 300) -> list[str]:
    """Group whole sentences into pieces of at most max_chars (a longer single sentence stays whole)."""
    pieces, cur = [], ""
    for sent in filter(None, (x.strip() for x in _SENT.split(text.strip()))):
        if cur and len(cur) + 1 + len(sent) > max_chars:
            pieces.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip()
    if cur:
        pieces.append(cur)
    return pieces
