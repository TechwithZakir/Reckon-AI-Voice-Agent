"""Speech bake-off: run candidate STT and TTS providers over the same phone-quality utterances and print one comparison table.

    python -m tools.bakeoff.run --manifest tools/bakeoff/manifest.csv --stt deepgram,google --tts elevenlabs --out out/

Providers are small classes registered in tools/bakeoff/providers.py (none ship: each needs the vendor's key and SDK, and
choosing the vendor is the point of this exercise). The manifest and recording plan are described in README.md.
Word error rate pools all words of a language group (total edits over total reference words), not an average of per-clip rates.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .wer import char_edits, word_edits


@dataclass
class Clip:
    id: str
    lang: str  # bn | en | banglish
    audio: Path
    text: str


class SttProvider(Protocol):
    name: str
    async def transcribe(self, audio: Path) -> tuple[str, float]: ...  # (text, seconds until the first word arrived)


class TtsProvider(Protocol):
    name: str
    async def synthesize(self, text: str, lang: str) -> tuple[bytes, float]: ...  # (audio bytes, seconds until the first audio byte)


def load_manifest(path: Path) -> list[Clip]:
    base = path.parent
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    clips = [Clip(r["id"], r["lang"].strip().lower(), base / r["audio"], r["text"]) for r in rows]
    bad = [c.id for c in clips if c.lang not in ("bn", "en", "banglish")]
    if bad:
        raise ValueError(f"lang must be bn, en or banglish: {bad}")
    return clips


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))] if xs else float("nan")


async def run_stt(provider: SttProvider, clips: list[Clip]) -> dict:
    groups: dict[str, dict] = defaultdict(lambda: {"we": 0, "wn": 0, "ce": 0, "cn": 0, "lat": [], "errors": 0, "n": 0})
    for c in clips:
        g = groups[c.lang]
        g["n"] += 1
        try:
            hyp, first_word_s = await provider.transcribe(c.audio)
        except Exception:  # noqa: BLE001 - a failed clip counts as every word wrong, and is reported
            g["errors"] += 1
            hyp, first_word_s = "", float("nan")
        e, n = word_edits(c.text, hyp)
        ce, cn = char_edits(c.text, hyp)
        g["we"] += e; g["wn"] += n; g["ce"] += ce; g["cn"] += cn
        if first_word_s == first_word_s:  # not NaN
            g["lat"].append(first_word_s * 1000)
    return groups


def stt_table(results: dict[str, dict]) -> str:
    rows = ["| Provider | Language | Clips | WER | CER | First word p50 (ms) | p95 (ms) | Failed clips |", "|---|---|---|---|---|---|---|---|"]
    for name, groups in results.items():
        for lang in ("bn", "en", "banglish"):
            g = groups.get(lang)
            if not g:
                continue
            rows.append(f"| {name} | {lang} | {g['n']} | {g['we'] / max(g['wn'], 1):.1%} | {g['ce'] / max(g['cn'], 1):.1%} | "
                        f"{pct(g['lat'], .5):.0f} | {pct(g['lat'], .95):.0f} | {g['errors']} |")
    return "\n".join(rows)


async def run_tts(provider: TtsProvider, clips: list[Clip], out: Path) -> list[dict]:
    out.mkdir(parents=True, exist_ok=True)
    res = []
    for c in clips:
        try:
            audio, first_s = await provider.synthesize(c.text, c.lang)
            (out / f"{provider.name}_{c.id}.wav").write_bytes(audio)
            res.append({"provider": provider.name, "id": c.id, "lang": c.lang, "first_byte_ms": first_s * 1000, "ok": True})
        except Exception:  # noqa: BLE001
            res.append({"provider": provider.name, "id": c.id, "lang": c.lang, "first_byte_ms": float("nan"), "ok": False})
    return res


def tts_table(rows: list[dict]) -> str:
    out = ["| Provider | Language | Clips | First byte p50 (ms) | p95 (ms) | Failed |", "|---|---|---|---|---|---|"]
    keys = sorted({(r["provider"], r["lang"]) for r in rows})
    for prov, lang in keys:
        rs = [r for r in rows if r["provider"] == prov and r["lang"] == lang]
        lat = [r["first_byte_ms"] for r in rs if r["ok"]]
        out.append(f"| {prov} | {lang} | {len(rs)} | {pct(lat, .5):.0f} | {pct(lat, .95):.0f} | {sum(not r['ok'] for r in rs)} |")
    return "\n".join(out)


def write_listening_sheet(rows: list[dict], path: Path) -> None:
    """Naturalness cannot be computed: a native speaker scores each synthesized clip 1-5 here, blind to the provider if shuffled."""
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["file", "lang", "naturalness_1_to_5", "mispronounced_words", "notes"])
        for r in rows:
            if r["ok"]:
                w.writerow([f"{r['provider']}_{r['id']}.wav", r["lang"], "", "", ""])


async def main_async(args) -> None:
    from . import providers  # noqa: PLC0415 - the registry is user-edited
    clips = load_manifest(Path(args.manifest))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report = ["# Speech bake-off", f"{len(clips)} clips, {time.strftime('%Y-%m-%d')}", ""]
    if args.stt:
        res = {}
        for name in args.stt.split(","):
            res[name] = await run_stt(providers.STT[name](), clips)
        report += ["## Speech to text", stt_table(res), ""]
    if args.tts:
        rows = []
        for name in args.tts.split(","):
            rows += await run_tts(providers.TTS[name](), clips, out / "tts")
        write_listening_sheet(rows, out / "listening_sheet.csv")
        report += ["## Text to speech", tts_table(rows), "", "Naturalness: fill in `listening_sheet.csv` with a native speaker.", ""]
    (out / "report.md").write_text("\n".join(report), encoding="utf-8")
    print("\n".join(report))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--stt", help="comma-separated provider names from providers.STT")
    ap.add_argument("--tts", help="comma-separated provider names from providers.TTS")
    ap.add_argument("--out", default="out/bakeoff")
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
