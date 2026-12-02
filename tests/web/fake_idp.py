"""A small stand-in for an OIDC identity provider, for tests only. It follows the real rules the console and the API rely on:
authorization code with PKCE (S256, one-time codes, redirect URI checked), signed RS256 tokens with a published key, roles in a claim.
Run by tests/web/test_signin.py:  IDP_BASE=http://127.0.0.1:PORT IDP_AUDIENCE=... IDP_CLIENT_ID=... IDP_REDIRECT=http://127.0.0.1:APIPORT/ uvicorn tests.web.fake_idp:app
Pick who signs in with ?login_hint=admin|viewer|norole on the authorize URL.
"""
import base64
import hashlib
import json
import os
import secrets
import time
from urllib.parse import parse_qs, urlencode

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse

BASE, AUDIENCE, CLIENT_ID, REDIRECT = (os.environ.get(k, "") for k in ("IDP_BASE", "IDP_AUDIENCE", "IDP_CLIENT_ID", "IDP_REDIRECT"))
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ROLES = {"admin": ["voice-admin"], "viewer": ["voice-viewer"], "norole": []}
CORS_ORIGIN = os.environ.get("IDP_CORS", "*")  # "" turns the browser permission off, to test the check that looks for it
codes: dict[str, dict] = {}
app = FastAPI()


@app.get("/.well-known/openid-configuration")
def discovery():
    return {"issuer": BASE, "authorization_endpoint": f"{BASE}/authorize", "token_endpoint": f"{BASE}/token", "jwks_uri": f"{BASE}/jwks.json",
            "response_types_supported": ["code"], "code_challenge_methods_supported": ["S256"], "id_token_signing_alg_values_supported": ["RS256"]}


def sign_token(claims: dict) -> str:
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


@app.get("/jwks.json")
def jwks():
    pub = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
    return {"keys": [{**pub, "kid": "k1", "alg": "RS256", "use": "sig"}]}


@app.get("/authorize")
def authorize(response_type: str = "", client_id: str = "", redirect_uri: str = "", state: str = "", code_challenge: str = "", code_challenge_method: str = "",
              scope: str = "", login_hint: str = "admin"):
    if client_id != CLIENT_ID or not redirect_uri.startswith(REDIRECT) or response_type != "code" or code_challenge_method != "S256" or not code_challenge or not state:
        return JSONResponse({"error": "invalid_request"}, status_code=400)
    code = secrets.token_urlsafe(24)
    codes[code] = {"challenge": code_challenge, "redirect_uri": redirect_uri, "user": login_hint}
    return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", status_code=302)


@app.post("/token")
async def token(request: Request):
    form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}  # read by hand: a form parser would add a dependency just for this test helper
    grant_type, code, redirect_uri, client_id, code_verifier = (form.get(k, "") for k in ("grant_type", "code", "redirect_uri", "client_id", "code_verifier"))
    cors = {"Access-Control-Allow-Origin": CORS_ORIGIN} if CORS_ORIGIN else {}
    c = codes.pop(code, None)  # a code works once
    if grant_type != "authorization_code" or c is None or client_id != CLIENT_ID or redirect_uri != c["redirect_uri"]:
        return JSONResponse({"error": "invalid_grant"}, status_code=400, headers=cors)
    if b64u(hashlib.sha256(code_verifier.encode()).digest()) != c["challenge"]:
        return JSONResponse({"error": "invalid_grant", "error_description": "PKCE check failed"}, status_code=400, headers=cors)
    now = int(time.time())
    who = c["user"]
    common = {"iss": BASE, "sub": f"user-{who}", "email": f"{who}@demo.co", "iat": now, "exp": now + 600, "roles": ROLES.get(who, [])}
    sign = sign_token
    return JSONResponse({"access_token": sign({**common, "aud": AUDIENCE}), "id_token": sign({**common, "aud": CLIENT_ID}), "token_type": "Bearer", "expires_in": 600}, headers=cors)
