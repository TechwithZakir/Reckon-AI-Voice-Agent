"""Turn knowledge-base articles into retrievable chunks (table kb_chunks). Run `python -m agent.rag.ingest` to rebuild all."""
from __future__ import annotations

import asyncio

from ..ai.sources import KbRow
from .text import chunk_text


def chunks_for(a: KbRow) -> list[str]:
    """Spoken answers first (they are what the agent says), then the full text. Duplicates are dropped."""
    seen, out = set(), []
    for field in (a.spoken_en, a.spoken_bn, a.body):
        for piece in chunk_text(field or ""):
            if piece not in seen:
                seen.add(piece)
                out.append(piece)
    return out


async def ingest_article(con, a: KbRow) -> int:
    """Replace the article's chunks using an open connection (callers wrap this in their own transaction)."""
    await con.execute("DELETE FROM kb_chunks WHERE article_id = $1", a.id)
    pieces = chunks_for(a)
    for i, text in enumerate(pieces):
        await con.execute("INSERT INTO kb_chunks (article_id, ord, text) VALUES ($1, $2, $3)", a.id, i, text)
    return len(pieces)


async def ingest_all(pool) -> int:
    from ..ai.sources_pg import PgSources
    total = 0
    arts = await PgSources(pool).kb()
    async with pool.guard() as con:
        async with con.transaction():
            for a in arts:
                total += await ingest_article(con, a)
    return total


def main() -> None:
    from ..db import PgPool
    print("chunks written:", asyncio.run(ingest_all(PgPool())))


if __name__ == "__main__":
    main()
