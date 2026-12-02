"""Who is calling the admin API. Three modes, chosen in the tenant config (`auth.mode`):

local   Accounts of their own (agent.users): each person has a username, password and role, and signs in on the console. The default for a real system.
static  Bearer tokens from API_TOKENS="token:role,...". Development only.
oidc    The bearer token is an access or ID token (JWT) issued by your identity provider. It is verified here: signature against the
        provider's published keys (RS256 or ES256 only), issuer, audience and expiry. Roles come from a claim and a mapping you set.

Roles, lowest to highest: viewer < qa < supervisor < admin. A valid token with no mapped role is refused (403), never given a default.
Getting a token into the browser (the sign-in redirect) is not built: today the console takes a pasted token.
"""
from __future__ import annotations

import hmac
import time
from typing import Any

import httpx
import jwt
from pydantic import BaseModel

from agent.ai.ask import ROLE_RANK

ALLOWED_ALGS = ("RS256", "ES256")


class Principal(BaseModel):
    name: str
    role: str


class AuthError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


def parse_tokens(raw: str) -> dict[str, str]:
    out = {}
    for part in filter(None, (p.strip() for p in raw.split(","))):
        tok, _, role = part.partition(":")
        if not tok.strip():
            raise ValueError("a token in API_TOKENS is empty: an empty token would let a request with no Authorization header in")
        if role not in ROLE_RANK:
            raise ValueError(f"bad role for token: {role!r}")
        out[tok] = role
    return out


class StaticAuth:
    def __init__(self, tokens: dict[str, str]) -> None:
        self.tokens = tokens

    async def authenticate(self, token: str) -> Principal:
        role = None
        if token.strip():
            for known, r in self.tokens.items():  # every token is compared, with no early exit, so timing does not reveal how much of one matched
                if hmac.compare_digest(known.encode(), token.encode()):
                    role = r
        if not role:
            raise AuthError(401, "invalid or missing token")
        return Principal(name=token[:4] + "...", role=role)


class LocalAuth:
    """A session token issued by the console's own sign-in (agent.users). With `static_tokens` (auth.allow_static_tokens) the API_TOKENS tokens also work, for scripts."""

    def __init__(self, users, static: "StaticAuth | None" = None) -> None:
        self.users, self.static = users, static

    async def authenticate(self, token: str) -> Principal:
        u = await self.users.resolve(token.strip())
        if u:
            return Principal(name=u.username, role=u.role)
        if self.static:
            return await self.static.authenticate(token)
        raise AuthError(401, "invalid or missing token")


class OidcAuth:
    def __init__(self, *, issuer: str, audience: str, jwks_url: str, role_claim: str = "roles", role_map: dict[str, str] | None = None,
                 leeway_s: int = 30, jwks_ttl_s: int = 3600, http: httpx.AsyncClient | None = None, clock=time.time) -> None:
        bad = [r for r in (role_map or {}).values() if r not in ROLE_RANK]
        if bad:
            raise ValueError(f"role_map targets must be one of {list(ROLE_RANK)}: {bad}")
        self.issuer, self.audience, self.jwks_url, self.role_claim = issuer, audience, jwks_url, role_claim
        self.role_map, self.leeway_s, self.jwks_ttl_s, self.clock = role_map or {}, leeway_s, jwks_ttl_s, clock
        self.http = http or httpx.AsyncClient(timeout=5)
        self._keys: dict[str, Any] = {}
        self._fetched = -1e18

    async def _key(self, kid: str):
        stale = self.clock() - self._fetched > self.jwks_ttl_s
        if kid not in self._keys and (stale or self.clock() - self._fetched > 60):  # unknown key id: refetch, at most once a minute
            r = await self.http.get(self.jwks_url)
            r.raise_for_status()
            self._keys = {k["kid"]: jwt.PyJWK.from_dict(k) for k in r.json()["keys"] if "kid" in k}
            self._fetched = self.clock()
        if kid not in self._keys:
            raise AuthError(401, "unknown signing key")
        return self._keys[kid].key

    async def authenticate(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in ALLOWED_ALGS:  # never "none" or a shared-secret algorithm
                raise AuthError(401, "unsupported token algorithm")
            claims = jwt.decode(token, await self._key(header.get("kid", "")), algorithms=[header["alg"]], audience=self.audience,
                                issuer=self.issuer, leeway=self.leeway_s, options={"require": ["exp", "iss", "aud", "sub"]})
        except AuthError:
            raise
        except (jwt.PyJWTError, httpx.HTTPError, KeyError, ValueError):
            raise AuthError(401, "invalid or missing token") from None
        raw = claims.get(self.role_claim, [])
        granted = [self.role_map[r] for r in ([raw] if isinstance(raw, str) else raw) if r in self.role_map]
        if not granted:
            raise AuthError(403, "no role assigned to this account")
        return Principal(name=str(claims.get("email") or claims["sub"]), role=max(granted, key=ROLE_RANK.__getitem__))


def public_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """What the console may know before anyone is signed in: how to start a sign-in. No secret is in here: the console is a public client (code + PKCE)."""
    if cfg.get("mode", "static") == "local":
        return {"mode": "local"}
    if cfg.get("mode", "static") != "oidc":
        return {"mode": "static"}
    o = cfg.get("oidc", {})
    if not all(o.get(k) for k in ("client_id", "authorize_url", "token_url")):
        return {"mode": "oidc", "oidc": None}  # tokens are verified, but the console has no sign-in page configured: it asks for a pasted token
    return {"mode": "oidc", "oidc": {"client_id": o["client_id"], "authorize_url": o["authorize_url"], "token_url": o["token_url"],
                                     "scope": o.get("scope", "openid email profile"), "use_token": o.get("use_token", "access_token"), "logout_url": o.get("logout_url", "")}}


def build_auth(cfg: dict[str, Any], static_tokens: str = ""):
    """cfg is the `auth:` block of the tenant config."""
    mode = cfg.get("mode", "static")
    if mode == "static":
        return StaticAuth(parse_tokens(static_tokens))
    if mode == "oidc":
        o = cfg["oidc"]
        return OidcAuth(issuer=o["issuer"], audience=o["audience"], jwks_url=o["jwks_url"], role_claim=o.get("role_claim", "roles"), role_map=o.get("role_map", {}))
    raise ValueError(f"unknown auth mode: {mode}")
