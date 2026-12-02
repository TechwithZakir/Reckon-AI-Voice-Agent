"""Make text safe to speak in Bangla: digits, currency, simple dates. Keep it conservative; TTS vendors differ.

Digits: ASCII digits are converted to Bengali digits so a bn TTS voice reads them in Bangla. Switch off with
bengali_digits=False if the chosen vendor reads ASCII digits better (decide in the bake-off).
"""
from __future__ import annotations

import re

_BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")
_MONTHS_BN = ["জানুয়ারি", "ফেব্রুয়ারি", "মার্চ", "এপ্রিল", "মে", "জুন", "জুলাই", "আগস্ট", "সেপ্টেম্বর", "অক্টোবর", "নভেম্বর", "ডিসেম্বর"]


def normalize_bn(text: str, bengali_digits: bool = True) -> str:
    # currency: ৳1,500 / Tk 1500 / BDT 1500 -> "1500 টাকা"
    text = re.sub(r"(?:৳|Tk\.?|BDT)\s*([\d,]+(?:\.\d+)?)", lambda m: f"{m.group(1)} টাকা", text, flags=re.I)
    text = re.sub(r"(\d),(?=\d{3}\b)", r"\1", text)  # thousands separators confuse TTS
    # ISO dates: 2026-11-29 -> 29 নভেম্বর 2026
    text = re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b",
                  lambda m: f"{int(m.group(3))} {_MONTHS_BN[int(m.group(2)) - 1]} {m.group(1)}", text)
    # times 14:30 -> 14 টা 30 মিনিট
    text = re.sub(r"\b(\d{1,2}):(\d{2})\b", lambda m: f"{int(m.group(1))} টা {int(m.group(2))} মিনিট", text)
    text = re.sub(r"[*_`#>]+", "", text)  # no markdown in speech
    return text.translate(_BN_DIGITS) if bengali_digits else text
