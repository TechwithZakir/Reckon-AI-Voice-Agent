"""Shared HTTP helper: short timeouts, one retry on transient failures, uniform error mapping."""
from __future__ import annotations

import asyncio
from typing import Any, Iterable

import httpx

from .base import CrmAuthError, CrmError, CrmNotFound, CrmTimeout


async def send(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    retries: int = 1,
    ok: Iterable[int] = (200, 201, 204),
    **kwargs: Any,
) -> httpx.Response:
    """Send a request. Retries timeouts, connection errors and 5xx once; maps 401/403 and 404 to typed errors.

    Only call this for idempotent operations (reads, upserts keyed by call id, or writes with Idempotency-Key).
    """
    ok = tuple(ok)
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = await client.request(method, url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last = exc
        else:
            if resp.status_code in ok:
                return resp
            if resp.status_code in (401, 403):
                raise CrmAuthError(f"{method} {url} -> {resp.status_code}")
            if resp.status_code == 404:
                raise CrmNotFound(f"{method} {url} -> 404")
            if resp.status_code >= 500:
                last = CrmError(f"{method} {url} -> {resp.status_code}")
            else:
                raise CrmError(f"{method} {url} -> {resp.status_code}: {resp.text[:200]}")
        if attempt < retries:
            await asyncio.sleep(0.15 * (attempt + 1))
    if isinstance(last, (httpx.TimeoutException, httpx.TransportError)):
        raise CrmTimeout(f"{method} {url}: {last!r}")
    raise last if last else CrmError("unknown error")
