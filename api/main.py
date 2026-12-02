"""Run: uvicorn api.main:app --port 8080   (serves the console from web/ and the API under /api).

Which configuration it reads: TENANT_CONFIG (default config/demo-co.yaml). For a real system use config/local.yaml (Postgres) or your copy of config/prod.example.yaml.
Keys for outside services are entered on the console's Integrations page (stored encrypted) or set in the environment.
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi.staticfiles import StaticFiles

from agent.ai.llm import AutoLlm
from agent.ai.sources import MemorySources
from agent.appstore import build_app_store
from agent.chat import build_chat_factory
from agent.config import load_config
from agent.crm import build_adapter
from agent.dialer import Dialer, DialPolicy, LazyLiveKitBackend
from agent.dialer_store import MemoryCallStore, PgCallStore
from agent.flags import build_flags
from agent.integrations import Integrations, SecretBox
from agent.lines import LineSecrets, LineService, MemoryLineStore, PgLineStore
from agent.otp_limit import build_otp_limiter
from agent.rag import build_kb_search
from agent.users import MemoryUserStore, PgUserStore, UserService

from .app import create_app
from .auth import LocalAuth, StaticAuth, build_auth, parse_tokens, public_config

cfg = load_config()
crm = build_adapter(cfg["crm"], sync=cfg.get("sync", {}).get("enabled", False))
inner = getattr(crm, "inner", crm)  # a RetryingCrm wraps the real adapter
pg = inner.pool if type(inner).__name__ == "PgAdapter" else None
dcfg = cfg.get("dialer", {})
yaml_trunks = {k: v for k, v in dcfg.get("trunks", {}).items() if not str(v).startswith("ST_replace")}
policy = DialPolicy(allowed_from=set(dcfg.get("trunks", {}).keys()), dnc=set(dcfg.get("do_not_call", [])), max_per_hour=dcfg.get("max_per_hour", 60))
if cfg.get("data", {}).get("source", "memory") == "postgres":
    from agent.ai.sources_pg import PgSources
    from agent.db import PgPool
    data = PgSources(PgPool())  # DATABASE_URL from the environment
else:
    data = MemorySources(seed=bool(os.environ.get("VOICE_AGENT_SEED")))  # empty unless VOICE_AGENT_SEED=1 (tests and demos): what staff add is what they see
verifier = None
if os.environ.get("LIVEKIT_API_KEY") and os.environ.get("LIVEKIT_API_SECRET"):
    from livekit import api as lkapi
    _rx = lkapi.WebhookReceiver(lkapi.TokenVerifier(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"]))

    def verifier(body: str, authorization: str) -> dict:
        ev = _rx.receive(body, authorization)
        return {"event": ev.event, "room": ev.room.name, "identity": ev.participant.identity}

crm_admin = None
if type(inner).__name__ == "MemoryAdapter":
    from agent.crm.admin import MemoryCrmAdmin
    crm_admin = MemoryCrmAdmin(inner)
elif pg is not None:
    from agent.crm.admin import PgCrmAdmin
    crm_admin = PgCrmAdmin(pg, sync_events=cfg.get("sync", {}).get("enabled", False))
sync_pool = pg if cfg.get("sync", {}).get("enabled") and pg is not None else None  # the same database the built-in CRM writes its outbox to
call_store = PgCallStore(pg) if pg is not None else MemoryCallStore()  # in Postgres, any number of API processes can serve the same calls
if isinstance(call_store, MemoryCallStore) and int(os.environ.get("WEB_CONCURRENCY", "1")) > 1:
    raise SystemExit("Outbound calls are kept in this process's memory with the memory CRM: run the API as one process, or use crm.adapter: builtin_pg.")

appstore = build_app_store(pg, os.environ.get("APP_STORE_PATH", ".local/appstore.json"))  # settings versions and encrypted keys: Postgres, or .local/appstore.json without a database
box = SecretBox()
integrations = Integrations(appstore, box)


def _livekit():
    from livekit import api as lkapi
    return lkapi.LiveKitAPI(os.environ["LIVEKIT_URL"], os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])


lines = LineService(PgLineStore(pg) if pg is not None else MemoryLineStore(), LineSecrets(appstore, box), _livekit,
                    configured=lambda: all(os.environ.get(k) for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")))
backend = LazyLiveKitBackend(lambda: lines.trunk_state(yaml_trunks), on_attempt=lines.record_attempt)  # the console's lines first, then the config file; refuses calls until LiveKit is set on Integrations
auth_cfg = cfg.get("auth", {})
users = None
if auth_cfg.get("mode") == "local":
    users = UserService(PgUserStore(pg) if pg is not None else MemoryUserStore())  # without Postgres, accounts live only until the server stops
    auth = LocalAuth(users, StaticAuth(parse_tokens(os.environ.get("API_TOKENS", ""))) if auth_cfg.get("allow_static_tokens") else None)
else:
    auth = build_auth(auth_cfg, os.environ.get("API_TOKENS", ""))
app = create_app(crm=crm, data=data, crm_admin=crm_admin, sync_pool=sync_pool, llm=AutoLlm(), dialer=Dialer(crm, backend, policy, store=call_store), webhook_verifier=verifier,
                 auth=auth, users=users, auth_public=public_config(auth_cfg), flags=build_flags(cfg),
                 metrics_token=os.environ.get("METRICS_TOKEN"), appstore=appstore, integrations=integrations, config=cfg, lines=lines,
                 chat_factory=build_chat_factory(cfg, crm, build_kb_search(cfg, pg), build_otp_limiter(cfg, pg)))
web = Path(__file__).resolve().parent.parent / "web"
if web.exists():
    app.mount("/", StaticFiles(directory=web, html=True), name="web")
