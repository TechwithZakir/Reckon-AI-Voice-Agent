import asyncio
from datetime import date

import pytest

from agent.ai.sources import KbRow, MemorySources
from agent.rag import build_kb_search
from agent.rag.ingest import chunks_for
from agent.rag.retrieve import KbRetriever, MemoryChunkSource, make_kb_search
from agent.rag.text import chunk_text, tokens

ARTICLES = [
    KbRow("KB-01", "Opening hours", "Published", spoken_en="We are open Saturday to Thursday, 9 am to 6 pm. We are closed on Fridays."),
    KbRow("KB-02", "Return and refund policy", "Published", spoken_en="Items can be returned within seven days of delivery.",
          spoken_bn="ডেলিভারির সাত দিনের মধ্যে পণ্য ফেরত দেওয়া যাবে।"),
    KbRow("KB-03", "Payment methods", "Published", body="We accept cash on delivery, bKash, Nagad and major cards. Instalments are not offered."),
    KbRow("KB-06", "Eid holiday schedule", "Published", valid_to="2026-06-30", spoken_en="The office is closed for Eid from 10 to 14 June."),
    KbRow("KB-07", "Warranty terms", "Draft", spoken_en="Six month limited warranty on most products."),
    KbRow("KB-08", "In review article", "In review", spoken_en="Delivery to Chittagong takes three days."),
]


class Data(MemorySources):
    async def kb(self):
        return list(ARTICLES)


def retriever(**kw):
    return KbRetriever(MemoryChunkSource(Data(), today=lambda: date(2026, 11, 28)), **kw)


def test_bangla_words_keep_their_vowel_signs():
    assert tokens("ডেলিভারির সাত দিনের মধ্যে পণ্য ফেরত দেওয়া যাবে।") == ["ডেলিভারির", "সাত", "দিনের", "মধ্যে", "পণ্য", "ফেরত", "দেওয়া", "যাবে"]
    assert tokens("Returns are accepted") == ["return", "accepted"] and tokens("What is the policy?") == ["policy"]


def test_chunking_keeps_sentences_whole():
    text = "One short sentence. " * 30
    pieces = chunk_text(text, 100)
    assert all(len(p) <= 100 for p in pieces) and " ".join(pieces).replace("  ", " ") == text.strip()
    assert chunks_for(ARTICLES[1]) == ["Items can be returned within seven days of delivery.", "ডেলিভারির সাত দিনের মধ্যে পণ্য ফেরত দেওয়া যাবে।"]


async def test_finds_the_right_passage_in_english_and_bangla():
    r = retriever()
    hit = await r.search("What is your return policy?")
    assert hit[0]["id"].startswith("KB-02") and "seven days" in hit[0]["text"]
    bn = await r.search("পণ্য ফেরত দেওয়া যাবে কি?")
    assert bn and bn[0]["id"].startswith("KB-02")
    pay = await r.search("do you accept bKash")
    assert pay[0]["id"].startswith("KB-03")


async def test_abstains_when_the_kb_does_not_know():
    r = retriever()
    assert await r.search("Can I change my delivery time slot?") == []
    assert await r.search("") == [] and await r.search("what is the") == []


async def test_expired_draft_and_in_review_articles_are_never_returned():
    r = retriever(min_coverage=0.2)
    for q in ("Eid holiday schedule closed", "warranty on products", "delivery to Chittagong"):
        assert not any(p["id"].split("#")[0] in ("KB-06", "KB-07", "KB-08") for p in await r.search(q)), q


async def test_never_more_than_four_passages():
    many = [KbRow(f"KB-{i:02d}", "Delivery info", "Published", spoken_en="Delivery takes two days inside Dhaka.") for i in range(10, 20)]

    class D(MemorySources):
        async def kb(self): return many
    hits = await KbRetriever(MemoryChunkSource(D())).search("delivery takes days")
    assert len(hits) == 4


async def test_slow_or_broken_retrieval_means_no_passages_not_a_stalled_call():
    class Slow:
        async def search(self, q):
            await asyncio.sleep(1)
            return [{"id": "x"}]

    class Broken:
        async def search(self, q): raise RuntimeError("db down")
    assert await make_kb_search(Slow(), budget_ms=50)("anything") == []
    assert await make_kb_search(Broken(), budget_ms=50)("anything") == []


async def test_index_refreshes_after_the_ttl():
    now = [0.0]
    r = KbRetriever(MemoryChunkSource(Data(), today=lambda: date(2026, 11, 28)), ttl_s=60, clock=lambda: now[0])
    assert await r.search("bKash")
    ARTICLES.append(KbRow("KB-09", "Gift cards", "Published", spoken_en="Gift cards never expire."))
    try:
        assert await r.search("gift cards expire") == []  # still the old index
        now[0] = 61
        assert (await r.search("gift cards expire"))[0]["id"].startswith("KB-09")
    finally:
        ARTICLES.pop()


async def test_tools_use_it_and_empty_means_abstain():
    from agent.crm.memory import MemoryAdapter
    from agent.state_machine import CallSession
    from agent.tools.core import Tools

    async def sms(*a): pass
    t = Tools(MemoryAdapter(), CallSession(phone="x"), sms, kb_search=make_kb_search(retriever()))
    assert (await t.search_knowledge_base("return policy"))["passages"][0]["id"].startswith("KB-02")
    assert (await t.search_knowledge_base("do you sell cars"))["passages"] == []


def test_build_kb_search_from_config_uses_seed_data():
    assert callable(build_kb_search({"data": {"source": "memory"}}))


@pytest.mark.skipif(not __import__("os").environ.get("TEST_PG_DSN"), reason="set TEST_PG_DSN")
async def test_postgres_chunks_follow_article_saves():
    from conftest import pg_schema
    from agent.ai.sources_pg import PgSources
    from agent.rag.retrieve import PgChunkSource
    async with pg_schema() as pool:
        src = PgSources(pool)
        new = await src.kb_save(None, {"title": "Friday delivery", "lang": "bn + en", "status": "Published", "owner": "Ops", "valid_to": None,
                                       "spoken_bn": "", "spoken_en": "We deliver on Fridays from 10 am to 2 pm.", "body": ""}, "t")
        r = KbRetriever(PgChunkSource(pool))
        assert (await r.search("Do you deliver on Friday?"))[0]["id"].startswith(new.id)
        await src.kb_save(new.id, {"title": "Friday delivery", "lang": "bn + en", "status": "Expired", "owner": "Ops", "valid_to": None,
                                   "spoken_bn": "", "spoken_en": "We deliver on Fridays from 10 am to 2 pm.", "body": ""}, "t")
        assert await KbRetriever(PgChunkSource(pool)).search("Do you deliver on Friday?") == []  # no longer Published
