"""SMS gateway adapter, used for the verification code. The message text contains the code, so it is never logged or put in
an error: only a masked number and the HTTP status are.

Config (tenant YAML `sms:`), secret in the environment, never in the YAML:
    adapter: stub | http
    http: {url: https://gateway.example/send, body: json|form, to_field: to, text_field: text, token_header: Authorization,
           token_scheme: Bearer, extra: {sender_id: DemoCo}}        # env SMS_API_TOKEN
The gateway vendor is an open decision; any provider that accepts one HTTP request per message fits this adapter.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Awaitable, Callable

import httpx

from .crm.base import CrmError

log = logging.getLogger("sms")


class SmsError(CrmError):
    """Subclasses CrmError so the tool layer reports a failed send as a failed tool and counts it toward escalation."""


def mask(number: str) -> str:
    return "***" + "".join(ch for ch in number if ch.isdigit())[-3:]


class StubSms:
    """Collects messages instead of sending them (development and tests)."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def __call__(self, to: str, text: str) -> None:
        self.sent.append((to, text))
        log.info("stub sms to %s (%d chars)", mask(to), len(text))


class HttpSms:
    def __init__(self, cfg: dict[str, Any], *, token: str | None = None, timeout_s: float = 3.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url = cfg["url"]
        self.as_json = cfg.get("body", "json") == "json"
        self.to_field, self.text_field = cfg.get("to_field", "to"), cfg.get("text_field", "text")
        self.extra = dict(cfg.get("extra", {}))
        self.headers = {}
        token = token if token is not None else os.environ.get("SMS_API_TOKEN", "")
        if token:
            scheme = cfg.get("token_scheme", "Bearer")
            self.headers[cfg.get("token_header", "Authorization")] = f"{scheme} {token}".strip()
        self.http = httpx.AsyncClient(timeout=timeout_s, transport=transport)

    async def __call__(self, to: str, text: str) -> None:
        body = {**self.extra, self.to_field: to, self.text_field: text}
        try:
            r = await self.http.post(self.url, headers=self.headers, **({"json": body} if self.as_json else {"data": body}))
        except httpx.HTTPError as e:
            raise SmsError(f"sms gateway unreachable ({type(e).__name__})") from None  # not `from e`: the cause can carry the request
        if r.status_code >= 300:
            raise SmsError(f"sms gateway returned {r.status_code}")
        log.info("sms sent to %s", mask(to))


def build_sms(cfg: dict[str, Any]) -> Callable[[str, str], Awaitable[None]]:
    """cfg is the `sms:` block. Without one, messages go to a stub that sends nothing (and logs only that it did)."""
    kind = cfg.get("adapter", "stub")
    if kind == "stub":
        return StubSms()
    if kind == "http":
        return HttpSms(cfg["http"], timeout_s=cfg.get("timeout_ms", 3000) / 1000)
    raise SmsError(f"unknown sms adapter: {kind}")
