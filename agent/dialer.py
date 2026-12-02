"""Outbound dialer behind the console's Dialer page and agent dock.

Two modes: "ai" (Anika calls the customer) and "human" (an operator calls with the AI copilot). Policy checks run
before any call is placed. The telephony backend is pluggable: LiveKitBackend (untested against a live server) or FakeBackend.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from typing import Protocol
from zoneinfo import ZoneInfo

from . import metrics
from .dialer_store import ACTIVE, AlreadyActive, CallStore, MemoryCallStore, OutboundCall  # noqa: F401  (OutboundCall is re-exported)
from .crm.base import CallRecord, CrmAdapter, CrmAmbiguous, CrmError, normalize_phone

log = logging.getLogger("dialer")


class DialRefused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


DISPOSITIONS = ("Resolved", "Callback", "No answer", "Wrong number")


@dataclass
class DialPolicy:
    tz: str = "Asia/Dhaka"
    window: tuple[time, time] = (time(9, 0), time(21, 0))  # confirm lawful calling hours with counsel and the carrier
    dnc: set[str] = field(default_factory=set)  # normalized numbers that must never be called
    max_per_hour: int = 60
    allowed_from: set[str] = field(default_factory=set)  # configured caller IDs only; empty = no restriction (dev)

    def check(self, to: str, from_number: str, now: datetime, placed_last_hour: int) -> None:
        if len(re.sub(r"\D", "", to)) < 10:
            raise DialRefused("invalid_number")
        if to in self.dnc:
            raise DialRefused("do_not_call")
        if self.allowed_from and from_number not in self.allowed_from:
            raise DialRefused("unknown_caller_id")
        local = now.astimezone(ZoneInfo(self.tz)).time()
        if not (self.window[0] <= local <= self.window[1]):
            raise DialRefused("outside_calling_hours")
        if placed_last_hour >= self.max_per_hour:
            raise DialRefused("rate_limited")


class TelephonyBackend(Protocol):
    async def start(self, call: OutboundCall, metadata: dict) -> None: ...
    async def hangup(self, call: OutboundCall) -> None: ...
    async def control(self, call: OutboundCall, cmd: str, value: bool | str) -> None: ...


class FakeBackend:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, object]] = []

    async def start(self, call, metadata): self.events.append(("start", call.id, metadata))
    async def hangup(self, call): self.events.append(("hangup", call.id, None))
    async def control(self, call, cmd, value): self.events.append((cmd, call.id, value))


class LazyLiveKitBackend:
    """LiveKit, using whatever LIVEKIT_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET hold right now (the environment or the Integrations page). Without them a call is
    refused with "livekit_not_configured" instead of pretending to ring. Changing the settings takes effect on the next call."""

    def __init__(self, trunks, agent_name: str = "voice-agent", on_attempt=None) -> None:
        self.trunks, self.agent_name, self.on_attempt = trunks, agent_name, on_attempt  # trunks: a dict, or an async function giving (caller ID -> trunk ids, caller IDs out of service)
        self._b: LiveKitBackend | None = None
        self._sig: tuple | None = None
        self._cb: tuple | None = None

    def bind(self, on_answered, on_failed) -> None:
        self._cb = (on_answered, on_failed)
        if self._b:
            self._b.bind(on_answered, on_failed)

    def _backend(self) -> LiveKitBackend | None:
        sig = tuple(os.environ.get(k, "") for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"))
        if not all(sig):
            return None
        if sig != self._sig:
            self._sig, self._b = sig, LiveKitBackend(*sig, {}, self.agent_name, self.on_attempt)
            if self._cb:
                self._b.bind(*self._cb)
        return self._b

    async def start(self, call, metadata) -> None:
        b = self._backend()
        if b is None:
            raise DialRefused("livekit_not_configured")
        if callable(self.trunks):
            trunks, down = await self.trunks()
        else:
            trunks, down = self.trunks, set()
        if call.from_number in down and call.from_number not in trunks:
            raise DialRefused("line_out_of_service")  # every line for this caller ID is out of service: say so, do not pretend to dial
        b.trunks = {k: ([v] if isinstance(v, str) else list(v)) for k, v in trunks.items()}
        await b.start(call, metadata)

    async def hangup(self, call) -> None:
        if (b := self._backend()):
            await b.hangup(call)

    async def control(self, call, cmd, value) -> None:
        if (b := self._backend()):
            await b.control(call, cmd, value)


class LiveKitBackend:
    """Places the PSTN leg with LiveKit SIP and dispatches the agent into the room. Names checked against livekit-api 1.2 and
    2.0 and livekit-agents 1.9 (request fields and service methods exist); never run against a live LiveKit server or carrier.

    The call is dialed in a background task with wait_until_answered, so start() returns at once and the dialer learns the
    outcome through bind(): on_answered(call_id) when the callee picks up, on_failed(call_id) when every trunk fails.
    `trunks` maps a caller ID to one trunk id, or to a list tried in order (local carrier first, then the failover).
    """

    def __init__(self, url: str, api_key: str, api_secret: str, trunks: dict[str, str | list[str]], agent_name: str = "voice-agent",
                 ringing_timeout_s: int = 40, on_attempt=None) -> None:
        self.url, self.key, self.secret, self.agent_name = url, api_key, api_secret, agent_name
        self.on_attempt = on_attempt  # async (trunk_id, ok, error_text): every dial attempt, so a failing line can be seen
        self.trunks = {k: ([v] if isinstance(v, str) else list(v)) for k, v in trunks.items()}
        self.ringing_timeout_s = ringing_timeout_s
        self.on_answered = self.on_failed = lambda call_id: None
        self._tasks: set[asyncio.Task] = set()

    def bind(self, on_answered, on_failed) -> None:
        self.on_answered, self.on_failed = on_answered, on_failed

    async def start(self, call: OutboundCall, metadata: dict) -> None:
        from livekit import api
        trunks = self.trunks.get(call.from_number)
        if not trunks:
            raise DialRefused("no_trunk_for_caller_id")
        if call.mode == "ai":
            lk = api.LiveKitAPI(self.url, self.key, self.secret)
            try:
                await lk.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(
                    agent_name=self.agent_name, room=call.room, metadata=json.dumps(metadata)))
            finally:
                await lk.aclose()
        task = asyncio.create_task(self._dial(call, trunks))
        self._tasks.add(task)  # keep a reference so the task is not collected mid-call
        task.add_done_callback(self._tasks.discard)

    async def _attempt(self, trunk: str, ok: bool, error: str) -> None:
        if self.on_attempt:
            try:
                await self.on_attempt(trunk, ok, error)
            except Exception:  # noqa: BLE001 - keeping statistics must never disturb a call
                log.warning("could not record the dial attempt on trunk %s", trunk)

    @staticmethod
    async def _notify(cb, call_id: str) -> None:
        try:
            r = cb(call_id)
            if inspect.isawaitable(r):
                await r
        except KeyError:  # the console already forgot this call
            pass

    async def _dial(self, call: OutboundCall, trunks: list[str]) -> None:
        from google.protobuf.duration_pb2 import Duration
        from livekit import api
        lk = api.LiveKitAPI(self.url, self.key, self.secret)
        try:
            for trunk in trunks:
                try:
                    await lk.sip.create_sip_participant(api.CreateSIPParticipantRequest(
                        sip_trunk_id=trunk, sip_call_to=call.to, room_name=call.room, participant_identity=f"callee-{call.id}",
                        participant_name="Customer", play_dialtone=False, wait_until_answered=True,
                        ringing_timeout=Duration(seconds=self.ringing_timeout_s)))
                except Exception as e:  # noqa: BLE001 - busy, no answer, carrier error: try the next trunk
                    log.warning("dial %s via trunk %s failed (%s)", call.id, trunk, type(e).__name__)
                    await self._attempt(trunk, False, str(e))
                    continue
                await self._attempt(trunk, True, "")
                await self._notify(self.on_answered, call.id)
                return
            await self._notify(self.on_failed, call.id)
        except Exception:  # noqa: BLE001
            log.exception("dial task for %s crashed", call.id)
            await self._notify(self.on_failed, call.id)
        finally:
            await lk.aclose()

    async def hangup(self, call: OutboundCall) -> None:
        from livekit import api
        lk = api.LiveKitAPI(self.url, self.key, self.secret)
        try:
            await lk.room.delete_room(api.DeleteRoomRequest(room=call.room))
        finally:
            await lk.aclose()

    async def control(self, call: OutboundCall, cmd: str, value: bool | str) -> None:
        """Control channel to the agent worker (data topic 'control'): pause_agent, resume_agent, hold."""
        from livekit import api
        lk = api.LiveKitAPI(self.url, self.key, self.secret)
        try:
            await lk.room.send_data(api.SendDataRequest(room=call.room, data=json.dumps({"cmd": cmd, "value": value}).encode(), topic="control"))
        finally:
            await lk.aclose()


class Dialer:
    def __init__(self, crm: CrmAdapter, backend: TelephonyBackend, policy: DialPolicy | None = None, clock=None, store: CallStore | None = None) -> None:
        self.crm, self.backend, self.policy = crm, backend, policy or DialPolicy()
        self.store: CallStore = store or MemoryCallStore()  # PgCallStore when several API processes share the calls
        self.audit: list[tuple[str, str, str]] = []
        self.ai_blocked = None  # async () -> bool; set by the API: True while the kill switch is on
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        if hasattr(backend, "bind"):  # real telephony reports answered / failed calls back to us
            backend.bind(self.mark_connected, self.mark_remote_hangup)

    def _log(self, actor: str, what: str, call_id: str) -> None:
        self.audit.append((self._clock().isoformat(), actor, f"{what} {call_id}"))

    async def start(self, to: str, from_number: str, mode: str, actor: str) -> OutboundCall:
        if mode not in ("ai", "human"):
            raise DialRefused("bad_mode")
        if mode == "ai" and self.ai_blocked and await self.ai_blocked():
            raise DialRefused("kill_switch_on")  # every call goes to a person while the switch is on
        to = normalize_phone(to)
        now = self._clock()
        await self.store.expire_stale(now)  # a call whose hang-up signal was lost must not block its number forever
        self.policy.check(to, from_number, now, await self.store.count_since(now - timedelta(hours=1)))
        try:
            cust = await self.crm.find_customer_by_phone(to)
        except CrmAmbiguous:
            cust = None  # never guess between two customers
        except CrmError:
            cust = None  # CRM down: call can still happen, but without account details
        call = OutboundCall(id=f"out-{uuid.uuid4().hex[:12]}", to=to, from_number=from_number, mode=mode,
                            customer_id=cust.id if cust else None, started_at=now, actor=actor)
        call.room = call.id
        meta = {"direction": "outbound", "to": to, "customer_id": call.customer_id, "restricted": cust is None,
                "first_name": (cust.name.split()[0] if cust and cust.name else None), "call_id": call.id}
        try:
            await self.store.create(call)  # first, so a fast answer or failure from the backend always finds the call; refuses a number already being called
        except AlreadyActive:
            raise DialRefused("already_calling_this_number") from None
        try:
            await self.backend.start(call, meta)
        except Exception:
            await self.store.remove(call.id)  # nothing was dialed: leave no trace, and do not count it against the hourly limit
            raise
        self._log(actor, f"start:{mode}", call.id)
        metrics.dial_total("placed")
        return call

    async def get(self, call_id: str) -> OutboundCall:
        return await self.store.get(call_id)  # KeyError when unknown

    async def exists(self, call_id: str) -> bool:
        return await self.store.exists(call_id)

    async def mark_connected(self, call_id: str) -> OutboundCall:
        """The callee answered (the telephony backend calls this)."""
        c = await self.store.update(call_id, ("dialing",), state="connected", connected_at=self._clock())
        if c:
            metrics.dial_total("answered")
            return c
        return await self.store.get(call_id)

    async def _finish(self, c: OutboundCall) -> OutboundCall | None:
        """Move a dialing or connected call to wrap-up (it was answered) or ended (it never was). None if someone else already did."""
        if c.connected_at:
            return await self.store.update(c.id, ACTIVE, state="wrap", ended_at=self._clock())
        return await self.store.update(c.id, ACTIVE, state="ended", ended_at=self._clock(), disposition="No answer")

    async def mark_remote_hangup(self, call_id: str) -> OutboundCall:
        """The other side hung up, the dial failed, or the room closed. Same end state as our own hangup, without telling the backend."""
        c = await self.store.get(call_id)
        if c.state in ACTIVE:
            done = await self._finish(c)
            if done:
                if done.state == "ended":
                    metrics.dial_total("not_answered")
                self._log("livekit", "remote_hangup", c.id)
                return done
        return await self.store.get(call_id)

    async def hangup(self, call_id: str, actor: str) -> OutboundCall:
        c = await self.store.get(call_id)
        if c.state in ACTIVE:
            await self.backend.hangup(c)
            done = await self._finish(c)
            if done:
                self._log(actor, "hangup", c.id)
                return done
        return await self.store.get(call_id)

    async def hold(self, call_id: str, on: bool, actor: str) -> OutboundCall:
        c = await self.store.get(call_id)
        if c.state != "connected":
            raise DialRefused("not_connected")
        await self.backend.control(c, "hold", on)
        c = await self.store.update(call_id, ("connected",), held=on) or await self.store.get(call_id)
        self._log(actor, f"hold:{on}", c.id)
        return c

    async def set_mode(self, call_id: str, mode: str, actor: str) -> OutboundCall:
        """ai -> human is a takeover (agent pauses); human -> ai hands the caller back to Anika."""
        c = await self.store.get(call_id)
        if c.state != "connected" or mode not in ("ai", "human"):
            raise DialRefused("not_connected")
        if mode != c.mode:
            await self.backend.control(c, "pause_agent" if mode == "human" else "resume_agent", True)
            c = await self.store.update(call_id, ("connected",), mode=mode) or await self.store.get(call_id)
            self._log(actor, f"mode:{mode}", c.id)
        return c

    async def wrapup(self, call_id: str, disposition: str, note: str, summary: str, actor: str) -> OutboundCall:
        """Save the human-approved wrap-up to the CRM. Idempotent on the call id, also when two people press Save at once."""
        c = await self.store.get(call_id)
        if c.state == "ended" and c.connected_at and c.disposition in DISPOSITIONS:
            if (c.disposition, c.note) == (disposition, note):
                return c  # the same Save again (a double press, a retry): already done
            raise DialRefused("already_saved")  # a different second Save would be silently ignored, so say so
        if c.state != "wrap":
            raise DialRefused("not_in_wrapup")
        if disposition not in DISPOSITIONS:
            raise DialRefused("bad_disposition")
        end = c.ended_at or self._clock()
        await self.crm.log_call(CallRecord(
            call_id=c.id, started_at=c.started_at, duration_s=int((end - (c.connected_at or c.started_at)).total_seconds()),
            caller_phone=c.to, customer_id=c.customer_id, language="bn", outcome=disposition.lower().replace(" ", "_"),
            summary=(summary + ("\n" + note if note else ""))[:4000], direction="outbound"))
        done = await self.store.update(call_id, ("wrap",), state="ended", disposition=disposition, note=note)
        if done:
            self._log(actor, "wrapup", c.id)
        return done or await self.store.get(call_id)

    async def recent(self, limit: int = 5) -> list[dict]:
        return [c.public() for c in await self.store.recent(limit)]
