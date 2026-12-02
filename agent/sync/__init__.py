"""Sync from the built-in CRM to outside CRMs. build_sinks(cfg) reads the tenant config's `sync:` block; credentials come from the environment."""
from __future__ import annotations

import os
from typing import Any

from .worker import Defer, Skip, Sink  # noqa: F401


def build_sinks(cfg: dict[str, Any]) -> list[Sink]:
    sync = cfg.get("sync", {})
    sinks: list[Sink] = []
    if sync.get("salesforce", {}).get("enabled"):
        from ..crm.salesforce import SalesforceAdapter, SalesforceConfig
        from .salesforce import SalesforceSink
        sf = cfg.get("crm", {}).get("salesforce", {})
        key = os.environ.get("SF_PRIVATE_KEY") or open(os.environ["SF_PRIVATE_KEY_FILE"]).read()
        sinks.append(SalesforceSink(SalesforceAdapter(SalesforceConfig(
            client_id=os.environ["SF_CLIENT_ID"], username=os.environ["SF_USERNAME"], private_key_pem=key, login_url=sf.get("login_url", "https://login.salesforce.com"),
            api_version=sf.get("api_version", "v60.0"), timeout_s=10, slot_object=sf.get("slot_object", "Slot__c"))), tz=sync["salesforce"].get("timezone", "Asia/Dhaka")))
    fr = sync.get("frappe", {})
    if fr.get("enabled"):
        from .frappe import FrappeSink
        sinks.append(FrappeSink(fr["base_url"] or os.environ["FRAPPE_BASE_URL"], os.environ["FRAPPE_API_KEY"], os.environ["FRAPPE_API_SECRET"],
                                company_number=fr.get("company_number", ""), tz=fr.get("timezone", "Asia/Dhaka"), link_order=tuple(fr.get("link_order", ("Contact", "CRM Lead", "CRM Deal")))))
    return sinks
