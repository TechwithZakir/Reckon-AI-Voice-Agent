"""Makes the model's text speakable on the way to the voice: numbers, amounts and dates are spelled out the way they are said in Bangla.

The model streams its answer in small pieces ("৳1,2" then "50"), so a number can be cut in two. The text is therefore held back until a sentence ends
(or until it gets long), normalised as a whole, and only then passed on. A sentence is a few words, so the added delay is small.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterable, AsyncIterator, Callable

from .text_normalizer_bn import normalize_bn

END = re.compile(r"(?<=[।.?!\n])\s")
MAX_HOLD = 160  # characters; a long run without punctuation is spoken anyway rather than held for ever


async def speakable(text: AsyncIterable[str], normalize: Callable[[str], str] = normalize_bn) -> AsyncIterator[str]:
    buf = ""
    async for piece in text:
        buf += piece
        parts = END.split(buf)
        buf = parts.pop()  # whatever comes after the last sentence end stays until it is complete
        for p in parts:
            yield normalize(p) + " "
        if len(buf) > MAX_HOLD:
            cut = buf.rfind(" ", 0, MAX_HOLD)
            cut = cut if cut > 0 else MAX_HOLD
            yield normalize(buf[:cut]) + " "
            buf = buf[cut:].lstrip()
    if buf.strip():
        yield normalize(buf)
