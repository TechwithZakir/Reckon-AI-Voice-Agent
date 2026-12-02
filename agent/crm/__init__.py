"""CRM adapter package. Use build_adapter(config) to get the adapter selected by the tenant config."""
from __future__ import annotations

import os
from typing import Any

from .base import CrmAdapter, CrmError


def build_adapter(cfg: dict[str, Any], sync: bool = False) -> CrmAdapter:
    """cfg is the `crm:` block of the tenant YAML. Secrets come from env vars, never from the YAML.
    `retry_queue: true` (needs DATABASE_URL) queues failed call logs for the retry worker instead of losing them."""
    adapter = _build(cfg, sync)
    if cfg.get("retry_queue"):
        from ..db import PgPool
        from .retry import PgRetryQueue, RetryingCrm
        return RetryingCrm(adapter, PgRetryQueue(PgPool(timeout_s=cfg.get("timeout_ms", 2000) / 1000)))
    return adapter


def _build(cfg: dict[str, Any], sync: bool = False) -> CrmAdapter:
    kind = cfg.get("adapter", "memory")
    timeout = cfg.get("timeout_ms", 2000) / 1000
    if kind == "builtin_pg":
        from ..db import PgPool
        from .builtin_pg import PgAdapter
        return PgAdapter(PgPool(timeout_s=timeout), sync_events=sync)  # DATABASE_URL from the environment; sync: write outbox events
    if kind == "memory":
        from .memory import MemoryAdapter
        return MemoryAdapter()
    if kind == "salesforce":
        from .salesforce import SalesforceAdapter, SalesforceConfig
        sf = cfg.get("salesforce", {})
        key = os.environ.get("SF_PRIVATE_KEY") or open(os.environ["SF_PRIVATE_KEY_FILE"]).read()
        return SalesforceAdapter(SalesforceConfig(
            client_id=os.environ["SF_CLIENT_ID"], username=os.environ["SF_USERNAME"], private_key_pem=key,
            login_url=sf.get("login_url", "https://login.salesforce.com"), api_version=sf.get("api_version", "v60.0"),
            timeout_s=timeout, slot_object=sf.get("slot_object", "Slot__c"), order_scope=sf.get("order_scope", "account"),
            order_contact_field=sf.get("order_contact_field", "BillToContactId"),
        ))
    if kind == "reckon":
        from .reckon import ReckonAdapter, ReckonConfig
        rk = cfg.get("reckon", {})
        return ReckonAdapter(ReckonConfig(
            base_url=rk.get("base_url") or os.environ["RECKON_BASE_URL"], api_token=os.environ["RECKON_API_TOKEN"],
            timeout_s=timeout, paths=rk.get("paths", {}),
        ))
    raise CrmError(f"unknown CRM adapter: {kind}")
