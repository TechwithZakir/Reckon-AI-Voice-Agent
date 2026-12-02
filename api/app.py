"""Admin API behind the console. Every screen in the mock maps to an endpoint here.

Auth is a placeholder: static bearer tokens from API_TOKENS="token:role,token:role" (roles viewer < qa < supervisor < admin).
Replace with your SSO before production. The browser must never hold the CRM, LLM or telephony credentials.
"""
from __future__ import annotations

import os
from dataclasses import asdict
from typing import Literal

import hmac
import time

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from agent import metrics
from agent.ai import assist
from agent.ai.assist import REVIEW_DEFECTS
from agent.ai.ask import ROLE_RANK, AskService
from agent.ai.llm import Llm
from agent.ai.sources import DataSources
from datetime import datetime

from agent.crm.admin import AdminConflict, AdminInvalid, AdminNotFound, CASE_STATUSES, ORDER_STATUSES, TIERS
from agent.crm.base import CrmAdapter
from agent.dialer import DialRefused, Dialer
from agent.flags import KILL_SWITCH, MemoryFlags
from agent.ai.sources import mask_phone

from .auth import AuthError, Principal, StaticAuth, parse_tokens  # noqa: F401  (parse_tokens is re-exported)


class StartCall(BaseModel):
    to: str = Field(min_length=7, max_length=20)
    from_number: str
    mode: Literal["ai", "human"] = "ai"


class HoldBody(BaseModel):
    on: bool


class ModeBody(BaseModel):
    mode: Literal["ai", "human"]


class WrapBody(BaseModel):
    disposition: Literal["Resolved", "Callback", "No answer", "Wrong number"]
    note: str = Field("", max_length=2000)
    summary: str = Field("", max_length=4000)


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    sources: dict[str, bool] = {"calls": True, "customers": True, "kb": True}


class CustomerBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=7, max_length=24)
    email: str | None = Field(None, max_length=200)
    tier: Literal[TIERS] | None = None


class OrderBody(BaseModel):
    customer_id: str = Field(min_length=1, max_length=40)
    status: Literal[ORDER_STATUSES]
    eta: str = Field("", max_length=120)


class NewOrderBody(OrderBody):
    ref: str = Field(min_length=1, max_length=40)


class CaseCreateBody(BaseModel):
    customer_id: str = Field(min_length=1, max_length=40)
    subject: str = Field(min_length=1, max_length=240)
    description: str = Field("", max_length=4000)


class CaseStatusBody(BaseModel):
    status: Literal[CASE_STATUSES]


class NoteBody(BaseModel):
    note: str = Field(min_length=1, max_length=2000)


class SlotsBody(BaseModel):
    service: str = Field(min_length=1, max_length=80)
    start: datetime
    minutes: int = Field(30, ge=5, le=480)
    count: int = Field(1, ge=1, le=60)


class TestSetBody(BaseModel):
    note: str = Field("", max_length=300)


class LineBody(BaseModel):
    kind: str = Field(max_length=10)
    name: str = Field(max_length=80)
    caller_id: str = Field("", max_length=40)
    address: str = Field("", max_length=300)
    numbers: list[str] = []
    allowed_addresses: list[str] = []
    username: str = Field("", max_length=140)
    priority: int = 1
    note: str = Field("", max_length=300)
    password: str | None = Field(None, max_length=200)


class LinePasswordBody(BaseModel):
    password: str = Field(max_length=200)


class ServiceBody(BaseModel):
    enabled: bool


class ApplyBody(BaseModel):
    allow_open_inbound: bool = False


class VoiceTestBody(BaseModel):
    phone: str = Field(default="", max_length=30)
    dry_run: bool = True


class SetupBody(BaseModel):
    username: str = Field(max_length=60)
    name: str = Field(max_length=100)
    password: str = Field(max_length=300)


class LoginBody(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=300)


class PasswordBody(BaseModel):
    current: str = Field(max_length=300)
    new: str = Field(max_length=300)


class NewUserBody(BaseModel):
    username: str = Field(max_length=60)
    name: str = Field(max_length=100)
    role: str = Field(max_length=20)
    password: str = Field(max_length=300)


class UserPatchBody(BaseModel):
    name: str | None = Field(None, max_length=100)
    role: str | None = Field(None, max_length=20)
    active: bool | None = None


class ResetBody(BaseModel):
    password: str = Field(max_length=300)


class SettingsBody(BaseModel):
    settings: dict
    note: str = Field("", max_length=200)

class SecretBody(BaseModel):
    value: str = Field(min_length=1, max_length=4000)

class ChatStartBody(BaseModel):
    phone: str = Field(min_length=3, max_length=32)
    dry_run: bool = True
    outbound: bool = False


class ChatSayBody(BaseModel):
    text: str = Field(max_length=2000)


class KillBody(BaseModel):
    on: bool


class DraftBody(BaseModel):
    article_id: str | None = None
    body: str = ""
    lang: Literal["en", "bn"] = "en"


class PromptBody(BaseModel):
    prompt: str = Field(max_length=20000)
    stats: dict = {}


class KbBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    lang: Literal["bn", "en", "bn + en"] = "bn + en"
    status: Literal["Published", "In review", "Draft", "Expired"] = "Draft"
    owner: str = Field("", max_length=100)
    valid_to: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    spoken_bn: str = Field("", max_length=2000)
    spoken_en: str = Field("", max_length=2000)
    body: str = Field("", max_length=20000)


class ReviewBody(BaseModel):
    accuracy: int = Field(ge=1, le=5)
    tone: int = Field(ge=1, le=5)
    escalation: Literal["ok", "late", "unnecessary", "missed"]
    defects: list[str] = []
    comment: str = Field("", max_length=2000)


class WrapupAiBody(BaseModel):
    transcript: list[dict] = []
    tools: list[str] = []


def create_app(*, crm: CrmAdapter, data: DataSources, llm: Llm, dialer: Dialer, tokens: dict[str, str] | None = None,
               webhook_verifier=None, auth=None, flags=None, metrics_token: str | None = None, crm_admin=None, sync_pool=None, auth_public: dict | None = None,
               chat_factory=None, chat_sessions=None, appstore=None, integrations=None, config: dict | None = None, users=None, room_control=None, lines=None) -> FastAPI:
    """webhook_verifier(body, authorization) -> {"event", "room", "identity"}; raises if the signature is bad. None disables the webhook (503).
    auth: an object with `async authenticate(token) -> Principal` (api.auth); default is the static `tokens`.
    flags: shared runtime switches (agent.flags); default is in-process. metrics_token: bearer token Prometheus uses for /metrics (unset: 404)."""
    app = FastAPI(title="Reckon AI Voice Agent API", description="Admin API of the Reckon AI Voice Agent, developed by Reckon Technologies Ltd.")
    cfg = config or {}
    auth = auth or StaticAuth(tokens if tokens is not None else parse_tokens(os.environ.get("API_TOKENS", "")))
    flags = flags or MemoryFlags()
    dialer.ai_blocked = lambda: flags.is_on(KILL_SWITCH)
    ask = AskService(data, llm)

    @app.middleware("http")
    async def watch(request: Request, call_next):
        t0 = time.perf_counter()
        resp = await call_next(request)
        if request.url.path.startswith(("/api", "/webhooks")):
            metrics.http_requests_total(f"{resp.status_code // 100}xx")
            metrics.http_seconds(time.perf_counter() - t0)
            resp.headers["Cache-Control"] = "no-store"
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        return resp

    async def log(p: Principal, action: str, target: str, detail: dict | None = None) -> None:
        """Who did what. A failure to write the audit row must not undo the action the person already took, but it is logged loudly."""
        try:
            await data.audit(p.name, action, target, detail or {})
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger("audit").exception("audit write failed for %s %s", action, target)

    def need(min_role: str):
        async def dep(authorization: str = Header(default="")) -> Principal:
            try:
                p = await auth.authenticate(authorization.removeprefix("Bearer ").strip())
            except AuthError as e:
                raise HTTPException(e.status, e.message)
            if ROLE_RANK[p.role] < ROLE_RANK[min_role]:
                raise HTTPException(403, f"requires role {min_role}")
            return p
        return dep

    def refuse(exc: DialRefused):
        raise HTTPException(422, {"refused": exc.reason})

    @app.get("/api/auth/config")
    async def auth_config():
        """Public: how the console should sign people in (nothing secret)."""
        extra = {"needs_setup": await users.needs_setup()} if users is not None and (auth_public or {}).get("mode") == "local" else {}
        return {**(auth_public or {"mode": "static"}), **extra, "company": cfg.get("company", ""), "tenant": cfg.get("tenant", "")}

    @app.get("/api/me")
    async def me(p: Principal = Depends(need("viewer"))):
        return {"name": p.name, "username": p.name, "role": p.role}

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    # ----- Dialer and agent dock -----
    @app.post("/api/dialer/calls", status_code=201)
    async def start_call(b: StartCall, p: Principal = Depends(need("supervisor"))):
        try:
            c = await dialer.start(b.to, b.from_number, b.mode, p.name)
        except DialRefused as e:
            metrics.dial_total("refused")
            await log(p, "dialer.refused", mask_phone(b.to), {"reason": e.reason, "mode": b.mode})
            refuse(e)
        await log(p, "dialer.start", c.id, {"to": mask_phone(c.to), "from": c.from_number, "mode": c.mode, "crm_match": c.customer_id is not None})
        return c.public()

    @app.get("/api/dialer/calls")
    async def recent(p: Principal = Depends(need("supervisor"))):
        return await dialer.recent()

    async def _get(call_id: str):
        try:
            return await dialer.get(call_id)
        except KeyError:
            raise HTTPException(404, "call not found") from None

    @app.get("/api/dialer/calls/{call_id}")
    async def get_call(call_id: str, p: Principal = Depends(need("supervisor"))):
        return (await _get(call_id)).public()

    @app.post("/api/dialer/calls/{call_id}/hangup")
    async def hangup(call_id: str, p: Principal = Depends(need("supervisor"))):
        await _get(call_id)
        c = await dialer.hangup(call_id, p.name)
        await log(p, "dialer.hangup", call_id, {"state": c.state})
        return c.public()

    @app.post("/api/dialer/calls/{call_id}/join")
    async def join_call(call_id: str, p: Principal = Depends(need("supervisor"))):
        """A short-lived LiveKit token that lets this person speak on the call from their browser's microphone. Only for a call that is connected and is theirs."""
        c = await _get(call_id)
        url, key, secret = (os.environ.get(k, "") for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"))
        if not (url and key and secret):
            raise HTTPException(503, "LiveKit is not set up. Add its URL, key and secret on the Integrations page.")
        if c.state not in ("connected", "dialing") or c.actor != p.name:
            raise HTTPException(409, "you can join only a call you placed that is still going")
        from livekit import api as lk
        token = (lk.AccessToken(key, secret).with_identity(f"staff-{p.name}"[:60]).with_name(p.name).with_ttl(__import__("datetime").timedelta(minutes=30))
                 .with_grants(lk.VideoGrants(room_join=True, room=c.room, can_publish=True, can_subscribe=True)).to_jwt())
        await log(p, "dialer.join", call_id)
        return {"url": url, "token": token}

    @app.post("/api/voicetest", status_code=201)
    async def voice_test(b: VoiceTestBody, p: Principal = Depends(need("supervisor"))):
        """A voice test from the browser's microphone, with no phone line: a new LiveKit room, the agent dispatched into it, and a short-lived token for this person.
        The caller is whoever the number belongs to; with dry_run on, cases, notes and bookings are only pretended."""
        url, key, secret = (os.environ.get(k, "") for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"))
        if not (url and key and secret):
            raise HTTPException(503, "LiveKit is not set up. Add its URL, key and secret on the Integrations page.")
        import json as _json
        from agent.crm.base import normalize_phone
        import uuid as _uuid
        from datetime import timedelta
        from livekit import api as lk
        room = "voicetest-" + _uuid.uuid4().hex[:10]
        meta = _json.dumps({"direction": "inbound", "test": True, "dry_run": b.dry_run, "phone": normalize_phone(b.phone) if b.phone.strip() else "", "call_id": "test-" + room[-10:]})
        token = (lk.AccessToken(key, secret).with_identity(f"tester-{p.name}"[:60]).with_name(p.name).with_ttl(timedelta(minutes=30))
                 .with_grants(lk.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True))
                 .with_room_config(lk.RoomConfiguration(agents=[lk.RoomAgentDispatch(agent_name="voice-agent", metadata=meta)])).to_jwt())
        await log(p, "voicetest.start", room, {"dry_run": b.dry_run})
        return {"url": url, "token": token, "room": room}

    @app.post("/api/dialer/calls/{call_id}/hold")
    async def hold(call_id: str, b: HoldBody, p: Principal = Depends(need("supervisor"))):
        await _get(call_id)
        try:
            c = await dialer.hold(call_id, b.on, p.name)
        except DialRefused as e:
            refuse(e)
        await log(p, "dialer.hold", call_id, {"on": b.on})
        return c.public()

    @app.post("/api/dialer/calls/{call_id}/mode")
    async def mode(call_id: str, b: ModeBody, p: Principal = Depends(need("supervisor"))):
        await _get(call_id)
        try:
            c = await dialer.set_mode(call_id, b.mode, p.name)
        except DialRefused as e:
            refuse(e)
        await log(p, "dialer.takeover" if b.mode == "human" else "dialer.handback", call_id, {"mode": b.mode})
        return c.public()

    @app.post("/api/dialer/calls/{call_id}/wrapup")
    async def wrapup(call_id: str, b: WrapBody, p: Principal = Depends(need("supervisor"))):
        await _get(call_id)
        try:
            c = await dialer.wrapup(call_id, b.disposition, b.note, b.summary, p.name)
        except DialRefused as e:
            refuse(e)
        await log(p, "dialer.wrapup", call_id, {"disposition": b.disposition})  # the note and summary stay in the CRM, not the audit log
        return c.public()

    @app.post("/webhooks/livekit")
    async def livekit_webhook(request: Request, authorization: str = Header(default="")):
        """LiveKit server webhooks. The signature is checked against the raw body before anything is read from it.
        Only hang-ups are handled here; "answered" comes from the dialer's own SIP call (LiveKitBackend.bind)."""
        if webhook_verifier is None:
            raise HTTPException(503, "webhook verification is not configured")
        body = (await request.body()).decode("utf-8", "replace")
        try:
            ev = webhook_verifier(body, authorization)
        except Exception:  # noqa: BLE001 - missing, forged, expired or mismatched-body signatures all land here
            raise HTTPException(401, "invalid webhook signature")
        room, identity = ev.get("room", ""), ev.get("identity", "")
        if (ev.get("event") == "room_finished" or (ev.get("event") == "participant_left" and identity.startswith("callee-"))) and await dialer.exists(room):
            await dialer.mark_remote_hangup(room)
        return {"ok": True}

    # ----- Ask AI agent -----
    @app.post("/api/ask")
    async def ask_ai(b: AskBody, p: Principal = Depends(need("viewer"))):
        r = await ask.answer(b.question, b.sources, p.role)
        return {"ai": True, "text": r.text, "refs": [{"label": l, "route": rt} for l, rt in r.refs], "abstained": r.abstained}

    # ----- AI assist cards -----
    @app.get("/api/ai/insights")
    async def insights(p: Principal = Depends(need("viewer"))):
        return await assist.insights(data)

    async def _call(call_id: str):
        c = next((x for x in await data.calls() if x.id == call_id), None)
        if not c:
            raise HTTPException(404, "call not found")
        return c

    @app.get("/api/ai/calls/{call_id}/analysis")
    async def analysis(call_id: str, p: Principal = Depends(need("qa"))):
        return assist.call_analysis(await _call(call_id))

    @app.get("/api/ai/reviews/{call_id}/suggestion")
    async def suggestion(call_id: str, p: Principal = Depends(need("qa"))):
        return assist.review_suggestion(await _call(call_id))

    @app.get("/api/ai/customers/{customer_id}/brief")
    async def brief(customer_id: str, p: Principal = Depends(need("supervisor"))):
        c = next((x for x in await data.customers() if x.id == customer_id), None)
        if not c:
            raise HTTPException(404, "customer not found")
        last = next((x for x in await data.calls() if c.call_ids and x.id == c.call_ids[0]), None)
        return assist.customer_brief(c, last)

    @app.get("/api/ai/kb/gaps")
    async def gaps(p: Principal = Depends(need("qa"))):
        return await assist.kb_gaps(data)

    @app.post("/api/ai/kb/draft")
    async def draft(b: DraftBody, p: Principal = Depends(need("qa"))):
        art = next((k for k in await data.kb() if k.id == b.article_id), None) if b.article_id else None
        return await assist.kb_draft(llm, art, b.body, b.lang)

    @app.post("/api/ai/prompt-review")
    async def prompt_review(b: PromptBody, p: Principal = Depends(need("admin"))):
        return await assist.prompt_review(llm, b.prompt, b.stats)

    @app.post("/api/ai/wrapup")
    async def ai_wrapup(b: WrapupAiBody, p: Principal = Depends(need("supervisor"))):
        return await assist.wrapup(llm, b.transcript, b.tools)

    # ----- Console data: lists and human-approved saves. Nothing here is written by an AI suggestion. -----
    @app.get("/api/calls")
    async def list_calls(p: Principal = Depends(need("viewer"))):
        return [asdict(c) for c in await data.calls()]

    @app.get("/api/calls/{call_id}")
    async def call_detail(call_id: str, p: Principal = Depends(need("qa"))):
        c = await _call(call_id)
        from agent.ai.cost import call_cost
        d = await data.call_detail(call_id) or {"transcript": [], "tools": []}
        pricing = (await appstore.current())["pricing"] if appstore else None
        return {"call": asdict(c), **d, "cost": call_cost(pricing, c.dur, d.get("usage")), "has_audio": bool(await data.recording_key(call_id))}

    @app.get("/api/calls/{call_id}/audio")
    async def call_audio(call_id: str, p: Principal = Depends(need("qa"))):
        """A short-lived signed link to the call's recording. Listening to a call is recorded in the audit log."""
        from agent.recording import PRESIGN_SECONDS, build_store
        await _call(call_id)
        key = await data.recording_key(call_id)
        if not key:
            raise HTTPException(404, "this call was not recorded")
        store = build_store(secret=link_secret())
        if store is None:
            raise HTTPException(503, "recording storage is not set up: add it on the Integrations page")
        await log(p, "calls.audio", call_id)
        return {"url": store.link(key), "expires_in": PRESIGN_SECONDS, "storage": store.kind}

    @app.get("/api/recordings/file", include_in_schema=False)
    async def recording_file(t: str = ""):
        """Serves a recording kept in a local folder to anyone holding a valid, unexpired signed link (made for a signed-in QA reviewer by the call's audio endpoint)."""
        from fastapi.responses import FileResponse
        from agent.recording import LocalStore, build_store
        store = build_store(secret=link_secret())
        path = store.open_link(t) if isinstance(store, LocalStore) else None
        if path is None:
            raise HTTPException(404, "this link is not valid any more: open the call again")
        return FileResponse(path, media_type="audio/ogg", headers={"Cache-Control": "private, no-store"})

    @app.get("/api/customers")
    async def list_customers(p: Principal = Depends(need("supervisor"))):
        return [asdict(c) for c in await data.customers()]

    @app.get("/api/live")
    async def live_calls(p: Principal = Depends(need("viewer"))):
        rows = [asdict(c) for c in await data.live()]
        for r in rows:
            r.pop("room", None)
        if ROLE_RANK[p.role] < ROLE_RANK["qa"]:
            for r in rows:
                r["turns"] = []  # what people said is for QA reviewers and above, like a finished call's transcript
        return rows

    @app.get("/api/kb")
    async def list_kb(p: Principal = Depends(need("viewer"))):
        return [asdict(k) for k in await data.kb()]

    @app.post("/api/kb", status_code=201)
    async def kb_create(b: KbBody, p: Principal = Depends(need("qa"))):
        k = await data.kb_save(None, b.model_dump(), p.name)
        await log(p, "kb.create", k.id, {"title": k.title, "status": k.status})
        return asdict(k)

    @app.put("/api/kb/{article_id}")
    async def kb_update(article_id: str, b: KbBody, p: Principal = Depends(need("qa"))):
        k = await data.kb_save(article_id, b.model_dump(), p.name)
        if k is None:
            raise HTTPException(404, "article not found")
        await log(p, "kb.update", k.id, {"title": k.title, "status": k.status})
        return asdict(k)

    @app.get("/api/reviews/{call_id}")
    async def get_review(call_id: str, p: Principal = Depends(need("qa"))):
        r = await data.get_review(call_id)
        if r is None:
            raise HTTPException(404, "no review for this call")
        return r

    @app.post("/api/reviews/{call_id}")
    async def save_review(call_id: str, b: ReviewBody, p: Principal = Depends(need("qa"))):
        bad = [d for d in b.defects if d not in REVIEW_DEFECTS]
        if bad:
            raise HTTPException(422, f"unknown defect: {bad[0]}")
        await _call(call_id)
        await data.save_review(call_id, b.accuracy, b.tone, b.escalation, b.defects, p.name, b.comment)
        await log(p, "review.save", call_id, {"accuracy": b.accuracy, "tone": b.tone, "escalation": b.escalation, "defects": b.defects})
        return {"call_id": call_id, **b.model_dump(), "reviewer": p.name}

    # ----- Built-in CRM pages: customers, orders, cases, slots and appointments (staff side) -----
    def adm():
        if crm_admin is None:
            raise HTTPException(501, "the built-in CRM is not the active adapter (crm.adapter: builtin_pg or memory)")
        return crm_admin

    async def run(coro):
        try:
            return await coro
        except AdminNotFound as e:
            raise HTTPException(404, f"not found: {e}")
        except AdminConflict as e:
            raise HTTPException(409, str(e))
        except AdminInvalid as e:
            raise HTTPException(422, str(e))

    @app.get("/api/crm/customers")
    async def crm_customers(p: Principal = Depends(need("supervisor"))):
        return await run(adm().customers())

    @app.post("/api/crm/customers", status_code=201)
    async def crm_customer_new(b: CustomerBody, p: Principal = Depends(need("supervisor"))):
        c = await run(adm().save_customer(None, b.model_dump()))
        await log(p, "crm.customer.create", c["id"])
        return c

    @app.put("/api/crm/customers/{customer_id}")
    async def crm_customer_edit(customer_id: str, b: CustomerBody, p: Principal = Depends(need("supervisor"))):
        c = await run(adm().save_customer(customer_id, b.model_dump()))
        await log(p, "crm.customer.update", customer_id)
        return c

    @app.get("/api/crm/orders")
    async def crm_orders(p: Principal = Depends(need("supervisor"))):
        return await run(adm().orders())

    @app.post("/api/crm/orders", status_code=201)
    async def crm_order_new(b: NewOrderBody, p: Principal = Depends(need("supervisor"))):
        o = await run(adm().save_order(b.ref, b.model_dump(exclude={"ref"}), True))
        await log(p, "crm.order.create", o["ref"], {"status": o["status"]})
        return o

    @app.put("/api/crm/orders/{ref}")
    async def crm_order_edit(ref: str, b: OrderBody, p: Principal = Depends(need("supervisor"))):
        o = await run(adm().save_order(ref, b.model_dump(), False))
        await log(p, "crm.order.update", ref, {"status": o["status"]})
        return o

    @app.get("/api/crm/cases")
    async def crm_cases(status: str | None = None, p: Principal = Depends(need("supervisor"))):
        return await run(adm().cases(status))

    @app.get("/api/crm/cases/{case_id}")
    async def crm_case(case_id: str, p: Principal = Depends(need("supervisor"))):
        return await run(adm().get_case(case_id))

    @app.post("/api/crm/cases", status_code=201)
    async def crm_case_new(b: CaseCreateBody, p: Principal = Depends(need("supervisor"))):
        k = await run(adm().create_case(b.customer_id, b.subject, b.description))
        await log(p, "crm.case.create", k["id"])
        return k

    @app.put("/api/crm/cases/{case_id}/status")
    async def crm_case_status(case_id: str, b: CaseStatusBody, p: Principal = Depends(need("supervisor"))):
        k = await run(adm().set_case_status(case_id, b.status))
        await log(p, "crm.case.status", case_id, {"status": b.status})
        return k

    @app.post("/api/crm/cases/{case_id}/notes", status_code=201)
    async def crm_case_note(case_id: str, b: NoteBody, p: Principal = Depends(need("supervisor"))):
        k = await run(adm().add_case_note(case_id, b.note, p.name))
        await log(p, "crm.case.note", case_id)  # the note text stays in the CRM, not the audit log
        return k

    @app.get("/api/crm/slots")
    async def crm_slots(service: str | None = None, p: Principal = Depends(need("supervisor"))):
        return await run(adm().slots(service))

    @app.post("/api/crm/slots", status_code=201)
    async def crm_slots_add(b: SlotsBody, p: Principal = Depends(need("supervisor"))):
        out = await run(adm().add_slots(b.service, b.start, b.minutes, b.count))
        await log(p, "crm.slots.add", b.service, {"count": len(out), "first": out[0]["start"]})
        return out

    @app.delete("/api/crm/slots/{slot_id}", status_code=204)
    async def crm_slot_delete(slot_id: str, p: Principal = Depends(need("supervisor"))):
        await run(adm().delete_slot(slot_id))
        await log(p, "crm.slots.delete", slot_id)

    @app.get("/api/crm/appointments")
    async def crm_appointments(status: str | None = None, p: Principal = Depends(need("supervisor"))):
        return await run(adm().appointments(status))

    @app.post("/api/crm/appointments/{appointment_id}/cancel")
    async def crm_appointment_cancel(appointment_id: str, p: Principal = Depends(need("supervisor"))):
        a = await run(adm().cancel_appointment(appointment_id))
        await log(p, "crm.appointment.cancel", appointment_id)
        return a

    # ----- Try the agent: a text conversation with the same prompt, tools and rules as a call -----
    from agent.chat import ChatModelError, ChatSessions
    chats = chat_sessions or ChatSessions()

    def chat_ready() -> bool:
        return chat_factory is not None and getattr(chat_factory, "ready", lambda: True)()

    def chat_message() -> str:
        from agent import llmconfig
        m = llmconfig.not_ready_message(None, cfg.get("llm")) if hasattr(chat_factory, "ready") else ""
        return (m or "The language model is not set up") + " to talk to the agent. Open Integrations."

    def chat_turn(t) -> dict:
        return t.public()

    def chat_get(sid: str):
        try:
            return chats.get(sid)
        except KeyError:
            raise HTTPException(404, "that test conversation has ended or does not exist")

    @app.get("/api/agent/chat")
    async def chat_info(p: Principal = Depends(need("supervisor"))):
        return {"available": chat_ready(), "message": "" if chat_ready() else chat_message()}

    @app.post("/api/agent/chat")
    async def chat_start(b: ChatStartBody, p: Principal = Depends(need("supervisor"))):
        if not chat_ready():
            raise HTTPException(503, chat_message())
        if not b.dry_run and ROLE_RANK[p.role] < ROLE_RANK["admin"]:
            raise HTTPException(403, "only an admin can run a test conversation that really writes to the CRM")
        try:
            agent = chat_factory(b.phone.strip(), b.dry_run, b.outbound, **({"settings": await appstore.current()} if appstore else {}))
            sid = chats.add(agent)
        except OverflowError:
            raise HTTPException(429, "too many open test conversations; end one first")
        except ChatModelError as e:
            raise HTTPException(503, str(e))
        try:
            turn = await agent.start()
        except ChatModelError as e:
            chats.drop(sid)
            raise HTTPException(502, str(e))
        await log(p, "chat.start", mask_phone(b.phone), {"dry_run": b.dry_run, "outbound": b.outbound})
        return {"id": sid, **chat_turn(turn)}

    @app.post("/api/agent/chat/{sid}")
    async def chat_say(sid: str, b: ChatSayBody, p: Principal = Depends(need("supervisor"))):
        agent = chat_get(sid)
        try:
            turn = await agent.say(b.text)
        except ChatModelError as e:
            raise HTTPException(502, str(e))
        if turn.handed_off or turn.ended:
            await log(p, "chat.end", sid[:6], {"outcome": agent.cs.outcome, "writes": agent.cs.writes})
        return chat_turn(turn)

    @app.delete("/api/agent/chat/{sid}")
    async def chat_drop(sid: str, p: Principal = Depends(need("supervisor"))):
        chats.drop(sid)
        return {"ok": True}

    # ----- Accounts: sign-in, first administrator, user management (auth.mode: local) -----
    from agent.users import UserError

    def need_users():
        if users is None:
            raise HTTPException(501, "this server does not use console accounts (auth.mode is not local)")
        return users

    def fail(e: UserError):
        raise HTTPException(e.status, e.message)

    def issued(token, expires, u) -> dict:
        return {"token": token, "expires_at": expires.isoformat(), "user": {"username": u.username, "name": u.name, "role": u.role}}

    @app.post("/api/auth/setup", status_code=201)
    async def auth_setup(b: SetupBody):
        """The first administrator, created from the sign-in screen while no account exists. Refused once any account exists."""
        svc = need_users()
        try:
            u = await svc.create_first_admin(b.username, b.name, b.password)
            token, expires, u = await svc.login(b.username, b.password)
        except UserError as e:
            fail(e)
        await data.audit(u.username, "auth.setup", u.username, {"role": "admin"})
        return issued(token, expires, u)

    @app.post("/api/auth/login")
    async def auth_login(b: LoginBody):
        svc = need_users()
        try:
            token, expires, u = await svc.login(b.username, b.password)
        except UserError as e:
            await data.audit(b.username.strip().lower()[:40] or "?", "auth.login_failed", "-", {"why": e.status})
            fail(e)
        await data.audit(u.username, "auth.login", u.username, {})
        return issued(token, expires, u)

    @app.post("/api/auth/logout")
    async def auth_logout(authorization: str = Header(default="")):
        if users is not None:
            await users.logout(authorization.removeprefix("Bearer ").strip())
        return {"ok": True}

    @app.post("/api/auth/password")
    async def auth_password(b: PasswordBody, authorization: str = Header(default=""), p: Principal = Depends(need("viewer"))):
        svc = need_users()
        token = authorization.removeprefix("Bearer ").strip()
        u = await svc.resolve(token)
        if u is None:
            raise HTTPException(409, "this sign-in does not belong to a console account")
        try:
            await svc.change_own_password(u, b.current, b.new, token)
        except UserError as e:
            fail(e)
        await log(p, "auth.password_changed", u.username)
        return {"ok": True}

    @app.get("/api/users")
    async def users_list(p: Principal = Depends(need("admin"))):
        return [u.public() for u in await need_users().list()]

    @app.post("/api/users", status_code=201)
    async def users_create(b: NewUserBody, p: Principal = Depends(need("admin"))):
        try:
            u = await need_users().create(b.username, b.name, b.role, b.password)
        except UserError as e:
            fail(e)
        await log(p, "users.create", u.username, {"role": u.role})  # never the password
        return u.public()

    @app.put("/api/users/{uid}")
    async def users_update(uid: int, b: UserPatchBody, p: Principal = Depends(need("admin"))):
        svc = need_users()
        me_row = await svc.store.by_username(p.name)
        try:
            u = await svc.update(uid, name=b.name, role=b.role, active=b.active, by=me_row["id"] if me_row else None)
        except UserError as e:
            fail(e)
        await log(p, "users.update", u.username, {k: v for k, v in b.model_dump().items() if v is not None})
        return u.public()

    @app.post("/api/users/{uid}/password")
    async def users_reset(uid: int, b: ResetBody, p: Principal = Depends(need("admin"))):
        svc = need_users()
        try:
            await svc.reset_password(uid, b.password)
        except UserError as e:
            fail(e)
        target = await svc.store.get(uid)
        await log(p, "users.password_reset", target.username)
        return {"ok": True}

    # ----- Live call controls: listen in, take over, hand back, send the agent a note -----
    from agent.roomcontrol import NotConfigured, RoomControl
    rooms = room_control or RoomControl()

    async def live_room(call_id: str) -> str:
        row = next((c for c in await data.live() if c.id == call_id), None)
        if row is None:
            raise HTTPException(404, "that call is no longer in progress")
        if not row.room:
            raise HTTPException(409, "this call did not report its room, so it cannot be controlled from here")
        return row.room

    def room_fail(e: Exception):
        if isinstance(e, NotConfigured):
            raise HTTPException(503, str(e))
        raise HTTPException(502, f"LiveKit did not accept the request ({type(e).__name__})")

    @app.post("/api/live/{call_id}/note")
    async def live_note(call_id: str, b: NoteBody, p: Principal = Depends(need("supervisor"))):
        room = await live_room(call_id)
        try:
            await rooms.send(room, {"cmd": "whisper", "text": b.note})
        except Exception as e:  # noqa: BLE001
            room_fail(e)
        await log(p, "live.note", call_id)  # the note itself is not kept in the audit log
        return {"ok": True}

    @app.post("/api/live/{call_id}/takeover")
    async def live_takeover(call_id: str, p: Principal = Depends(need("supervisor"))):
        room = await live_room(call_id)
        try:
            await rooms.send(room, {"cmd": "pause_agent"})
            tok = rooms.token(room, f"staff-{p.name}", p.name, speak=True)
        except Exception as e:  # noqa: BLE001
            room_fail(e)
        await log(p, "live.takeover", call_id)
        return tok

    @app.post("/api/live/{call_id}/resume")
    async def live_resume(call_id: str, p: Principal = Depends(need("supervisor"))):
        room = await live_room(call_id)
        try:
            await rooms.send(room, {"cmd": "resume_agent"})
        except Exception as e:  # noqa: BLE001
            room_fail(e)
        await log(p, "live.resume", call_id)
        return {"ok": True}

    @app.post("/api/live/{call_id}/listen")
    async def live_listen(call_id: str, p: Principal = Depends(need("supervisor"))):
        room = await live_room(call_id)
        try:
            tok = rooms.token(room, f"listen-{p.name}", p.name, speak=False)
        except Exception as e:  # noqa: BLE001
            room_fail(e)
        await log(p, "live.listen", call_id)
        return tok

    # ----- Test set: good calls to rehearse; carrier numbers; analytics extras -----
    @app.get("/api/testset")
    async def testset(p: Principal = Depends(need("qa"))):
        return await data.testset_list()

    @app.put("/api/testset/{call_id}")
    async def testset_add(call_id: str, b: TestSetBody, p: Principal = Depends(need("qa"))):
        if not await data.testset_add(call_id, p.name, b.note):
            raise HTTPException(404, "call not found")
        await log(p, "testset.add", call_id)
        return {"ok": True}

    @app.delete("/api/testset/{call_id}")
    async def testset_remove(call_id: str, p: Principal = Depends(need("qa"))):
        await data.testset_remove(call_id)
        await log(p, "testset.remove", call_id)
        return {"ok": True}

    @app.get("/api/testset/export")
    async def testset_export(p: Principal = Depends(need("qa"))):
        """The marked calls with their transcripts, as scenarios to rehearse (for tests/scenarios)."""
        out = []
        for t in await data.testset_list():
            d = await data.call_detail(t["call_id"]) or {}
            out.append({"call_id": t["call_id"], "note": t["note"], "intent": t["intent"], "outcome": t["outcome"], "transcript": d.get("transcript", []), "tools": d.get("tools", [])})
        return {"scenarios": out}

    @app.get("/api/ops/carriers")
    async def carriers(p: Principal = Depends(need("supervisor"))):
        """What the phone lines did in the last 24 hours, from the call records. Answer rate is people picking up: it is not a line-quality measure."""
        from datetime import timedelta, timezone as _tz
        since = datetime.now(_tz.utc) - timedelta(hours=24)
        per: dict[str, dict] = {}
        for c in await dialer.store.recent(2000):
            if c.started_at < since:
                continue
            r = per.setdefault(c.from_number, {"caller_id": c.from_number, "placed": 0, "answered": 0, "unanswered": 0})
            r["placed"] += 1
            r["answered"] += 1 if c.connected_at else 0
            r["unanswered"] += 1 if (c.state == "ended" and not c.connected_at) else 0
        for r in per.values():
            r["answer_rate"] = round(100 * r["answered"] / r["placed"], 1) if r["placed"] else None
        ops = await data.ops_summary()
        return {"livekit": rooms.configured(), "lines": sorted(per.values(), key=lambda x: -x["placed"]), "inbound_24h": ops["total_calls"], "outcomes_24h": ops["calls_24h"]}

    # ----- Phone lines: managed from the console, applied to LiveKit -----
    from agent.lines import LineError

    def need_lines():
        if lines is None:
            raise HTTPException(501, "phone lines are not managed from the console on this server")
        return lines

    def line_fail(e: LineError):
        raise HTTPException(e.status, e.message)

    async def refresh_policy() -> None:
        """The dialer only places calls from caller IDs that are set up: the console's lines and any in the config file."""
        if lines is not None:
            dialer.policy.allowed_from = (await lines.caller_ids()) | set(cfg.get("dialer", {}).get("trunks", {}))

    @app.get("/api/lines")
    async def lines_list(p: Principal = Depends(need("supervisor"))):
        return {"lines": await need_lines().public(), "livekit": rooms.configured()}

    @app.get("/api/lines/status")
    async def lines_status(p: Principal = Depends(need("supervisor"))):
        return await need_lines().down_summary() if lines is not None else []

    @app.get("/api/lines/preview")
    async def lines_preview(p: Principal = Depends(need("admin"))):
        return await need_lines().preview()

    @app.post("/api/lines", status_code=201)
    async def lines_create(b: LineBody, p: Principal = Depends(need("admin"))):
        try:
            ln = await need_lines().create(b.model_dump(exclude={"password"}), p.name, b.password or None)
        except LineError as e:
            line_fail(e)
        await refresh_policy()
        await log(p, "lines.create", ln.name, {"kind": ln.kind})
        return ln.public(bool(b.password))

    @app.put("/api/lines/{line_id}")
    async def lines_update(line_id: int, b: LineBody, p: Principal = Depends(need("admin"))):
        svc = need_lines()
        try:
            ln = await svc.update(line_id, b.model_dump(exclude={"password"}), p.name)
            if b.password:
                await svc.set_password(line_id, b.password, p.name)
        except LineError as e:
            line_fail(e)
        await refresh_policy()
        await log(p, "lines.update", ln.name, {"password_changed": bool(b.password)})  # never the password
        return ln.public(await svc.secrets.has(ln.id))

    @app.put("/api/lines/{line_id}/password")
    async def lines_password(line_id: int, b: LinePasswordBody, p: Principal = Depends(need("admin"))):
        try:
            await need_lines().set_password(line_id, b.password, p.name)
        except LineError as e:
            line_fail(e)
        await log(p, "lines.password", str(line_id))
        return {"ok": True}

    @app.post("/api/lines/{line_id}/service")
    async def lines_service(line_id: int, b: ServiceBody, p: Principal = Depends(need("admin"))):
        try:
            ln, note = await need_lines().set_service(line_id, b.enabled, p.name)
        except LineError as e:
            line_fail(e)
        await log(p, "lines.in_service" if b.enabled else "lines.out_of_service", ln.name)
        return {"line": ln.public(await lines.secrets.has(ln.id)), "note": note}

    @app.delete("/api/lines/{line_id}")
    async def lines_delete(line_id: int, p: Principal = Depends(need("admin"))):
        svc = need_lines()
        ln = await svc.store.get(line_id)
        try:
            notes = await svc.delete(line_id, p.name)
        except LineError as e:
            line_fail(e)
        await refresh_policy()
        await log(p, "lines.delete", ln.name if ln else str(line_id))
        return {"ok": True, "notes": notes}

    @app.post("/api/lines/apply")
    async def lines_apply(b: ApplyBody, p: Principal = Depends(need("admin"))):
        try:
            report = await need_lines().apply(p.name, b.allow_open_inbound)
        except LineError as e:
            line_fail(e)
        await refresh_policy()
        await log(p, "lines.apply", "livekit", {"ok": sum(1 for r in report if r["ok"]), "failed": sum(1 for r in report if not r["ok"])})
        return {"report": report}

    @app.post("/api/lines/verify")
    async def lines_verify(p: Principal = Depends(need("admin"))):
        try:
            return {"report": await need_lines().verify()}
        except LineError as e:
            line_fail(e)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"LiveKit did not answer ({type(e).__name__}). Check the URL, key and secret.")

    # ----- Settings, analytics, keys, access, numbers, readiness -----
    from agent import appsettings as aset
    from agent.integrations import IntegrationError

    async def settings_apply(st: dict) -> None:
        aset.apply_to_policy(dialer.policy, st)

    @app.on_event("startup")
    async def load_saved() -> None:
        """Keys and settings saved on the console take effect when the server starts, not only when they are saved."""
        try:
            if integrations:
                await integrations.apply()
            if appstore:
                await settings_apply(await appstore.current())
            await refresh_policy()
        except Exception:  # noqa: BLE001 - the API must still come up so the problem can be fixed from the console
            import logging
            logging.getLogger("startup").exception("could not load the saved console settings")

    def need_store():
        if appstore is None:
            raise HTTPException(501, "settings are not available on this server")
        return appstore

    @app.get("/api/settings/agent")
    async def settings_get(p: Principal = Depends(need("supervisor"))):
        st = need_store()
        return {"settings": await st.current(), "versions": await st.versions(30), "defaults": aset.validate(aset.DEFAULTS)}

    @app.put("/api/settings/agent")
    async def settings_put(b: SettingsBody, p: Principal = Depends(need("admin"))):
        st = need_store()
        try:
            new = aset.merge(await st.current(), b.settings)
        except aset.SettingsInvalid as e:
            raise HTTPException(422, str(e))
        v = await st.save(new, p.name, b.note)
        await settings_apply(new)
        await log(p, "settings.save", f"v{v}", {"note": b.note, "changed": sorted(b.settings)})
        return {"version": v, "settings": new, "versions": await st.versions(30)}

    @app.post("/api/settings/agent/rollback/{version}")
    async def settings_rollback(version: int, p: Principal = Depends(need("admin"))):
        from agent.appstore import NoSuchVersion
        st = need_store()
        try:
            v = await st.rollback(version, p.name)
        except NoSuchVersion:
            raise HTTPException(404, "no such version")
        new = await st.current()
        await settings_apply(new)
        await log(p, "settings.rollback", f"v{version}", {"new_version": v})
        return {"version": v, "settings": new, "versions": await st.versions(30)}

    @app.get("/api/analytics")
    async def analytics(days: int = 7, p: Principal = Depends(need("viewer"))):
        n = max(1, min(days, 90))
        pricing = (await appstore.current())["pricing"] if appstore else None
        return {**await data.analytics(n), **await data.analytics_extras(n, pricing)}

    _link_fallback = os.urandom(32)

    def link_secret() -> bytes:
        """Signs playback links for recordings kept in a local folder. It comes from the master key, so every API process agrees on it."""
        return integrations.box.derive("recording-link") if integrations is not None else _link_fallback

    def need_integrations():
        if integrations is None:
            raise HTTPException(501, "key storage is not available on this server")
        return integrations

    @app.get("/api/ops/integrations")
    async def integrations_status(p: Principal = Depends(need("admin"))):
        """Every integration with whether this system needs it and why. What is required follows the administrator's own choices: a speech provider
        becomes required once it is chosen in Agent settings, and recording storage once recording is switched on."""
        groups = await need_integrations().status()
        cur = await appstore.current() if appstore else {}
        sp = aset.speech_config(cfg, cur)
        chosen: dict[str, list[str]] = {}
        for kind, label in (("stt", "speech to text"), ("tts", "text to speech")):
            chosen.setdefault(str(sp.get(f"{kind}_provider", "")).lower(), []).append(label)
        rec_on = bool(cur.get("recording", {}).get("enabled"))
        always = {"llm": "The agent cannot answer anyone without a language model.", "livekit": "LiveKit carries every phone call, in and out.",
                  "sms": "Verification codes are sent by SMS. Without a gateway no code reaches a caller, so callers cannot be verified."}
        for g in groups:
            gid = g["id"]
            if gid in always:
                g["need"], g["why"] = "required", always[gid]
                if gid == "sms" and cfg.get("sms", {}).get("adapter") != "http":
                    g["why"] += " Also set sms.adapter: http in the config file."
            elif gid in chosen:
                g["need"], g["why"] = "required", "You chose it for " + " and ".join(chosen[gid]) + " in Agent settings."
            elif gid == "recording":
                g["need"], g["why"] = ("required", "Call recording is switched on in Agent settings.") if rec_on else ("optional", "Only needed if you switch on call recording.")
            else:
                g["need"], g["why"] = "optional", "Only needed if you choose it as a speech provider in Agent settings."
        missing_choice = [k for k in ("stt", "tts") if str(sp.get(f"{k}_provider", "")).lower() not in aset.STT_PROVIDERS + aset.TTS_PROVIDERS]
        for g in groups:
            if g["id"] in ("deepgram", "openai", "elevenlabs", "azure", "google") and g["need"] == "optional" and missing_choice:
                g["why"] += " You still have to choose a " + " and a ".join({"stt": "speech-to-text", "tts": "text-to-speech"}[k] for k in missing_choice) + " provider."
        return groups

    @app.put("/api/ops/integrations/{name}")
    async def integrations_set(name: str, b: SecretBody, p: Principal = Depends(need("admin"))):
        try:
            await need_integrations().set(name, b.value, p.name)
        except IntegrationError as e:
            raise HTTPException(422, str(e))
        await log(p, "integrations.set", name)  # the value is never written anywhere but the encrypted store
        return {"ok": True}

    @app.delete("/api/ops/integrations/{name}")
    async def integrations_delete(name: str, p: Principal = Depends(need("admin"))):
        try:
            await need_integrations().delete(name, p.name)
        except IntegrationError as e:
            raise HTTPException(422, str(e))
        await log(p, "integrations.delete", name)
        return {"ok": True}

    @app.post("/api/ops/integrations/{group}/test")
    async def integrations_test(group: str, p: Principal = Depends(need("admin"))):
        try:
            ok, message = await need_integrations().test(group)
        except IntegrationError as e:
            raise HTTPException(404, str(e))
        await log(p, "integrations.test", group, {"ok": ok})
        return {"ok": ok, "message": message}

    ROLE_CAN = {"viewer": ["See calls, customers, analytics and the knowledge base (phone numbers masked)"],
                "qa": ["Everything a viewer can", "Review calls and edit the knowledge base"],
                "supervisor": ["Everything QA can", "Manage CRM data, place calls, try the agent, read agent settings"],
                "admin": ["Everything a supervisor can", "Change agent settings, API keys and the kill switch; see sync and the audit log"]}

    @app.get("/api/ops/access")
    async def access(p: Principal = Depends(need("admin"))):
        seen: dict[str, dict] = {}
        for a in await data.audit_list(500):
            who = seen.setdefault(a["actor"], {"name": a["actor"], "last_at": a["at"], "last_action": a["action"], "actions": 0})
            who["actions"] += 1
        return {"auth_mode": (auth_public or {}).get("mode", "static"), "accounts": users is not None, "roles": [{"role": r, "can": ROLE_CAN[r]} for r in ("viewer", "qa", "supervisor", "admin")],
                "you": {"name": p.name, "role": p.role}, "people": sorted(seen.values(), key=lambda x: x["last_at"], reverse=True)}

    @app.get("/api/ops/numbers")
    async def numbers(p: Principal = Depends(need("supervisor"))):
        sip, d = cfg.get("sip", {}), cfg.get("dialer", {})
        trunks = d.get("trunks", {})
        line_state = await lines.trunk_state(trunks) if lines is not None else ({k: ([v] if isinstance(v, str) else list(v)) for k, v in trunks.items() if not str(v).startswith("ST_replace")}, set())
        return {"livekit": all(os.environ.get(k) for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")),
                "inbound": {"name": sip.get("inbound", {}).get("name", ""), "numbers": sip.get("inbound", {}).get("numbers", []), "restricted_sources": bool(sip.get("inbound", {}).get("allowed_addresses"))},
                "outbound": [{"name": o.get("name", ""), "caller_id": o.get("caller_id", ""), "address": o.get("address", ""), "numbers": o.get("numbers", [])} for o in sip.get("outbound", [])],
                "caller_ids": [{"caller_id": k, "trunks": v} for k, v in line_state[0].items()],
                "caller_ids_down": sorted(line_state[1]),
                "transfer_to": bool(cfg.get("handoff", {}).get("transfer_to")),
                "policy": {"window": [dialer.policy.window[0].strftime("%H:%M"), dialer.policy.window[1].strftime("%H:%M")], "max_per_hour": dialer.policy.max_per_hour, "do_not_call": len(dialer.policy.dnc)}}

    SPEECH_ENV = {"google": ["GOOGLE_APPLICATION_CREDENTIALS"], "azure": ["AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION"], "deepgram": ["DEEPGRAM_API_KEY"], "openai": ["OPENAI_API_KEY"], "elevenlabs": ["ELEVEN_API_KEY"]}

    @app.get("/api/ops/readiness")
    async def readiness(p: Principal = Depends(need("viewer"))):
        """What is set up and what is still missing for real calls, in the order someone would do it."""
        env = lambda *names: all(os.environ.get(n) for n in names)  # noqa: E731
        sp = aset.speech_config(cfg, await appstore.current() if appstore else {})
        speech_missing = []
        for kind in ("stt", "tts"):
            prov = str(sp.get(f"{kind}_provider", "")).lower()
            names = [f"SPEECH_SELFHOSTED_{kind.upper()}_URL"] if prov == "selfhosted" else SPEECH_ENV.get(prov)
            if names is None:
                speech_missing.append(f"choose a {kind.upper()} provider in Agent settings")
            elif not env(*names):
                speech_missing.append(f"{kind.upper()} {prov}: add its key")
        try:
            kb_ok = any(k.status == "Published" for k in await data.kb())
            db_ok, db_detail = True, "Connected"
        except Exception:  # noqa: BLE001
            kb_ok, db_ok, db_detail = False, False, "The database did not answer"
        from agent import llmconfig
        llm_now = llmconfig.resolve(None, cfg.get("llm"))
        llm_ok = llm_now is not None
        sms_http = cfg.get("sms", {}).get("adapter") == "http"
        lk = env("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")
        nums = cfg.get("sip", {}).get("inbound", {}).get("numbers") or (lines is not None and any(ln.kind == "inbound" and ln.enabled and ln.numbers for ln in await lines.store.list()))
        oidc = (auth_public or {}).get("mode") == "oidc"
        from agent.recording import build_store
        cur = await appstore.current() if appstore else {}
        rec_on = bool(cur.get("recording", {}).get("enabled"))
        rec_cfg = build_store() is not None
        items = [
            {"id": "database", "label": "Database", "ok": db_ok, "detail": db_detail, "page": ""},
            {"id": "llm", "label": "Language model", "ok": llm_ok, "detail": ("Using " + llm_now.label) if llm_ok else (llmconfig.not_ready_message(None, cfg.get("llm")) + ". Try the agent and Ask AI need it."), "page": "integrations"},
            {"id": "kb", "label": "Knowledge base", "ok": kb_ok, "detail": "At least one published article" if kb_ok else "Publish at least one article so the agent can answer policy questions.", "page": "knowledge-base"},
            {"id": "speech", "label": "Speech services", "ok": not speech_missing, "detail": "Speech to text and text to speech are set" if not speech_missing else "; ".join(speech_missing), "page": "integrations"},
            {"id": "livekit", "label": "Phone calls (LiveKit)", "ok": lk, "detail": "LiveKit is set" if lk else "Add the URL, key and secret on Integrations.", "page": "integrations"},
            {"id": "numbers", "label": "Phone numbers", "ok": bool(nums), "detail": "Inbound numbers are set up" if nums else "Add an inbound line (the numbers your carrier delivers) on Numbers and routing.", "page": "numbers-routing"},
            {"id": "sms", "label": "SMS for verification codes", "ok": sms_http and env("SMS_API_TOKEN"), "detail": "SMS gateway is set" if sms_http and env("SMS_API_TOKEN") else "Set sms.adapter: http in the config and the token on Integrations. Until then no code reaches a caller.", "page": "integrations"},
            {"id": "transfer", "label": "Human hand-off number", "ok": bool(cfg.get("handoff", {}).get("transfer_to")), "detail": "Calls can be transferred to a person" if cfg.get("handoff", {}).get("transfer_to") else "Set handoff.transfer_to in the config; otherwise the agent promises a callback.", "page": "numbers-routing"},
            {"id": "recording", "label": "Call recording", "ok": (not rec_on) or (rec_cfg and lk), "detail": "Recording is off" if not rec_on else ("Calls are recorded to your storage" if rec_cfg and lk else "Recording is switched on but " + ("LiveKit is not set" if not lk else "the storage bucket is not set") + ": calls are not being recorded"), "page": "integrations"},
            {"id": "auth", "label": "Staff sign-in", "ok": oidc, "detail": "Staff sign in with your identity provider" if oidc else "Using a development token. Set up an identity provider before real use.", "page": "users-roles"},
        ]
        need = {"database": "required", "llm": "required", "speech": "required", "livekit": "required", "numbers": "required", "sms": "required",
                "kb": "recommended", "transfer": "recommended", "auth": "recommended", "recording": "required" if rec_on else "optional"}
        why = {"kb": "The agent can take calls without it, but it will say it is not sure about every policy question.",
               "transfer": "Without a transfer number the agent promises a callback instead of connecting the caller to a person.",
               "auth": "Fine on your own computer; before real use, staff should sign in as themselves."}
        order = {"required": 0, "recommended": 1, "optional": 2}
        for i in items:
            i["need"] = need[i["id"]]
            if i["id"] in why:
                i["why"] = why[i["id"]]
        items.sort(key=lambda i: order[i["need"]])  # the sort is stable: the order a person would do them in is kept within each group
        return {"items": items, "ready_for_calls": all(i["ok"] for i in items if i["need"] == "required")}

    # ----- Operations: kill switch, audit trail, metrics -----
    @app.get("/api/ops/kill-switch")
    async def kill_get(p: Principal = Depends(need("viewer"))):
        return await flags.get(KILL_SWITCH)

    @app.post("/api/ops/kill-switch")
    async def kill_set(b: KillBody, p: Principal = Depends(need("admin"))):
        out = await flags.set(KILL_SWITCH, b.on, p.name)
        await log(p, "killswitch.on" if b.on else "killswitch.off", KILL_SWITCH)
        return out

    @app.get("/api/ops/sync")
    async def sync_status(p: Principal = Depends(need("admin"))):
        if sync_pool is None:
            return {"enabled": False, "sinks": {}, "problems": []}
        from agent.sync.worker import status
        return {"enabled": True, **await status(sync_pool)}

    @app.post("/api/ops/sync/{outbox_id}/{sink}/retry")
    async def sync_retry(outbox_id: int, sink: str, p: Principal = Depends(need("admin"))):
        if sync_pool is None:
            raise HTTPException(404, "sync is not enabled")
        from agent.sync.worker import retry
        if not await retry(sync_pool, outbox_id, sink):
            raise HTTPException(404, "no dead delivery with that id and sink")
        await log(p, "sync.retry", f"{outbox_id}:{sink}")
        return {"ok": True}

    @app.get("/api/audit")
    async def audit_trail(limit: int = 100, action: str = "", p: Principal = Depends(need("admin"))):
        return await data.audit_list(max(1, min(limit, 500)), action)

    @app.get("/metrics")
    async def metrics_text(authorization: str = Header(default="")):
        """Prometheus scrape. Uses its own bearer token (METRICS_TOKEN) so the scraper needs no user account; off when it is not set."""
        if not metrics_token:
            raise HTTPException(404, "not found")
        if not hmac.compare_digest(authorization.removeprefix("Bearer ").strip().encode(), metrics_token.encode()):
            raise HTTPException(401, "invalid or missing token")
        ops = await data.ops_summary()
        for g in ("voice_calls_24h", "voice_speech_errors_24h", "voice_retry_queue", "voice_first_audio_p95_seconds_24h"):
            metrics.REGISTRY.clear_gauge(g)  # a label that no longer occurs must disappear, not stay at its last value
        metrics.kill_switch_gauge(1 if await flags.is_on(KILL_SWITCH) else 0)
        for outcome, n in ops["calls_24h"].items():
            metrics.calls_24h(n, outcome)
        total = ops["total_calls"]
        metrics.handoff_ratio_24h(ops["calls_24h"].get("handoff", 0) / total if total else 0)
        metrics.crm_error_ratio_24h(ops["crm_errors"] / ops["tool_calls"] if ops["tool_calls"] else 0)
        if ops["first_audio_p95"] is not None:
            metrics.first_audio_p95_24h(ops["first_audio_p95"])
        for kind, n in ops["speech_errors"].items():
            metrics.speech_errors_24h(n, kind)
        for status, n in ops["retry_queue"].items():
            metrics.retry_queue_gauge(n, status)
        for g in ("voice_otp_limited_1h",):
            metrics.REGISTRY.clear_gauge(g)
        metrics.otp_sends_gauge(ops.get("otp", {}).get("sends_1h", 0))
        for scope, n in ops.get("otp", {}).get("limited_1h", {}).items():
            metrics.otp_limited_gauge(n, scope)
        metrics.REGISTRY.clear_gauge("voice_sync_deliveries")
        for (sink, status), n in ops.get("sync", {}).items():
            metrics.sync_gauge(n, sink, status)
        return PlainTextResponse(metrics.REGISTRY.render(), media_type="text/plain; version=0.0.4")

    return app
