"""Phone lines, managed from the console instead of a config file.

A line is either an inbound line (the numbers your carrier delivers to LiveKit, and the carrier addresses allowed to send them) or an outbound line (a caller ID plus the
carrier's SIP address and login). Lines are kept in the database; carrier passwords are encrypted like every other key. "Apply to LiveKit" creates or updates the matching
LiveKit SIP trunks and the dispatch rule that sends inbound calls to the agent, and remembers the ids LiveKit gave. This replaces running `python -m tools.sip_setup`.

Taking a line out of service is real, not a drill: outbound calls skip it and go through the next line with the same caller ID (a lower priority number is tried first);
with no other line the call is refused with a plain message. Taking an inbound line out of service removes its dispatch rule so the agent stops answering on it.
Every dial attempt is recorded, so the Numbers page shows which line is failing: a carrier or line error counts against it, a customer who is busy or does not answer does not.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

AGENT_NAME = "voice-agent"
UNANSWERED_CODES = {"408", "480", "486", "487", "600", "603"}  # busy, no answer, declined: the customer's side, not the line's
FAIL_STREAK = 3  # this many line errors in a row, recently, mark a line as failing


class LineError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class Line:
    id: int
    kind: str
    name: str
    caller_id: str = ""
    address: str = ""
    numbers: list[str] = field(default_factory=list)
    allowed_addresses: list[str] = field(default_factory=list)
    username: str = ""
    priority: int = 1
    enabled: bool = True
    trunk_id: str = ""
    rule_id: str = ""
    note: str = ""
    updated_by: str = ""
    updated_at: str = ""

    def public(self, has_password: bool = False) -> dict:
        return {**asdict(self), "has_password": has_password}


def classify(error_text: str) -> str:
    """'unanswered' when the SIP status says the customer was busy, did not answer or declined; otherwise 'line' (a carrier, network or login problem)."""
    m = re.search(r"sip status[^0-9]{0,12}(\d{3})", error_text or "", re.I) or re.search(r"\b(408|480|486|487|600|603)\b", error_text or "")
    return "unanswered" if m and m.group(1) in UNANSWERED_CODES else "line"


# ---------- validation ----------
PHONE = re.compile(r"^\+?[0-9 ()-]{7,24}$")
HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(:\d{1,5})?$")
SOURCE = re.compile(r"^([0-9]{1,3}(\.[0-9]{1,3}){3}(/\d{1,2})?|[A-Za-z0-9.-]{1,253})$")


def _text(name: str, v, lo: int, hi: int) -> str:
    v = (v or "").strip() if isinstance(v, str) else ""
    if not lo <= len(v) <= hi:
        raise LineError(422, f"{name} must be {lo} to {hi} characters.")
    return v


def _list(name: str, items, rx, hi: int, what: str) -> list[str]:
    if not isinstance(items, list) or len(items) > 200:
        raise LineError(422, f"{name} must be a list.")
    out = []
    for x in items:
        x = str(x).strip()
        if not rx.match(x):
            raise LineError(422, f"“{x}” is not {what}.")
        out.append(x)
    return sorted(set(out), key=out.index)


def clean(data: dict, kind: str | None = None) -> dict:
    """Validated fields for a line; raises LineError(422) naming what is wrong."""
    kind = kind or data.get("kind")
    if kind not in ("inbound", "outbound"):
        raise LineError(422, "A line is either inbound or outbound.")
    out = {"kind": kind, "name": _text("The name", data.get("name"), 1, 60), "note": _text("The note", data.get("note", "") or "", 0, 300) if data.get("note") else ""}
    if kind == "outbound":
        cid = _text("The caller ID", data.get("caller_id"), 7, 24)
        if not PHONE.match(cid):
            raise LineError(422, "The caller ID must be a phone number such as +880 2 5555 0100.")
        out["caller_id"] = cid
        addr = _text("The carrier address", data.get("address"), 3, 260)
        if not HOST.match(addr):
            raise LineError(422, "The carrier address must be a host name or IP with an optional port, for example sip.carrier.com:5060.")
        out["address"] = addr
        out["numbers"] = _list("Extra numbers", data.get("numbers", []), PHONE, 24, "a phone number")
        out["username"] = _text("The carrier username", data.get("username", ""), 0, 120) if data.get("username") else ""
        try:
            p = int(data.get("priority", 1))
        except (TypeError, ValueError):
            raise LineError(422, "The priority must be a number from 1 to 9.") from None
        if not 1 <= p <= 9:
            raise LineError(422, "The priority must be a number from 1 to 9.")
        out["priority"], out["allowed_addresses"] = p, []
    else:
        nums = _list("Numbers", data.get("numbers", []), PHONE, 24, "a phone number")
        if not nums:
            raise LineError(422, "Add at least one number the carrier delivers to you.")
        out.update(numbers=nums, allowed_addresses=_list("Carrier addresses", data.get("allowed_addresses", []), SOURCE, 253, "an IP address, network or host name"), caller_id="", address="", username="", priority=1)
    return out


def e164(n: str) -> str:
    d = re.sub(r"\D", "", n)
    return ("+" + d) if d else ""


# ---------- stores ----------
class MemoryLineStore:
    def __init__(self) -> None:
        self._l: dict[int, dict] = {}
        self._next = 1
        self._att: list[dict] = []

    def _row(self, r: dict) -> Line:
        return Line(**{k: r[k] for k in Line.__dataclass_fields__})

    async def list(self) -> list[Line]:
        return [self._row(r) for r in sorted(self._l.values(), key=lambda r: (r["kind"], r["caller_id"], r["priority"], r["id"]))]

    async def get(self, lid: int) -> Line | None:
        return self._row(self._l[lid]) if lid in self._l else None

    async def create(self, fields: dict, actor: str) -> Line:
        r = {"id": self._next, "enabled": True, "trunk_id": "", "rule_id": "", "note": "", "updated_by": actor, "updated_at": datetime.now(timezone.utc).isoformat(), **fields}
        self._l[self._next] = r
        self._next += 1
        return self._row(r)

    async def update(self, lid: int, fields: dict, actor: str) -> Line | None:
        if lid not in self._l:
            return None
        self._l[lid].update(fields, updated_by=actor, updated_at=datetime.now(timezone.utc).isoformat())
        return self._row(self._l[lid])

    async def delete(self, lid: int) -> None:
        self._l.pop(lid, None)

    async def record_attempt(self, trunk_id: str, outcome: str, error: str, at: datetime) -> None:
        self._att.append({"trunk_id": trunk_id, "outcome": outcome, "error": error[:300], "at": at})

    async def attempts(self, since: datetime) -> list[dict]:
        return [a for a in self._att if a["at"] >= since]


class PgLineStore:
    def __init__(self, pool) -> None:
        self.pool = pool

    @staticmethod
    def _row(r) -> Line:
        return Line(r["id"], r["kind"], r["name"], r["caller_id"], r["address"], list(r["numbers"]), list(r["allowed_addresses"]), r["username"], r["priority"], r["enabled"],
                    r["trunk_id"], r["rule_id"], r["note"], r["updated_by"], r["updated_at"].isoformat())

    async def list(self) -> list[Line]:
        async with self.pool.guard() as con:
            return [self._row(r) for r in await con.fetch("SELECT * FROM phone_lines ORDER BY kind, caller_id, priority, id")]

    async def get(self, lid: int) -> Line | None:
        async with self.pool.guard() as con:
            r = await con.fetchrow("SELECT * FROM phone_lines WHERE id = $1", lid)
        return self._row(r) if r else None

    async def create(self, f: dict, actor: str) -> Line:
        async with self.pool.guard() as con:
            r = await con.fetchrow("""INSERT INTO phone_lines (kind, name, caller_id, address, numbers, allowed_addresses, username, priority, note, updated_by)
                                      VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) RETURNING *""", f["kind"], f["name"], f["caller_id"], f["address"], f["numbers"], f["allowed_addresses"], f["username"], f["priority"], f["note"], actor)
        return self._row(r)

    async def update(self, lid: int, f: dict, actor: str) -> Line | None:
        cols = [k for k in ("kind", "name", "caller_id", "address", "numbers", "allowed_addresses", "username", "priority", "note", "enabled", "trunk_id", "rule_id") if k in f]
        if cols:
            sets = ", ".join(f"{k} = ${i + 3}" for i, k in enumerate(cols))  # column names come from the fixed list above
            async with self.pool.guard() as con:
                await con.execute(f"UPDATE phone_lines SET {sets}, updated_by = $2, updated_at = now() WHERE id = $1", lid, actor, *[f[k] for k in cols])  # noqa: S608
        return await self.get(lid)

    async def delete(self, lid: int) -> None:
        async with self.pool.guard() as con:
            await con.execute("DELETE FROM phone_lines WHERE id = $1", lid)

    async def record_attempt(self, trunk_id: str, outcome: str, error: str, at: datetime) -> None:
        async with self.pool.guard() as con:
            await con.execute("INSERT INTO line_attempts (trunk_id, outcome, error, at) VALUES ($1, $2, $3, $4)", trunk_id, outcome, error[:300], at)
            await con.execute("DELETE FROM line_attempts WHERE at < now() - interval '14 days'")

    async def attempts(self, since: datetime) -> list[dict]:
        async with self.pool.guard() as con:
            return [dict(r) for r in await con.fetch("SELECT trunk_id, outcome, error, at FROM line_attempts WHERE at >= $1 ORDER BY at", since)]


class LineSecrets:
    """Carrier passwords, encrypted with the same master key as the Integrations keys. Never returned to the browser."""

    def __init__(self, appstore, box) -> None:
        self.store, self.box = appstore, box

    @staticmethod
    def name(lid: int) -> str:
        return f"SIPLINE_{lid}_PASS"

    async def put(self, lid: int, value: str, actor: str) -> None:
        await self.store.secret_put(self.name(lid), self.box.seal(value), actor)

    async def get(self, lid: int) -> str:
        enc = (await self.store.secrets()).get(self.name(lid))
        return (self.box.open(enc) or "") if enc else ""

    async def has(self, lid: int) -> bool:
        return self.name(lid) in await self.store.secrets()

    async def drop(self, lid: int) -> None:
        await self.store.secret_delete(self.name(lid))


# ---------- the service ----------
class LineService:
    def __init__(self, store, secrets: LineSecrets, lk_factory=None, clock=lambda: datetime.now(timezone.utc), configured=None) -> None:
        self.store, self.secrets, self.lk_factory, self.clock = store, secrets, lk_factory, clock
        self.configured = configured or (lambda: lk_factory is not None)  # asked each time: the LiveKit keys may be saved after the server started

    # -- reading
    async def public(self) -> list[dict]:
        lines = await self.store.list()
        since = self.clock() - timedelta(hours=24)
        att = await self.store.attempts(since)
        out = []
        for ln in lines:
            health = self._health(ln, att)
            out.append({**ln.public(await self.secrets.has(ln.id)), "applied": bool(ln.trunk_id) and (ln.kind == "outbound" or bool(ln.rule_id) or not ln.enabled), "health": health})
        return out

    def _health(self, ln: Line, attempts: list[dict]) -> dict:
        mine = [a for a in attempts if ln.trunk_id and a["trunk_id"] == ln.trunk_id]
        streak = 0
        recent = self.clock() - timedelta(minutes=30)
        for a in reversed(mine):
            if a["at"] < recent or a["outcome"] != "line":
                break
            streak += 1
        last = next((a for a in reversed(mine) if a["outcome"] == "line"), None)
        return {"attempts": len(mine), "answered": sum(1 for a in mine if a["outcome"] == "answered"), "unanswered": sum(1 for a in mine if a["outcome"] == "unanswered"),
                "line_errors": sum(1 for a in mine if a["outcome"] == "line"), "failing": streak >= FAIL_STREAK, "last_error": last["error"] if last else ""}

    async def trunk_state(self, yaml_trunks: dict | None = None) -> tuple[dict[str, list[str]], set[str]]:
        """(caller ID -> trunk ids to try in order, caller IDs whose every line is out of service). Console lines win over the config file for the same caller ID."""
        trunks: dict[str, list[tuple[int, str]]] = {}
        down: set[str] = set()
        seen: set[str] = set()
        for ln in await self.store.list():
            if ln.kind != "outbound" or not ln.trunk_id:
                continue
            seen.add(ln.caller_id)
            if ln.enabled:
                trunks.setdefault(ln.caller_id, []).append((ln.priority, ln.trunk_id))
            else:
                down.add(ln.caller_id)
        out = {cid: [t for _, t in sorted(v)] for cid, v in trunks.items()}
        down -= set(out)
        for cid, v in (yaml_trunks or {}).items():
            if cid not in seen and not str(v).startswith("ST_replace"):
                out[cid] = [v] if isinstance(v, str) else list(v)
        return out, down

    async def caller_ids(self) -> set[str]:
        return {ln.caller_id for ln in await self.store.list() if ln.kind == "outbound"}

    async def down_summary(self) -> list[dict]:
        """What the banner shows: lines out of service (and who covers for them) and lines that are failing right now."""
        lines, att = await self.store.list(), await self.store.attempts(self.clock() - timedelta(hours=1))
        out = []
        for ln in lines:
            h = self._health(ln, att)
            if ln.enabled and not h["failing"]:
                continue
            cover = [o.name for o in lines if o.kind == ln.kind and o.id != ln.id and o.enabled and (ln.kind == "inbound" or o.caller_id == ln.caller_id)]
            out.append({"id": ln.id, "name": ln.name, "kind": ln.kind, "caller_id": ln.caller_id, "state": "out_of_service" if not ln.enabled else "failing", "covered_by": cover})
        return out

    async def record_attempt(self, trunk_id: str, ok: bool, error: str = "") -> None:
        await self.store.record_attempt(trunk_id, "answered" if ok else classify(error), error, self.clock())

    # -- changing
    async def create(self, data: dict, actor: str, password: str | None = None) -> Line:
        f = clean(data)
        ln = await self.store.create(f, actor)
        if password:
            await self.secrets.put(ln.id, password, actor)
        return ln

    async def update(self, lid: int, data: dict, actor: str) -> Line:
        cur = await self.store.get(lid)
        if cur is None:
            raise LineError(404, "No such line.")
        merged = {**asdict(cur), **data}
        f = clean(merged, cur.kind)
        return await self.store.update(lid, f, actor)

    async def set_password(self, lid: int, password: str, actor: str) -> None:
        if await self.store.get(lid) is None:
            raise LineError(404, "No such line.")
        if len(password) > 200:
            raise LineError(422, "The password is too long.")
        if password:
            await self.secrets.put(lid, password, actor)
        else:
            await self.secrets.drop(lid)

    async def delete(self, lid: int, actor: str) -> list[str]:
        ln = await self.store.get(lid)
        if ln is None:
            raise LineError(404, "No such line.")
        notes = []
        if self.configured() and (ln.trunk_id or ln.rule_id):
            try:
                lk = self.lk_factory()
                try:
                    from livekit import api
                    if ln.rule_id:
                        await lk.sip.delete_sip_dispatch_rule(api.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=ln.rule_id))
                    if ln.trunk_id:
                        await lk.sip.delete_sip_trunk(api.DeleteSIPTrunkRequest(sip_trunk_id=ln.trunk_id))
                finally:
                    await lk.aclose()
                notes.append("Removed from LiveKit too.")
            except Exception as e:  # noqa: BLE001
                notes.append(f"Could not remove it from LiveKit ({type(e).__name__}); delete the trunk there by hand.")
        await self.store.delete(lid)
        await self.secrets.drop(lid)
        return notes

    async def set_service(self, lid: int, enabled: bool, actor: str) -> tuple[Line, str]:
        """Out of service / back in service. For an inbound line this also removes or restores the dispatch rule in LiveKit (when LiveKit is set up)."""
        ln = await self.store.get(lid)
        if ln is None:
            raise LineError(404, "No such line.")
        if ln.enabled == enabled:
            return ln, ""
        if ln.kind == "outbound":
            others = [o for o in await self.store.list() if o.kind == "outbound" and o.caller_id == ln.caller_id and o.id != lid and o.enabled and o.trunk_id]
            ln = await self.store.update(lid, {"enabled": enabled}, actor)
            if enabled:
                return ln, ""
            return ln, ("Outbound calls from " + ln.caller_id + " now use " + ", ".join(o.name for o in others) + ".") if others else ("No other line has the caller ID " + ln.caller_id + ": calls from it are refused until this one is back.")
        note = ""
        if self.configured():
            try:
                note = await self._sync_inbound_rule(ln, enabled)
            except Exception as e:  # noqa: BLE001
                raise LineError(502, f"LiveKit did not accept the change ({type(e).__name__}). The line is unchanged.") from None
        else:
            note = "LiveKit is not set up, so only the console's record changed."
        return await self.store.update(lid, {"enabled": enabled}, actor), note

    async def _sync_inbound_rule(self, ln: Line, enabled: bool) -> str:
        from livekit import api
        lk = self.lk_factory()
        try:
            if not enabled and ln.rule_id:
                await lk.sip.delete_sip_dispatch_rule(api.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=ln.rule_id))
                await self.store.update(ln.id, {"rule_id": ""}, ln.updated_by)
                return "The agent no longer answers on this line."
            if enabled and ln.trunk_id:
                res = await lk.sip.create_sip_dispatch_rule(api.CreateSIPDispatchRuleRequest(dispatch_rule=self._rule(ln)))
                await self.store.update(ln.id, {"rule_id": res.sip_dispatch_rule_id}, ln.updated_by)
                return "The agent answers on this line again."
        finally:
            await lk.aclose()
        return ""

    # -- LiveKit
    @staticmethod
    def _rule(ln: Line):
        from livekit import api
        return api.SIPDispatchRuleInfo(name=ln.name + "-dispatch", trunk_ids=[ln.trunk_id] if ln.trunk_id else [],
                                       rule=api.SIPDispatchRule(dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix="in-")),
                                       room_config=api.RoomConfiguration(agents=[api.RoomAgentDispatch(agent_name=AGENT_NAME)]))

    async def _trunk_info(self, ln: Line):
        from livekit import api
        pw = await self.secrets.get(ln.id)
        if ln.kind == "inbound":
            return api.SIPInboundTrunkInfo(name=ln.name, numbers=[e164(n) for n in ln.numbers], allowed_addresses=ln.allowed_addresses, auth_username=ln.username, auth_password=pw)
        nums = sorted({e164(ln.caller_id), *[e164(n) for n in ln.numbers]} - {""})
        return api.SIPOutboundTrunkInfo(name=ln.name, address=ln.address, numbers=nums, auth_username=ln.username, auth_password=pw)

    async def preview(self) -> list[dict]:
        """What Apply would do, without doing it. Passwords are never included."""
        out = []
        for ln in await self.store.list():
            what = "update" if ln.trunk_id else "create"
            out.append({"line_id": ln.id, "name": ln.name, "kind": ln.kind, "action": f"{what} the LiveKit {ln.kind} trunk",
                        "details": {"address": ln.address, "numbers": ln.numbers, "caller_id": ln.caller_id, "allowed_addresses": ln.allowed_addresses, "login": bool(ln.username), "password_saved": await self.secrets.has(ln.id)}})
            if ln.kind == "inbound":
                out.append({"line_id": ln.id, "name": ln.name, "kind": "inbound", "action": ("update" if ln.rule_id else "create") + " the rule that sends these calls to the agent" if ln.enabled else "remove the rule, so the agent stops answering on this line", "details": {}})
        return out

    async def apply(self, actor: str, allow_open_inbound: bool = False) -> list[dict]:
        if not self.configured():
            raise LineError(503, "LiveKit is not set up. Add its URL, key and secret on the Integrations page.")
        lines = await self.store.list()
        for ln in lines:
            if ln.kind == "inbound" and ln.enabled and not ln.allowed_addresses and not allow_open_inbound:
                raise LineError(409, f"“{ln.name}” has no carrier addresses, so any address could send calls to the agent. Add the carrier's addresses, or confirm that you accept calls from anywhere.")
        from livekit import api
        report = []
        lk = self.lk_factory()
        try:
            for ln in lines:
                try:
                    info = await self._trunk_info(ln)
                    created = False
                    if ln.trunk_id:
                        try:
                            await (lk.sip.update_sip_inbound_trunk if ln.kind == "inbound" else lk.sip.update_sip_outbound_trunk)(ln.trunk_id, info)
                        except Exception:  # noqa: BLE001 - gone from LiveKit: make a new one
                            created = True
                    else:
                        created = True
                    trunk_id = ln.trunk_id
                    if created:
                        res = await (lk.sip.create_sip_inbound_trunk(api.CreateSIPInboundTrunkRequest(trunk=info)) if ln.kind == "inbound" else lk.sip.create_sip_outbound_trunk(api.CreateSIPOutboundTrunkRequest(trunk=info)))
                        trunk_id = res.sip_trunk_id
                        await self.store.update(ln.id, {"trunk_id": trunk_id}, actor)
                        ln = await self.store.get(ln.id)
                    report.append({"line_id": ln.id, "name": ln.name, "ok": True, "message": ("Created" if created else "Updated") + f" the {ln.kind} trunk ({trunk_id})."})
                    if ln.kind == "inbound":
                        if ln.enabled:
                            if ln.rule_id:
                                try:
                                    await lk.sip.update_sip_dispatch_rule(ln.rule_id, self._rule(ln))
                                except Exception:  # noqa: BLE001
                                    res = await lk.sip.create_sip_dispatch_rule(api.CreateSIPDispatchRuleRequest(dispatch_rule=self._rule(ln)))
                                    await self.store.update(ln.id, {"rule_id": res.sip_dispatch_rule_id}, actor)
                            else:
                                res = await lk.sip.create_sip_dispatch_rule(api.CreateSIPDispatchRuleRequest(dispatch_rule=self._rule(ln)))
                                await self.store.update(ln.id, {"rule_id": res.sip_dispatch_rule_id}, actor)
                            report.append({"line_id": ln.id, "name": ln.name, "ok": True, "message": "The agent answers calls on this line."})
                        elif ln.rule_id:
                            await lk.sip.delete_sip_dispatch_rule(api.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=ln.rule_id))
                            await self.store.update(ln.id, {"rule_id": ""}, actor)
                            report.append({"line_id": ln.id, "name": ln.name, "ok": True, "message": "The line is out of service: its rule was removed."})
                except Exception as e:  # noqa: BLE001
                    report.append({"line_id": ln.id, "name": ln.name, "ok": False, "message": f"LiveKit refused this line ({type(e).__name__}): check the address, numbers and login."})
        finally:
            await lk.aclose()
        return report

    async def verify(self) -> list[dict]:
        """Compare what the console has with what LiveKit has."""
        if not self.configured():
            raise LineError(503, "LiveKit is not set up. Add its URL, key and secret on the Integrations page.")
        from livekit import api
        lk = self.lk_factory()
        try:
            inb = {t.sip_trunk_id for t in (await lk.sip.list_sip_inbound_trunk(api.ListSIPInboundTrunkRequest())).items}
            outb = {t.sip_trunk_id for t in (await lk.sip.list_sip_outbound_trunk(api.ListSIPOutboundTrunkRequest())).items}
            rules = {r.sip_dispatch_rule_id for r in (await lk.sip.list_sip_dispatch_rule(api.ListSIPDispatchRuleRequest())).items}
        finally:
            await lk.aclose()
        out = []
        for ln in await self.store.list():
            known = inb if ln.kind == "inbound" else outb
            if not ln.trunk_id:
                msg, ok = "Not applied to LiveKit yet.", False
            elif ln.trunk_id not in known:
                msg, ok = "LiveKit does not have this trunk. Apply to LiveKit to create it again.", False
            elif ln.kind == "inbound" and ln.enabled and ln.rule_id not in rules:
                msg, ok = "The trunk exists but the rule that sends calls to the agent is missing. Apply to LiveKit.", False
            else:
                msg, ok = "Present in LiveKit.", True
            out.append({"line_id": ln.id, "name": ln.name, "ok": ok, "message": msg})
        return out

