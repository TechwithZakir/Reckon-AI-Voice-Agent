"""Word and character error rates for Bangla, English and Banglish transcripts."""
from __future__ import annotations

import re
import unicodedata

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_PUNCT = re.compile(r"[\s.,;:!?()\[\]{}\"'“”‘’|/\\\-–—।॥]+")


def normalize(text: str) -> list[str]:
    """Compare what was said, not how it was written: case, punctuation, danda, Unicode form and digit script are ignored."""
    t = unicodedata.normalize("NFC", text).lower().translate(_BN_DIGITS)
    return [w for w in _PUNCT.split(t) if w]


def _edits(a: list, b: list) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def word_edits(ref: str, hyp: str) -> tuple[int, int]:
    """(edit count, reference word count)."""
    r, h = normalize(ref), normalize(hyp)
    return _edits(r, h), len(r)


def char_edits(ref: str, hyp: str) -> tuple[int, int]:
    r, h = "".join(normalize(ref)), "".join(normalize(hyp))
    return _edits(list(r), list(h)), len(r)


def wer(ref: str, hyp: str) -> float:
    e, n = word_edits(ref, hyp)
    return e / n if n else (0.0 if not normalize(hyp) else 1.0)
