"""Console accounts: passwords, sessions, lockout, roles, the first administrator, and the endpoints around them. Memory always; Postgres when TEST_PG_DSN is set."""
from datetime import datetime, time, timedelta, timezone

import httpx
import pytest
from conftest import DSN, pg_schema

from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, LazyLiveKitBackend
from agent.users import LOCK_MINUTES, MAX_FAILURES, SESSION_HOURS, MemoryUserStore, PgUserStore, UserError, UserService, hash_password, verify_password
from api.app import create_app
from api.auth import LocalAuth, StaticAuth

PW = "correct horse battery"
H = lambda t: {"Authorization": f"Bearer {t}"}


class Clock:
    def __init__(self):
        self.now = datetime.now(timezone.utc)  # a fixed date goes stale: the Postgres store purges sessions that expired by the real clock

    def __call__(self):
        return self.now


@pytest.fixture(params=["memory", "postgres"])
async def svc(request):
    clock = Clock()
    if request.param == "memory":
        s = UserService(MemoryUserStore(), clock)
        s.clock_obj = clock
        yield s
    elif not DSN:
        pytest.skip("set TEST_PG_DSN to run the Postgres variant")
    else:
        async with pg_schema() as pool:
            s = UserService(PgUserStore(pool), clock)
            s.clock_obj = clock
            yield s


# ---------- hashing ----------
def test_passwords_are_salted_hashes_that_verify_only_the_right_password():
    a, b = hash_password(PW), hash_password(PW)
    assert a != b and PW not in a and a.startswith("scrypt$")
    assert verify_password(PW, a) and not verify_password(PW + "x", a) and not verify_password(PW, "garbage") and not verify_password(PW, "")


@pytest.mark.parametrize("pw", ["short", "aaaaaaaaaaaa", "alice-the-user"])
async def test_weak_passwords_are_refused(svc, pw):
    with pytest.raises(UserError) as e:
        await svc.create("alice-the-user", "Alice", "viewer", pw)
    assert e.value.status == 422


@pytest.mark.parametrize("name", ["ab", "Has Space", "x" * 41, "-lead", ""])
async def test_bad_usernames_are_refused(svc, name):
    with pytest.raises(UserError) as e:
        await svc.create(name, "A", "viewer", PW)
    assert e.value.status == 422


# ---------- first administrator ----------
async def test_the_first_administrator_can_be_created_once_and_only_while_there_are_no_accounts(svc):
    assert await svc.needs_setup()
    u = await svc.create_first_admin("Boss", "The Boss", PW)
    assert u.role == "admin" and u.username == "boss" and not await svc.needs_setup()
    with pytest.raises(UserError) as e:
        await svc.create_first_admin("other", "Other", PW)
    assert e.value.status == 409


# ---------- login, sessions ----------
async def test_login_gives_a_session_that_resolves_expires_and_ends_on_logout(svc):
    await svc.create("ann", "Ann Lee", "qa", PW)
    token, exp, u = await svc.login("  ANN ", PW)  # the username is not case-sensitive
    assert u.role == "qa" and exp - svc.clock_obj.now == timedelta(hours=SESSION_HOURS) and token not in str(await svc.list())
    assert (await svc.resolve(token)).username == "ann"
    assert await svc.resolve("nope") is None and await svc.resolve("") is None
    svc.clock_obj.now += timedelta(hours=SESSION_HOURS, seconds=1)
    assert await svc.resolve(token) is None
    svc.clock_obj.now -= timedelta(hours=SESSION_HOURS)
    t2, _, _ = await svc.login("ann", PW)
    await svc.logout(t2)
    assert await svc.resolve(t2) is None


async def test_wrong_username_and_wrong_password_look_the_same(svc):
    await svc.create("ann", "Ann", "viewer", PW)
    msgs = set()
    for u, p in (("ann", "wrong-password-here"), ("nobody", PW)):
        with pytest.raises(UserError) as e:
            await svc.login(u, p)
        msgs.add((e.value.status, e.value.message))
    assert msgs == {(401, "Wrong username or password.")}


async def test_five_wrong_passwords_lock_the_account_even_for_the_right_one_until_the_time_passes(svc):
    await svc.create("ann", "Ann", "viewer", PW)
    for _ in range(MAX_FAILURES):
        with pytest.raises(UserError):
            await svc.login("ann", "wrong-password-here")
    with pytest.raises(UserError) as e:
        await svc.login("ann", PW)
    assert e.value.status == 429 and "minute" in e.value.message
    svc.clock_obj.now += timedelta(minutes=LOCK_MINUTES, seconds=5)
    assert (await svc.login("ann", PW))[2].username == "ann"


async def test_a_successful_login_clears_earlier_failures(svc):
    await svc.create("ann", "Ann", "viewer", PW)
    for _ in range(MAX_FAILURES - 1):
        with pytest.raises(UserError):
            await svc.login("ann", "wrong-password-here")
    await svc.login("ann", PW)
    for _ in range(MAX_FAILURES - 1):
        with pytest.raises(UserError):
            await svc.login("ann", "wrong-password-here")
    assert (await svc.login("ann", PW))[2].username == "ann"  # four more failures did not lock: the counter had been reset


async def test_a_deactivated_account_cannot_sign_in_and_its_sessions_end(svc):
    a = await svc.create("adm", "Admin", "admin", PW)
    u = await svc.create("ann", "Ann", "viewer", PW)
    token, _, _ = await svc.login("ann", PW)
    await svc.update(u.id, active=False, by=a.id)
    assert await svc.resolve(token) is None
    with pytest.raises(UserError) as e:
        await svc.login("ann", PW)
    assert e.value.status == 401


async def test_changing_a_role_ends_that_persons_sessions_so_it_applies_at_once(svc):
    a = await svc.create("adm", "Admin", "admin", PW)
    u = await svc.create("ann", "Ann", "viewer", PW)
    token, _, _ = await svc.login("ann", PW)
    await svc.update(u.id, role="supervisor", by=a.id)
    assert await svc.resolve(token) is None
    assert (await svc.login("ann", PW))[2].role == "supervisor"
    with pytest.raises(UserError):
        await svc.update(u.id, role="boss", by=a.id)


async def test_the_last_active_administrator_cannot_be_demoted_or_deactivated_nor_can_you_deactivate_yourself(svc):
    a = await svc.create("adm", "Admin", "admin", PW)
    for kw in ({"role": "viewer"}, {"active": False}):
        with pytest.raises(UserError) as e:
            await svc.update(a.id, by=a.id + 99, **kw)
        assert e.value.status == 409 and "last active administrator" in e.value.message
    b = await svc.create("adm2", "Admin Two", "admin", PW)
    with pytest.raises(UserError) as e:
        await svc.update(a.id, active=False, by=a.id)
    assert "your own account" in e.value.message
    await svc.update(a.id, role="viewer", by=b.id)  # now there is another one
    assert (await svc.store.get(a.id)).role == "viewer"


async def test_changing_your_own_password_needs_the_current_one_and_ends_your_other_sessions(svc):
    await svc.create("ann", "Ann", "viewer", PW)
    t1, _, u = await svc.login("ann", PW)
    t2, _, _ = await svc.login("ann", PW)
    with pytest.raises(UserError) as e:
        await svc.change_own_password(u, "not-the-current-one", "a brand new password", t1)
    assert e.value.status == 403
    await svc.change_own_password(u, PW, "a brand new password", t1)
    assert await svc.resolve(t1) and await svc.resolve(t2) is None
    with pytest.raises(UserError):
        await svc.login("ann", PW)
    assert (await svc.login("ann", "a brand new password"))[2].username == "ann"


async def test_an_admin_reset_ends_all_sessions_and_unlocks(svc):
    a = await svc.create("adm", "Admin", "admin", PW)
    u = await svc.create("ann", "Ann", "viewer", PW)
    token, _, _ = await svc.login("ann", PW)
    for _ in range(MAX_FAILURES):
        with pytest.raises(UserError):
            await svc.login("ann", "wrong-password-here")
    await svc.reset_password(u.id, "another long password")
    assert await svc.resolve(token) is None
    assert (await svc.login("ann", "another long password"))[2].username == "ann"
    with pytest.raises(UserError):
        await svc.create("adm", "Dup", "viewer", PW)
    assert a.id != u.id


# ---------- endpoints ----------
def make(static=None):
    users = UserService(MemoryUserStore())
    crm, data = MemoryAdapter(), MemorySources(seed=False)
    app = create_app(crm=crm, data=data, llm=StubLlm(), dialer=Dialer(crm, LazyLiveKitBackend({}), DialPolicy(window=(time(0, 0), time(23, 59, 59)))),
                     auth=LocalAuth(users, StaticAuth({static: "admin"}) if static else None), auth_public={"mode": "local"}, users=users, config={"company": "Acme"})
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t"), users


async def setup(c, username="boss"):
    r = await c.post("/api/auth/setup", json={"username": username, "name": "The Boss", "password": PW})
    return r.json()["token"]


async def test_the_sign_in_screen_is_told_whether_setup_is_needed_and_nothing_else_is_open_before_it():
    c, _ = make()
    cfg = (await c.get("/api/auth/config")).json()
    assert cfg["mode"] == "local" and cfg["needs_setup"] is True and cfg["company"] == "Acme"
    assert (await c.get("/api/calls")).status_code == 401 and (await c.get("/api/me", headers=H("guess"))).status_code == 401
    tok = await setup(c)
    assert (await c.get("/api/auth/config")).json()["needs_setup"] is False
    assert (await c.get("/api/me", headers=H(tok))).json() == {"name": "boss", "username": "boss", "role": "admin"}
    r = await c.post("/api/auth/setup", json={"username": "evil", "name": "Evil", "password": PW})
    assert r.status_code == 409  # setup is closed once an account exists


async def test_login_logout_and_the_token_stops_working_after_logout():
    c, _ = make()
    await setup(c)
    r = await c.post("/api/auth/login", json={"username": "boss", "password": PW})
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
    tok = r.json()["token"]
    assert (await c.get("/api/me", headers=H(tok))).status_code == 200
    await c.post("/api/auth/logout", headers=H(tok))
    assert (await c.get("/api/me", headers=H(tok))).status_code == 401
    assert (await c.post("/api/auth/login", json={"username": "boss", "password": "wrong-wrong-wrong"})).status_code == 401


async def test_lockout_is_a_429_and_logins_are_audited_without_the_password():
    c, _ = make()
    tok = await setup(c)
    for _ in range(MAX_FAILURES):
        await c.post("/api/auth/login", json={"username": "boss", "password": "wrong-password-here"})
    r = await c.post("/api/auth/login", json={"username": "boss", "password": PW})
    assert r.status_code == 429
    rows = (await c.get("/api/audit", headers=H(tok))).json()
    assert any(x["action"] == "auth.login_failed" for x in rows) and PW not in str(rows) and "wrong-password-here" not in str(rows)


async def test_only_an_admin_manages_users_and_the_roles_then_apply():
    c, _ = make()
    adm = await setup(c)
    for body in ({"username": "vic", "name": "Vic", "role": "viewer", "password": PW}, {"username": "sue", "name": "Sue", "role": "supervisor", "password": PW}):
        assert (await c.post("/api/users", json=body, headers=H(adm))).status_code == 201
    vic = (await c.post("/api/auth/login", json={"username": "vic", "password": PW})).json()["token"]
    sue = (await c.post("/api/auth/login", json={"username": "sue", "password": PW})).json()["token"]
    for tok in (vic, sue):
        assert (await c.get("/api/users", headers=H(tok))).status_code == 403
        assert (await c.post("/api/users", json={"username": "x" * 5, "name": "X", "role": "admin", "password": PW}, headers=H(tok))).status_code == 403
    assert (await c.get("/api/calls", headers=H(vic))).status_code == 200 and (await c.get("/api/crm/orders", headers=H(vic))).status_code == 403
    assert (await c.get("/api/crm/orders", headers=H(sue))).status_code != 403  # allowed in (501: this test app has no CRM admin attached)
    assert "pw_hash" not in str((await c.get("/api/users", headers=H(adm))).json())
    assert (await c.post("/api/users", json={"username": "vic", "name": "Dup", "role": "viewer", "password": PW}, headers=H(adm))).status_code == 409
    assert (await c.post("/api/users", json={"username": "bad one", "name": "B", "role": "viewer", "password": PW}, headers=H(adm))).status_code == 422


async def test_deactivating_someone_signs_them_out_immediately_and_the_last_admin_is_protected():
    c, _ = make()
    adm = await setup(c)
    uid = (await c.post("/api/users", json={"username": "vic", "name": "Vic", "role": "viewer", "password": PW}, headers=H(adm))).json()["id"]
    vic = (await c.post("/api/auth/login", json={"username": "vic", "password": PW})).json()["token"]
    assert (await c.put(f"/api/users/{uid}", json={"active": False}, headers=H(adm))).status_code == 200
    assert (await c.get("/api/me", headers=H(vic))).status_code == 401
    me_id = next(u["id"] for u in (await c.get("/api/users", headers=H(adm))).json() if u["username"] == "boss")
    assert (await c.put(f"/api/users/{me_id}", json={"role": "viewer"}, headers=H(adm))).status_code == 409
    assert (await c.put(f"/api/users/{me_id}", json={"active": False}, headers=H(adm))).status_code == 409
    assert (await c.put("/api/users/999", json={"name": "x"}, headers=H(adm))).status_code == 404


async def test_password_change_and_admin_reset_over_the_api():
    c, _ = make()
    adm = await setup(c)
    uid = (await c.post("/api/users", json={"username": "vic", "name": "Vic", "role": "viewer", "password": PW}, headers=H(adm))).json()["id"]
    vic = (await c.post("/api/auth/login", json={"username": "vic", "password": PW})).json()["token"]
    assert (await c.post("/api/auth/password", json={"current": "wrong-wrong-wrong", "new": "my new long password"}, headers=H(vic))).status_code == 403
    assert (await c.post("/api/auth/password", json={"current": PW, "new": "short"}, headers=H(vic))).status_code == 422
    assert (await c.post("/api/auth/password", json={"current": PW, "new": "my new long password"}, headers=H(vic))).status_code == 200
    assert (await c.post("/api/auth/login", json={"username": "vic", "password": "my new long password"})).status_code == 200
    assert (await c.post(f"/api/users/{uid}/password", json={"password": PW + "!!"}, headers=H(vic))).status_code == 403
    assert (await c.post(f"/api/users/{uid}/password", json={"password": PW + "!!"}, headers=H(adm))).status_code == 200
    assert (await c.post("/api/auth/login", json={"username": "vic", "password": PW + "!!"})).status_code == 200
    assert PW not in str((await c.get("/api/audit", headers=H(adm))).json())


async def test_static_tokens_work_only_when_explicitly_allowed():
    c, _ = make()
    assert (await c.get("/api/me", headers=H("devtoken"))).status_code == 401
    c2, _ = make(static="devtoken")
    assert (await c2.get("/api/me", headers=H("devtoken"))).status_code == 200


async def test_other_auth_modes_say_accounts_are_not_available():
    from api.app import parse_tokens
    crm = MemoryAdapter()
    app = create_app(crm=crm, data=MemorySources(), llm=StubLlm(), dialer=Dialer(crm, LazyLiveKitBackend({}), DialPolicy()), tokens=parse_tokens("t:admin"))
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    assert (await c.post("/api/auth/login", json={"username": "a", "password": "b"})).status_code == 501
    assert (await c.get("/api/users", headers=H("t"))).status_code == 501
    assert "needs_setup" not in (await c.get("/api/auth/config")).json()
