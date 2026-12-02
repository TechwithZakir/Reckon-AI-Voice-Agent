"""What a call cost, estimated from what it consumed and the unit prices an administrator entered under Agent settings (Costs).

The estimate is only as good as those prices: with none entered there is no figure (None), never a guess. Telephony is charged per minute of the call; speech to text per
minute of speech heard (the call length if the provider did not report it); text to speech per 1,000 characters spoken; the language model per million tokens in and out.
"""
from __future__ import annotations


def has_prices(pricing: dict | None) -> bool:
    return bool(pricing) and any(float(pricing.get(k, 0) or 0) > 0 for k in ("telephony_per_min", "stt_per_min", "tts_per_1k_chars", "llm_in_per_1m", "llm_out_per_1m"))


def call_cost(pricing: dict | None, duration_s: float, usage: dict | None) -> dict | None:
    if not has_prices(pricing):
        return None
    u = usage or {}
    minutes = max(float(duration_s or 0), 0) / 60
    heard = float(u.get("stt_s") or 0) / 60 or minutes
    parts = {"telephony": minutes * pricing["telephony_per_min"], "speech_to_text": heard * pricing["stt_per_min"], "text_to_speech": float(u.get("tts_chars") or 0) / 1000 * pricing["tts_per_1k_chars"],
             "language_model": float(u.get("llm_in") or 0) / 1e6 * pricing["llm_in_per_1m"] + float(u.get("llm_out") or 0) / 1e6 * pricing["llm_out_per_1m"]}
    return {"currency": pricing.get("currency", ""), "total": round(sum(parts.values()), 2), "parts": {k: round(v, 2) for k, v in parts.items()}}
