"""scripts/oidc_check.py against the fake identity provider (in process, no network)."""
import importlib
import importlib.util
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
BASE, AUD = "http://idp.test", "voice-agent-api"
CFG = {"audience": AUD, "role_claim": "roles", "role_map": {"voice-admin": "admin", "voice-viewer": "viewer"}}


@pytest.fixture
def idp(monkeypatch):
    for k, v in {"IDP_BASE": BASE, "IDP_AUDIENCE": AUD, "IDP_CLIENT_ID": "console", "IDP_REDIRECT": "http://console.test/"}.items():
        monkeypatch.setenv(k, v)
    sys.modules.pop("tests.web.fake_idp", None)
    return importlib.import_module("tests.web.fake_idp")


@pytest.fixture(scope="module")
def check_mod():
    spec = importlib.util.spec_from_file_location("oidc_check", ROOT / "scripts" / "oidc_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def client(idp):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=idp.app), base_url=BASE)


def token(idp, roles, aud=AUD, exp=600):
    now = int(time.time())
    return idp.sign_token({"iss": BASE, "aud": aud, "sub": "u1", "email": "a@demo.co", "iat": now, "exp": now + exp, "roles": roles})


def levels(rep):
    return [lv for lv, _ in rep.rows]


async def test_a_correctly_set_up_provider_passes_every_check_and_the_account_gets_its_role(idp, check_mod):
    async with client(idp) as c:
        rep, found = await check_mod.check(BASE, "http://console.test", c, token(idp, ["voice-admin"]), CFG)
    assert not rep.failed and "WARN" not in levels(rep), rep.rows
    assert found["authorize_url"] == BASE + "/authorize" and found["token_url"] == BASE + "/token" and found["jwks_url"] == BASE + "/jwks.json"
    assert any("would get the role 'admin'" in m for _, m in rep.rows)
    text = check_mod.snippet(found, AUD)
    assert "mode: oidc" in text and f"issuer: {BASE}" in text and "authorize_url: " + BASE + "/authorize" in text and "client_id:" in text


async def test_an_issuer_that_differs_by_a_trailing_slash_is_called_out(idp, check_mod):
    async with client(idp) as c:
        rep, _ = await check_mod.check(BASE + "/", "http://console.test", c)
    msg = " ".join(m for lv, m in rep.rows if lv == "FAIL")
    assert rep.failed and "trailing slash" in msg and "exact" in msg


async def test_a_token_for_the_wrong_audience_and_an_account_with_no_role_are_explained(idp, check_mod):
    async with client(idp) as c:
        wrong, _ = await check_mod.check(BASE, "http://console.test", c, token(idp, ["voice-admin"], aud="something-else"), CFG)
        norole, _ = await check_mod.check(BASE, "http://console.test", c, token(idp, ["marketing"]), CFG)
        expired, _ = await check_mod.check(BASE, "http://console.test", c, token(idp, ["voice-admin"], exp=-3600), CFG)
    assert wrong.failed and "audience" in [m for lv, m in wrong.rows if lv == "FAIL"][0]
    assert norole.failed and "role_map" in [m for lv, m in norole.rows if lv == "FAIL"][0] and "403" in [m for lv, m in norole.rows if lv == "FAIL"][0]
    assert expired.failed and "401" in [m for lv, m in expired.rows if lv == "FAIL"][0]


async def test_a_provider_that_does_not_allow_the_console_in_the_browser_is_caught(idp, check_mod, monkeypatch):
    monkeypatch.setattr(idp, "CORS_ORIGIN", "")
    async with client(idp) as c:
        rep, _ = await check_mod.check(BASE, "http://console.test", c)
    assert rep.failed and any("Access-Control-Allow-Origin" in m and "web origin" in m for lv, m in rep.rows if lv == "FAIL")
    monkeypatch.setattr(idp, "CORS_ORIGIN", "http://console.test")
    async with client(idp) as c:
        assert not (await check_mod.check(BASE, "http://console.test", c))[0].failed
    monkeypatch.setattr(idp, "CORS_ORIGIN", "http://somewhere-else.test")
    async with client(idp) as c:
        assert (await check_mod.check(BASE, "http://console.test", c))[0].failed  # allowed for another site, not for this one


async def test_an_unreachable_provider_is_one_clear_failure(check_mod):
    def down(req): raise httpx.ConnectError("no route", request=req)
    async with httpx.AsyncClient(transport=httpx.MockTransport(down)) as c:
        rep, found = await check_mod.check("https://nowhere.test", "http://console.test", c)
    assert rep.failed and found == {} and len(rep.rows) == 1 and "check the issuer address" in rep.rows[0][1]
