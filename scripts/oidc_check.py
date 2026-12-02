"""Check an identity provider against what this project needs, before anyone tries to sign in.

    python scripts/oidc_check.py --issuer https://idp.example.com/ --console-origin https://console.example.com
    python scripts/oidc_check.py --config config/demo-co.yaml --console-origin https://console.example.com --token <a real access token>

It reads the provider's discovery document and tells you, in plain words: whether the issuer string matches exactly (a trailing slash difference is the
most common reason every sign-in fails), whether the signing keys use an algorithm the API accepts (RS256 or ES256), whether PKCE (S256) is offered, and
whether the browser may call the token endpoint from your console's address. With --token it also runs the API's own token check with the settings in the
config file and says which role the account would get. It prints the `auth.oidc` block to paste into the tenant config. Nothing is changed anywhere.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.config import load_config  # noqa: E402
from api.auth import ALLOWED_ALGS, AuthError, OidcAuth  # noqa: E402


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str]] = []

    def add(self, level: str, msg: str) -> None:
        self.rows.append((level, msg))
        print(f"{level:4} {msg}")

    @property
    def failed(self) -> bool:
        return any(level == "FAIL" for level, _ in self.rows)


async def check(issuer: str, console_origin: str, client: httpx.AsyncClient, token: str | None = None, oidc_cfg: dict | None = None) -> tuple[Report, dict]:
    rep, found = Report(), {}
    disc_url = issuer.rstrip("/") + "/.well-known/openid-configuration"
    try:
        r = await client.get(disc_url)
        r.raise_for_status()
        doc = r.json()
    except (httpx.HTTPError, ValueError) as e:
        rep.add("FAIL", f"could not read {disc_url} ({type(e).__name__}); check the issuer address")
        return rep, found
    rep.add("PASS", f"read the discovery document at {disc_url}")

    if doc.get("issuer") == issuer:
        rep.add("PASS", f"the issuer matches exactly: {issuer!r}")
    else:
        rep.add("FAIL", f"the provider says its issuer is {doc.get('issuer')!r} but you configured {issuer!r}; every token would be refused. Use the provider's exact string, trailing slash included")
    found.update(issuer=doc.get("issuer", issuer), authorize_url=doc.get("authorization_endpoint", ""), token_url=doc.get("token_endpoint", ""), jwks_url=doc.get("jwks_uri", ""))
    for k, label in (("authorize_url", "authorization endpoint"), ("token_url", "token endpoint"), ("jwks_url", "key set (jwks_uri)")):
        rep.add("PASS" if found[k] else "FAIL", f"{label}: {found[k] or 'missing from the discovery document'}")

    if found["jwks_url"]:
        try:
            keys = (await client.get(found["jwks_url"])).json().get("keys", [])
            usable = [k for k in keys if k.get("kid") and k.get("kty") in ("RSA", "EC") and k.get("alg", "RS256") in ALLOWED_ALGS]
            algs = sorted({k.get("alg", "RS256") for k in keys})
            rep.add("PASS" if usable else "FAIL", f"signing keys: {len(keys)} found, {len(usable)} the API can use (needs a key id and {' or '.join(ALLOWED_ALGS)}); algorithms seen: {', '.join(algs) or 'none'}")
        except (httpx.HTTPError, ValueError, AttributeError) as e:
            rep.add("FAIL", f"could not read the signing keys ({type(e).__name__})")

    methods = doc.get("code_challenge_methods_supported", [])
    rep.add("PASS" if "S256" in methods else "WARN", "PKCE (S256) is offered" if "S256" in methods else f"the provider does not say it supports PKCE S256 (it lists {methods or 'nothing'}); browser sign-in needs it")
    rep.add("PASS" if "code" in doc.get("response_types_supported", ["code"]) else "FAIL", "the authorization code flow is available")

    if found["token_url"]:
        try:
            r = await client.post(found["token_url"], data={"grant_type": "authorization_code", "code": "x", "client_id": "check", "redirect_uri": console_origin, "code_verifier": "x"},
                                  headers={"Origin": console_origin})
            allow = r.headers.get("access-control-allow-origin", "")
            if allow in ("*", console_origin):
                rep.add("PASS", f"the token endpoint allows browser requests from {console_origin}")
            else:
                rep.add("FAIL", f"the token endpoint does not allow browser requests from {console_origin} (no matching Access-Control-Allow-Origin): browser sign-in will fail. Add the console address as an allowed web origin in the provider's client settings")
        except httpx.HTTPError as e:
            rep.add("FAIL", f"could not reach the token endpoint ({type(e).__name__})")

    if token:
        o = oidc_cfg or {}
        auth = OidcAuth(issuer=found["issuer"], audience=o.get("audience", ""), jwks_url=found["jwks_url"], role_claim=o.get("role_claim", "roles"), role_map=o.get("role_map", {}), http=client)
        try:
            p = await auth.authenticate(token)
            rep.add("PASS", f"the token is accepted: {p.name} would get the role {p.role!r}")
        except AuthError as e:
            hint = {401: "check the audience and issuer in the config, that the token is an access token (or set use_token: id_token), and that it has not expired",
                    403: "the token is valid but none of its roles match `role_map`: look at the claim named by `role_claim` in the token"}.get(e.status, "")
            rep.add("FAIL", f"the token is refused ({e.status}: {e.message}). {hint}")
    return rep, found


def snippet(found: dict, audience: str) -> str:
    return (f"auth:\n  mode: oidc\n  oidc:\n    issuer: {found['issuer']}\n    audience: {audience or '<the API audience your provider issues tokens for>'}\n"
            f"    jwks_url: {found['jwks_url']}\n    role_claim: roles          # the claim your provider puts groups in\n    role_map: {{<group>: admin, <group>: supervisor, <group>: qa, <group>: viewer}}\n"
            f"    client_id: <the console's client id>\n    authorize_url: {found['authorize_url']}\n    token_url: {found['token_url']}\n    use_token: access_token\n")


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--issuer", help="the provider's issuer address; default: auth.oidc.issuer from --config")
    ap.add_argument("--config", help="tenant config to read auth.oidc from (audience, role mapping)")
    ap.add_argument("--console-origin", required=True, help="where the console is served, e.g. https://console.example.com")
    ap.add_argument("--token", help="an access token for a real test account, to run the API's own check on it")
    a = ap.parse_args()
    cfg: dict = {}
    if a.config:
        cfg = (load_config(a.config).get("auth") or {}).get("oidc", {})
    issuer = a.issuer or cfg.get("issuer")
    if not issuer:
        raise SystemExit("give --issuer, or --config with auth.oidc.issuer")
    async with httpx.AsyncClient(timeout=10) as client:
        rep, found = await check(issuer, a.console_origin.rstrip("/"), client, a.token, cfg)
    if found.get("jwks_url"):
        print("\nauth block for the tenant config:\n" + snippet(found, cfg.get("audience", "")))
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
