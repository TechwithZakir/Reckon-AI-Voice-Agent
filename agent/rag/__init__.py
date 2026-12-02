"""Knowledge-base retrieval. build_kb_search(cfg) gives the agent its search function."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from .retrieve import KbRetriever, MemoryChunkSource, PgChunkSource, make_kb_search


def build_kb_search(cfg: dict[str, Any], pool=None) -> Callable[[str], Awaitable[list[dict]]]:
    """cfg is the whole tenant config. `data.source: postgres` reads kb_chunks; otherwise the seed data is searched."""
    if cfg.get("data", {}).get("source", "memory") == "postgres":
        from ..db import PgPool
        source = PgChunkSource(pool or PgPool(timeout_s=3.0))  # connecting is allowed to take a moment; the search itself is held to budget_ms
    else:
        from ..ai.sources import MemorySources
        source = MemoryChunkSource(MemorySources())
    kb = cfg.get("kb", {})
    retriever = KbRetriever(source, min_coverage=kb.get("min_coverage", 0.6))
    search = make_kb_search(retriever, kb.get("budget_ms", 300))
    search.warm = retriever.warm  # type: ignore[attr-defined]  load the passages before the first question, off the reply path
    search.aclose = _noop if pool is not None or not hasattr(source, "aclose") else source.aclose  # type: ignore[attr-defined]  a shared pool is closed by whoever made it
    return search


async def _noop() -> None:
    return None
