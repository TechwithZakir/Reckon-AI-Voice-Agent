"""Round-trip check of a running speech server: say some Bangla sentences with the voice, hear them back with speech to text, and report time and similarity.

    python -m tools.speech_server.selftest [http://127.0.0.1:8000/v1] [en|bn]

This is a smoke test and a latency check, not an accuracy benchmark: the text comes from the same family of models. Measure accuracy on real phone
recordings with tools/bakeoff.
"""
from __future__ import annotations

import difflib
import io
import json
import sys
import time
import urllib.request
import uuid

ENGLISH = [
    "Hello, this is Anika from the support team. How can I help you today?",
    "Your order will arrive tomorrow by one in the afternoon.",
    "Please tell me the six digit code we just sent to your phone.",
    "I am connecting you to a colleague now. Please hold for a moment.",
]
SENTENCES = [
    "আসসালামু আলাইকুম, আমি আনিকা। আপনাকে কীভাবে সাহায্য করতে পারি?",
    "আপনার অর্ডারটি আগামীকাল দুপুর একটার মধ্যে পৌঁছে যাবে।",
    "অনুগ্রহ করে আপনার ফোনে পাঠানো ছয় সংখ্যার কোডটি বলুন।",
    "আমি এখন আপনাকে আমাদের একজন সহকর্মীর সাথে যুক্ত করছি।",
]


def post_json(url: str, body: dict) -> tuple[bytes, float]:
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read(), time.perf_counter() - t


def post_file(url: str, audio: bytes, lang: str = "bn") -> tuple[str, float]:
    boundary = uuid.uuid4().hex
    body = io.BytesIO()
    for k, v in (("model", "whisper"), ("language", lang), ("response_format", "json")):
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode() + audio + f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(url, body.getvalue(), {"Content-Type": "multipart/form-data; boundary=" + boundary})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())["text"], time.perf_counter() - t


def wav_seconds(wav: bytes) -> float:
    rate = int.from_bytes(wav[24:28], "little")
    return (len(wav) - 44) / 2 / rate


def main() -> int:
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000/v1").rstrip("/")
    lang = sys.argv[2] if len(sys.argv) > 2 else "en"
    rows = []
    for text in (ENGLISH if lang == "en" else SENTENCES):
        wav, t_tts = post_json(base + "/audio/speech", {"input": text, "voice": "af_heart" if lang == "en" else "female"})
        heard, t_stt = post_file(base + "/audio/transcriptions", wav, lang)
        norm = lambda s: "".join(c for c in s.lower() if c.isalnum())  # noqa: E731
        sim = difflib.SequenceMatcher(None, norm(text), norm(heard)).ratio()
        rows.append((t_tts, t_stt, wav_seconds(wav), sim, heard))
        print(f"voice {t_tts:.2f}s for {wav_seconds(wav):.1f}s of audio | hearing {t_stt:.2f}s | match {sim:.0%} | heard: {heard}")
    print(f"average: voice {sum(r[0] for r in rows) / len(rows):.2f}s, hearing {sum(r[1] for r in rows) / len(rows):.2f}s, match {sum(r[3] for r in rows) / len(rows):.0%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
