"""Console list and save endpoints, run on MemorySources always and PgSources when TEST_PG_DSN is set."""
import httpx
import pytest
from conftest import DSN, pg_schema

from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, FakeBackend
from api.app import create_app, parse_tokens

H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = "v:viewer,qa:qa,sup:supervisor,adm:admin"


@pytest.fixture(params=["memory", "postgres"])
async def api(request):
    async def make(data):
        crm = MemoryAdapter()
        app = create_app(crm=crm, data=data, llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens(TOKENS))
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    if request.param == "memory":
        c = await make(MemorySources())
        yield c
        await c.aclose()
    elif not DSN:
        pytest.skip("set TEST_PG_DSN to run the Postgres variant")
    else:
        from agent.ai.sources_pg import PgSources
        async with pg_schema() as pool:
            c = await make(PgSources(pool))
            yield c
            await c.aclose()


async def test_lists_and_role_gates(api):
    calls = (await api.get("/api/calls", headers=H("v"))).json()
    assert {"1042", "1041", "1040", "1038"} <= {c["id"] for c in calls} and "phone" not in str(calls)
    assert (await api.get("/api/calls")).status_code == 401
    assert (await api.get("/api/customers", headers=H("qa"))).status_code == 403  # customer records need supervisor
    cust = (await api.get("/api/customers", headers=H("sup"))).json()
    assert any(c["id"] == "C-1001" and c["call_ids"] == ["1042"] for c in cust)
    assert "@" not in str(cust)  # no emails in the list
    assert len((await api.get("/api/live", headers=H("v"))).json()) == 2
    assert {k["id"] for k in (await api.get("/api/kb", headers=H("v"))).json()} >= {"KB-01", "KB-02", "KB-06", "KB-07"}


async def test_call_detail_needs_qa_and_404(api):
    assert (await api.get("/api/calls/1042", headers=H("v"))).status_code == 403
    d = (await api.get("/api/calls/1042", headers=H("qa"))).json()
    assert d["call"]["id"] == "1042" and d["transcript"] == [] and d["tools"] == []
    assert (await api.get("/api/calls/nope", headers=H("qa"))).status_code == 404


async def test_review_save_roundtrip_and_validation(api):
    body = {"accuracy": 4, "tone": 3, "escalation": "late", "defects": ["Late handoff"], "comment": "Offer a person sooner"}
    assert (await api.post("/api/reviews/1040", json=body, headers=H("v"))).status_code == 403
    assert (await api.get("/api/reviews/1040", headers=H("qa"))).status_code == 404
    assert (await api.post("/api/reviews/1040", json=body, headers=H("qa"))).status_code == 200
    got = (await api.get("/api/reviews/1040", headers=H("qa"))).json()
    assert got["accuracy"] == 4 and got["escalation"] == "late" and got["defects"] == ["Late handoff"] and got["comment"] == "Offer a person sooner"
    assert (await api.post("/api/reviews/1040", json={**body, "accuracy": 5}, headers=H("qa"))).status_code == 200  # a re-save replaces
    assert (await api.get("/api/reviews/1040", headers=H("qa"))).json()["accuracy"] == 5
    assert (await api.post("/api/reviews/1040", json={**body, "accuracy": 9}, headers=H("qa"))).status_code == 422
    assert (await api.post("/api/reviews/1040", json={**body, "defects": ["made up"]}, headers=H("qa"))).status_code == 422
    assert (await api.post("/api/reviews/1040", json={**body, "escalation": "missed"}, headers=H("qa"))).status_code == 200
    assert (await api.post("/api/reviews/zzz", json=body, headers=H("qa"))).status_code == 404


async def test_kb_create_update_and_validation(api):
    art = {"title": "Friday delivery", "status": "Draft", "lang": "bn + en", "owner": "Ops", "valid_to": "2027-01-31",
           "spoken_en": "We deliver Saturday to Thursday.", "body": "Full text"}
    assert (await api.post("/api/kb", json=art, headers=H("v"))).status_code == 403
    made = await api.post("/api/kb", json=art, headers=H("qa"))
    assert made.status_code == 201
    new = made.json()
    assert new["id"] not in ("KB-01", "KB-02", "KB-06", "KB-07") and new["title"] == "Friday delivery"
    upd = await api.put(f"/api/kb/{new['id']}", json={**art, "status": "Published"}, headers=H("qa"))
    assert upd.status_code == 200 and upd.json()["status"] == "Published"
    listed = {k["id"]: k for k in (await api.get("/api/kb", headers=H("v"))).json()}
    assert listed[new["id"]]["status"] == "Published" and listed[new["id"]]["spoken_en"].startswith("We deliver")
    assert (await api.put("/api/kb/KB-999", json=art, headers=H("qa"))).status_code == 404
    assert (await api.post("/api/kb", json={**art, "status": "Live"}, headers=H("qa"))).status_code == 422
    assert (await api.post("/api/kb", json={**art, "valid_to": "tomorrow"}, headers=H("qa"))).status_code == 422
