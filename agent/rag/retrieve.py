"""Knowledge-base retrieval for the agent: at most 4 passages, or none (abstain), inside a time budget.

Scoring is IDF-weighted term coverage: the share of the question's informative terms (by rarity) found in a chunk. A question
about something the knowledge base never mentions scores near zero and gets no passages, so the agent says it is not sure
instead of improvising. Only Published, unexpired articles are searched. Semantic (vector) search can be blended in once an
embedding model is chosen; it is not part of this version.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from datetime import date
from typing import Awaitable, Callable, Protocol

from ..ai.sources import DataSources
from .ingest import chunks_for
from .text import tokens

log = logging.getLogger("rag")
MAX_PASSAGES = 4


@dataclass
class Chunk:
    article_id: str
    ord: int
    title: str
    text: str


class ChunkSource(Protocol):
    async def load(self) -> list[Chunk]: ...


class MemoryChunkSource:
    def __init__(self, data: DataSources, today: Callable[[], date] = date.today) -> None:
        self.data, self.today = data, today

    async def load(self) -> list[Chunk]:
        out = []
        for a in await self.data.kb():
            if a.status != "Published" or (a.valid_to and a.valid_to < self.today().isoformat()):
                continue
            out += [Chunk(a.id, i, a.title, t) for i, t in enumerate(chunks_for(a))]
        return out


class PgChunkSource:
    def __init__(self, pool) -> None:
        self.pool = pool

    async def load(self) -> list[Chunk]:
        async with self.pool.guard() as con:
            rows = await con.fetch(
                """SELECT c.article_id, c.ord, a.title, c.text FROM kb_chunks c JOIN kb_articles a ON a.id = c.article_id
                   WHERE a.status = 'Published' AND (a.valid_to IS NULL OR a.valid_to >= current_date) ORDER BY c.article_id, c.ord""")
        return [Chunk(r["article_id"], r["ord"], r["title"], r["text"]) for r in rows]

    async def aclose(self) -> None:
        await self.pool.close()


class KbRetriever:
    def __init__(self, source: ChunkSource, *, min_coverage: float = 0.6, ttl_s: float = 60, clock: Callable[[], float] = time.monotonic) -> None:
        self.source, self.min_coverage, self.ttl_s, self.clock = source, min_coverage, ttl_s, clock
        self._index: tuple[list[Chunk], list[set[str]], list[set[str]], dict[str, float]] | None = None
        self._at = 0.0

    async def _load(self):
        if self._index is None or self.clock() - self._at > self.ttl_s:
            chunks = await self.source.load()
            texts = [set(tokens(c.text)) for c in chunks]
            sets = [set(tokens(c.title)) | t for c, t in zip(chunks, texts)]
            n = len(chunks)
            df: dict[str, int] = {}
            for s in sets:
                for t in s:
                    df[t] = df.get(t, 0) + 1
            self._index, self._at = (chunks, sets, texts, {t: math.log(1 + n / (1 + d)) for t, d in df.items()}), self.clock()
        return self._index

    async def warm(self) -> None:
        """Load the passages now. A failure is ignored: the first search tries again."""
        try:
            await self._load()
        except Exception as e:  # noqa: BLE001
            log.warning("knowledge base warm-up failed (%s)", type(e).__name__)

    async def search(self, query: str) -> list[dict]:
        chunks, sets, texts, idf = await self._load()
        q = list(dict.fromkeys(tokens(query)))
        if not q or not chunks:
            return []
        unseen = math.log(1 + len(chunks))  # a term no chunk contains is as informative as a rare one, and counts against coverage
        weight = {t: idf.get(t, unseen) for t in q}
        total = sum(weight.values())
        # Title words count, so "return policy" finds the return article; ties go to the chunk whose own text matches most.
        scored = sorted(((-sum(weight[t] for t in q if t in s) / total, -sum(weight[t] for t in q if t in texts[i]) / total, i)
                         for i, s in enumerate(sets)))
        return [{"id": f"{chunks[i].article_id}#{chunks[i].ord}", "title": chunks[i].title, "text": chunks[i].text, "score": round(-c, 3)}
                for c, _, i in scored[:MAX_PASSAGES] if -c >= self.min_coverage]


def make_kb_search(retriever: KbRetriever, budget_ms: int = 300) -> Callable[[str], Awaitable[list[dict]]]:
    """The callable Tools expects. Slow or failing retrieval means no passages (the agent abstains); it never blocks the call."""
    async def search(query: str) -> list[dict]:
        try:
            return await asyncio.wait_for(retriever.search(query), budget_ms / 1000)
        except Exception as e:  # noqa: BLE001 - includes timeouts and database errors
            log.warning("knowledge base search failed (%s); returning no passages", type(e).__name__)
            return []
    return search
