"""User accounts for the console: each person has their own username and password and one role (viewer < qa < supervisor < admin).

Passwords are stored only as scrypt hashes (salted, never reversible, never logged). A person signs in with username and password and gets a session token that
is random, kept only as a SHA-256 hash, valid for 12 hours, and ends when they sign out, change their password, are deactivated, or have their role changed.
Five wrong passwords lock the account for 10 minutes. The very first administrator is created from the sign-in screen when no account exists yet.
UserService holds the rules; MemoryUserStore and PgUserStore (tables app_users and app_sessions in db/schema.sql) only keep the rows.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from .ai.ask import ROLE_RANK

SESSION_HOURS = 12
MAX_FAILURES = 5
LOCK_MINUTES = 10
MIN_PASSWORD = 10
USERNAME = re.compile(r"^[a-z0-9][a-z0-9._@-]{2,39}$")
SCRYPT = (2 ** 14, 8, 1)


class UserError(Exception):
    """A rule was broken. `status` is the HTTP status to answer with and `message` is safe to show the person."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class User:
    id: int
    username: str
    name: str
    role: str
    active: bool = True
    last_login: str | None = None
    created_at: str = ""

    def public(self) -> dict:
        return asdict(self)


# ---------- password hashing ----------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = SCRYPT
    h = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, h = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(h) // 2)
        return hmac.compare_digest(got, bytes.fromhex(h))
    except (ValueError, TypeError):
        return False


_DUMMY = None


def _dummy_hash() -> str:
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password("not-a-real-password")
    return _DUMMY


def check_password_rules(password: str, username: str = "") -> None:
    if len(password) < MIN_PASSWORD:
        raise UserError(422, f"The password must be at least {MIN_PASSWORD} characters.")
    if len(password) > 200:
        raise UserError(422, "The password is too long (200 characters at most).")
    if username and password.lower() == username.lower():
        raise UserError(422, "The password must not be the same as the username.")
    if len(set(password)) < 4:
        raise UserError(422, "That password is too simple. Use a mix of different characters.")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------- stores (rows only; the rules are in UserService) ----------
class UsernameTaken(Exception):
    pass


class MemoryUserStore:
    def __init__(self) -> None:
        self._u: dict[int, dict] = {}
        self._s: dict[str, dict] = {}
        self._next = 1

    def _pub(self, r: dict) -> User:
        return User(r["id"], r["username"], r["name"], r["role"], r["active"], r["last_login"], r["created_at"])

    async def count(self) -> int:
        return len(self._u)

    async def active_admins(self) -> int:
        return sum(1 for r in self._u.values() if r["role"] == "admin" and r["active"])

    async def create(self, username: str, name: str, role: str, pw_hash: str, only_if_empty: bool = False) -> User | None:
        if only_if_empty and self._u:
            return None
        if any(r["username"] == username for r in self._u.values()):
            raise UsernameTaken(username)
        r = {"id": self._next, "username": username, "name": name, "role": role, "pw_hash": pw_hash, "active": True, "failed": 0, "locked_until": None,
             "last_login": None, "created_at": datetime.now(timezone.utc).isoformat()}
        self._u[self._next] = r
        self._next += 1
        return self._pub(r)

    async def by_username(self, username: str):
        r = next((r for r in self._u.values() if r["username"] == username), None)
        return dict(r) if r else None

    async def get(self, uid: int) -> User | None:
        return self._pub(self._u[uid]) if uid in self._u else None

    async def list(self) -> list[User]:
        return [self._pub(r) for r in sorted(self._u.values(), key=lambda r: r["id"])]

    async def update(self, uid: int, **fields) -> User | None:
        r = self._u.get(uid)
        if not r:
            return None
        r.update({k: v for k, v in fields.items() if v is not None})
        return self._pub(r)

    async def set_password(self, uid: int, pw_hash: str) -> None:
        self._u[uid].update(pw_hash=pw_hash, failed=0, locked_until=None)

    async def note_failure(self, uid: int, now: datetime) -> datetime | None:
        r = self._u[uid]
        r["failed"] += 1
        if r["failed"] >= MAX_FAILURES:
            r["locked_until"], r["failed"] = now + timedelta(minutes=LOCK_MINUTES), 0
        return r["locked_until"]

    async def note_success(self, uid: int, now: datetime) -> None:
        self._u[uid].update(failed=0, locked_until=None, last_login=now.isoformat())

    async def add_session(self, th: str, uid: int, expires: datetime) -> None:
        self._s[th] = {"uid": uid, "expires": expires}

    async def session_user(self, th: str, now: datetime) -> User | None:
        s = self._s.get(th)
        if not s or s["expires"] <= now:
            self._s.pop(th, None)
            return None
        return await self.get(s["uid"])

    async def drop_session(self, th: str) -> None:
        self._s.pop(th, None)

    async def drop_user_sessions(self, uid: int, keep: str | None = None) -> None:
        self._s = {k: v for k, v in self._s.items() if v["uid"] != uid or k == keep}


class PgUserStore:
    def __init__(self, pool) -> None:
        self.pool = pool

    @staticmethod
    def _pub(r) -> User:
        return User(r["id"], r["username"], r["name"], r["role"], r["active"], r["last_login"].isoformat() if r["last_login"] else None, r["created_at"].isoformat())

    async def count(self) -> int:
        async with self.pool.guard() as con:
            return await con.fetchval("SELECT count(*) FROM app_users")

    async def active_admins(self) -> int:
        async with self.pool.guard() as con:
            return await con.fetchval("SELECT count(*) FROM app_users WHERE role = 'admin' AND active")

    async def create(self, username: str, name: str, role: str, pw_hash: str, only_if_empty: bool = False) -> User | None:
        import asyncpg
        cond = "WHERE NOT EXISTS (SELECT 1 FROM app_users)" if only_if_empty else ""
        try:
            async with self.pool.guard() as con:
                r = await con.fetchrow(f"INSERT INTO app_users (username, name, role, pw_hash) SELECT $1, $2, $3, $4 {cond} RETURNING *", username, name, role, pw_hash)
        except asyncpg.UniqueViolationError:
            raise UsernameTaken(username) from None
        return self._pub(r) if r else None

    async def by_username(self, username: str):
        async with self.pool.guard() as con:
            r = await con.fetchrow("SELECT * FROM app_users WHERE lower(username) = $1", username)
        return dict(r) if r else None

    async def get(self, uid: int) -> User | None:
        async with self.pool.guard() as con:
            r = await con.fetchrow("SELECT * FROM app_users WHERE id = $1", uid)
        return self._pub(r) if r else None

    async def list(self) -> list[User]:
        async with self.pool.guard() as con:
            return [self._pub(r) for r in await con.fetch("SELECT * FROM app_users ORDER BY id")]

    async def update(self, uid: int, **fields) -> User | None:
        sets = {k: v for k, v in fields.items() if v is not None and k in ("name", "role", "active")}
        if sets:
            cols = ", ".join(f"{k} = ${i + 2}" for i, k in enumerate(sets))
            async with self.pool.guard() as con:
                await con.execute(f"UPDATE app_users SET {cols} WHERE id = $1", uid, *sets.values())
        return await self.get(uid)

    async def set_password(self, uid: int, pw_hash: str) -> None:
        async with self.pool.guard() as con:
            await con.execute("UPDATE app_users SET pw_hash = $2, failed = 0, locked_until = NULL WHERE id = $1", uid, pw_hash)

    async def note_failure(self, uid: int, now: datetime) -> datetime | None:
        async with self.pool.guard() as con:
            r = await con.fetchrow(
                """UPDATE app_users SET failed = CASE WHEN failed + 1 >= $2 THEN 0 ELSE failed + 1 END,
                   locked_until = CASE WHEN failed + 1 >= $2 THEN $3::timestamptz ELSE locked_until END WHERE id = $1 RETURNING locked_until""",
                uid, MAX_FAILURES, now + timedelta(minutes=LOCK_MINUTES))
        return r["locked_until"]

    async def note_success(self, uid: int, now: datetime) -> None:
        async with self.pool.guard() as con:
            await con.execute("UPDATE app_users SET failed = 0, locked_until = NULL, last_login = $2 WHERE id = $1", uid, now)

    async def add_session(self, th: str, uid: int, expires: datetime) -> None:
        async with self.pool.guard() as con:
            await con.execute("DELETE FROM app_sessions WHERE expires_at < now()")
            await con.execute("INSERT INTO app_sessions (token_hash, user_id, expires_at) VALUES ($1, $2, $3)", th, uid, expires)

    async def session_user(self, th: str, now: datetime) -> User | None:
        async with self.pool.guard() as con:
            r = await con.fetchrow("SELECT u.* FROM app_sessions s JOIN app_users u ON u.id = s.user_id WHERE s.token_hash = $1 AND s.expires_at > $2", th, now)
        return self._pub(r) if r else None

    async def drop_session(self, th: str) -> None:
        async with self.pool.guard() as con:
            await con.execute("DELETE FROM app_sessions WHERE token_hash = $1", th)

    async def drop_user_sessions(self, uid: int, keep: str | None = None) -> None:
        async with self.pool.guard() as con:
            await con.execute("DELETE FROM app_sessions WHERE user_id = $1 AND token_hash IS DISTINCT FROM $2", uid, keep)


# ---------- the rules ----------
def clean_username(u: str) -> str:
    u = (u or "").strip().lower()
    if not USERNAME.match(u):
        raise UserError(422, "The username must be 3 to 40 characters: letters, digits, dot, dash, underscore or @.")
    return u


def clean_name(n: str) -> str:
    n = (n or "").strip()
    if not 1 <= len(n) <= 80:
        raise UserError(422, "Enter the person's name (up to 80 characters).")
    return n


def clean_role(r: str) -> str:
    if r not in ROLE_RANK:
        raise UserError(422, "The role must be viewer, qa, supervisor or admin.")
    return r


class UserService:
    def __init__(self, store, clock=lambda: datetime.now(timezone.utc)) -> None:
        self.store, self.clock = store, clock

    async def needs_setup(self) -> bool:
        return await self.store.count() == 0

    async def create_first_admin(self, username: str, name: str, password: str) -> User:
        username = clean_username(username)
        check_password_rules(password, username)
        try:
            u = await self.store.create(username, clean_name(name), "admin", hash_password(password), only_if_empty=True)
        except UsernameTaken:
            u = None
        if u is None:
            raise UserError(409, "An administrator already exists. Sign in instead.")
        return u

    async def create(self, username: str, name: str, role: str, password: str) -> User:
        username = clean_username(username)
        check_password_rules(password, username)
        try:
            return await self.store.create(username, clean_name(name), clean_role(role), hash_password(password))
        except UsernameTaken:
            raise UserError(409, "That username is already taken.") from None

    async def login(self, username: str, password: str) -> tuple[str, datetime, User]:
        now = self.clock()
        row = await self.store.by_username((username or "").strip().lower())
        if row and row["locked_until"] and row["locked_until"] > now:
            mins = max(1, int((row["locked_until"] - now).total_seconds() // 60) + 1)
            raise UserError(429, f"Too many wrong passwords. Try again in {mins} minute{'s' if mins != 1 else ''}.")
        ok = verify_password(password or "", row["pw_hash"] if row else _dummy_hash())  # a wrong username costs the same time as a wrong password
        if not row or not ok or not row["active"]:
            if row and row["active"]:
                await self.store.note_failure(row["id"], now)
            raise UserError(401, "Wrong username or password.")
        await self.store.note_success(row["id"], now)
        token = secrets.token_urlsafe(32)
        expires = now + timedelta(hours=SESSION_HOURS)
        await self.store.add_session(_token_hash(token), row["id"], expires)
        return token, expires, await self.store.get(row["id"])

    async def resolve(self, token: str) -> User | None:
        if not token or len(token) > 200:
            return None
        u = await self.store.session_user(_token_hash(token), self.clock())
        return u if u and u.active else None

    async def logout(self, token: str) -> None:
        await self.store.drop_session(_token_hash(token))

    async def _guard_last_admin(self, uid: int, role: str | None, active: bool | None) -> None:
        u = await self.store.get(uid)
        if u and u.role == "admin" and u.active and ((role and role != "admin") or active is False) and await self.store.active_admins() <= 1:
            raise UserError(409, "This is the last active administrator. Make someone else an administrator first.")

    async def update(self, uid: int, *, name: str | None = None, role: str | None = None, active: bool | None = None, by: int | None = None) -> User:
        if await self.store.get(uid) is None:
            raise UserError(404, "No such user.")
        if uid == by and active is False:
            raise UserError(409, "You cannot deactivate your own account.")
        if role is not None:
            clean_role(role)
        await self._guard_last_admin(uid, role, active)
        u = await self.store.update(uid, name=clean_name(name) if name is not None else None, role=role, active=active)
        if role is not None or active is False:
            await self.store.drop_user_sessions(uid)  # a changed role or a deactivation must not wait for the old session to expire
        return u

    async def reset_password(self, uid: int, password: str) -> None:
        u = await self.store.get(uid)
        if u is None:
            raise UserError(404, "No such user.")
        check_password_rules(password, u.username)
        await self.store.set_password(uid, hash_password(password))
        await self.store.drop_user_sessions(uid)

    async def change_own_password(self, user: User, current: str, new: str, keep_token: str) -> None:
        row = await self.store.by_username(user.username)
        if not row or not verify_password(current or "", row["pw_hash"]):
            raise UserError(403, "The current password is wrong.")
        check_password_rules(new, user.username)
        await self.store.set_password(user.id, hash_password(new))
        await self.store.drop_user_sessions(user.id, keep=_token_hash(keep_token))  # signed in elsewhere? those sessions end; this one stays

    async def list(self) -> list[User]:
        return await self.store.list()


def main() -> int:
    """Recovery from a lost administrator password: python -m agent.users reset <username>   (reads DATABASE_URL; asks for the new password)."""
    import asyncio
    import getpass
    import os
    import sys

    from .db import PgPool
    if len(sys.argv) != 3 or sys.argv[1] != "reset":
        print("usage: python -m agent.users reset <username>")
        return 2
    if not os.environ.get("DATABASE_URL"):
        print("DATABASE_URL is not set.")
        return 2
    pw = getpass.getpass("New password: ")
    if pw != getpass.getpass("Again: "):
        print("The two passwords differ.")
        return 1

    async def run() -> str:
        svc = UserService(PgUserStore(PgPool()))
        row = await svc.store.by_username(sys.argv[2].strip().lower())
        if not row:
            return "No such user."
        await svc.reset_password(row["id"], pw)
        return "Password changed. All sessions of that user were ended."
    try:
        print(asyncio.run(run()))
    except UserError as e:
        print(e.message)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
