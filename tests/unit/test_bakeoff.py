import math
from pathlib import Path

import pytest

from tools.bakeoff.run import load_manifest, pct, run_stt, run_tts, stt_table, tts_table, write_listening_sheet
from tools.bakeoff.wer import char_edits, normalize, wer, word_edits


def test_wer_ignores_case_punctuation_danda_and_digit_script():
    assert wer("Where is my order?", "where is my order") == 0
    assert wer("আমার অর্ডার কোথায়।", "আমার অর্ডার কোথায়") == 0
    assert wer("order ৫০২১৮ shipped", "order 50218 shipped") == 0
    assert normalize("A–B, c/d") == ["a", "b", "c", "d"]


def test_wer_counts_substitutions_insertions_and_deletions():
    assert wer("a b c d", "a x c d") == pytest.approx(0.25)      # substitution
    assert wer("a b c d", "a b c d e") == pytest.approx(0.25)    # insertion
    assert wer("a b c d", "a b d") == pytest.approx(0.25)        # deletion
    assert wer("a b", "") == 1 and wer("", "") == 0 and wer("", "x") == 1
    assert word_edits("a b c", "c b a") == (2, 3)


def test_bangla_vowel_signs_are_not_split_and_errors_show_in_cer():
    assert normalize("পণ্য ফেরত") == ["পণ্য", "ফেরত"]
    e, n = char_edits("ফেরত", "ফেরতে")
    assert e == 1 and n == len("ফেরত")


def test_percentile():
    assert pct([1, 2, 3, 4, 5], .5) == 3 and pct([1, 2, 3, 4, 5], .95) == 5 and math.isnan(pct([], .5))


def manifest(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text("id,lang,audio,text\nb1,bn,a/b1.wav,আমার অর্ডার কোথায়\nb2,bn,a/b2.wav,আমি বুক করতে চাই\ne1,en,a/e1.wav,book an appointment\n", encoding="utf-8")
    return load_manifest(p)


class Fake:
    name = "fake"
    heard = {"b1.wav": "আমার অর্ডার কোথায়", "b2.wav": "আমি বুক চাই", "e1.wav": "book an appointment"}

    async def transcribe(self, audio: Path):
        if audio.name == "e1.wav":
            raise RuntimeError("provider error")
        return self.heard[audio.name], 0.3


async def test_stt_run_pools_words_and_counts_failed_clips(tmp_path):
    g = await run_stt(Fake(), manifest(tmp_path))
    assert g["bn"]["we"] == 1 and g["bn"]["wn"] == 7  # one word missing out of 3 + 4
    assert g["en"]["errors"] == 1 and g["en"]["we"] == 3  # a failed clip is every word wrong
    t = stt_table({"fake": g})
    assert "| fake | bn | 2 | 14.3% |" in t and "| fake | en | 1 | 100.0% |" in t


async def test_tts_run_writes_audio_and_a_blank_listening_sheet(tmp_path):
    class Voice:
        name = "v"
        async def synthesize(self, text, lang):
            if lang == "en":
                raise RuntimeError("down")
            return b"RIFF", 0.12
    rows = await run_tts(Voice(), manifest(tmp_path), tmp_path / "tts")
    assert (tmp_path / "tts" / "v_b1.wav").read_bytes() == b"RIFF" and [r["ok"] for r in rows] == [True, True, False]
    assert "| v | bn | 2 | 120 | 120 | 0 |" in tts_table(rows) and "| v | en | 1 | nan | nan | 1 |" in tts_table(rows)
    write_listening_sheet(rows, tmp_path / "sheet.csv")
    lines = (tmp_path / "sheet.csv").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3 and lines[1].startswith("v_b1.wav,bn,,,")  # failed clips are not listed


def test_manifest_rejects_unknown_language(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text("id,lang,audio,text\nx,hindi,a.wav,hi\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_manifest(p)


def test_the_example_manifest_loads():
    clips = load_manifest(Path(__file__).resolve().parents[2] / "tools" / "bakeoff" / "manifest.example.csv")
    assert {c.lang for c in clips} == {"bn", "en", "banglish"}
