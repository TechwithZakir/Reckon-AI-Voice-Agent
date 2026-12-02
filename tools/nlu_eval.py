"""Measure the sentiment and intent classifier on labelled caller turns.

    python -m tools.nlu_eval tests/data/nlu_cases.csv            # the small smoke set that ships with the repo
    python -m tools.nlu_eval my_labelled_turns.csv --llm         # also score the model refinement (needs ANTHROPIC_API_KEY)

CSV columns: text, lang (bn | en | banglish, optional), intent (one of the five, or empty for "no clear intent"), sentiment (negative | neutral | positive).
The shipped smoke set was written by the same person who wrote the word lists, so its score is optimistic: it catches regressions, it does
not tell you how the classifier does on real callers. Label a few hundred real turns (two people, agree on disagreements) and run this on them.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
from collections import Counter, defaultdict
from pathlib import Path

from agent.nlu import INTENTS, LexiconNlu, LlmNlu

NEG_BELOW, POS_ABOVE = -0.25, 0.25


def sentiment_label(x: float) -> str:
    return "negative" if x <= NEG_BELOW else "positive" if x >= POS_ABOVE else "neutral"


def load(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    bad = [r["text"] for r in rows if r["intent"] and r["intent"] not in INTENTS]
    if bad:
        raise ValueError(f"unknown intent label on: {bad[:3]}")
    return rows


def score(rows: list[dict], predict) -> dict:
    """predict(text) -> NluResult. Intent: precision is measured on turns where the classifier answered, recall on turns that have a label."""
    n_label = n_answer = n_right = n_correct_when_labelled = n_s = n_s_right = 0
    by_lang: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    confusion: Counter = Counter()
    for r in rows:
        res = predict(r["text"])
        if r["intent"]:
            n_label += 1
            n_correct_when_labelled += res.intent == r["intent"]
        if res.intent:
            n_answer += 1
            n_right += res.intent == r["intent"]
            if r["intent"] != res.intent:
                confusion[(r["intent"] or "(none)", res.intent)] += 1
        n_s += 1
        ok = sentiment_label(res.sentiment) == r["sentiment"]
        n_s_right += ok
        lang = r.get("lang") or "all"
        by_lang[lang][0] += ok
        by_lang[lang][1] += 1
    return {"intent_recall": n_correct_when_labelled / max(n_label, 1), "intent_precision": n_right / max(n_answer, 1), "answered": n_answer / len(rows),
            "sentiment_accuracy": n_s_right / max(n_s, 1), "sentiment_by_lang": {k: v[0] / v[1] for k, v in by_lang.items()}, "wrong_intents": confusion.most_common(8), "n": len(rows)}


def report(name: str, s: dict) -> str:
    out = [f"## {name} ({s['n']} turns)", f"- intent: found the right one on {s['intent_recall']:.0%} of labelled turns; right {s['intent_precision']:.0%} of the times it answered; answered on {s['answered']:.0%} of turns",
           f"- sentiment (negative / neutral / positive): {s['sentiment_accuracy']:.0%} right; by language " + ", ".join(f"{k} {v:.0%}" for k, v in sorted(s["sentiment_by_lang"].items()))]
    if s["wrong_intents"]:
        out.append("- most common wrong intents (labelled -> said): " + "; ".join(f"{a} -> {b} x{n}" for (a, b), n in s["wrong_intents"]))
    return "\n".join(out)


async def llm_scores(rows: list[dict]) -> dict:
    from agent.ai.llm import AnthropicLlm
    nlu, cache = LlmNlu(AnthropicLlm(timeout_s=10)), {}
    for r in rows:
        cache[r["text"]] = await nlu.classify(r["text"]) or LexiconNlu().classify(r["text"])
    return score(rows, lambda t: cache[t])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv")
    ap.add_argument("--llm", action="store_true", help="also score the language-model refinement")
    a = ap.parse_args()
    rows = load(Path(a.csv))
    lex = LexiconNlu()
    print(report("Word lists", score(rows, lex.classify)))
    if a.llm:
        print(report("Language model (falls back to the word lists when it fails)", asyncio.run(llm_scores(rows))))


if __name__ == "__main__":
    main()
