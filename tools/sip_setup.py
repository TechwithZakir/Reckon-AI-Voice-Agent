"""Create the LiveKit SIP inbound trunk, dispatch rule and outbound trunks from the tenant config's `sip:` block.

    python -m tools.sip_setup                 # dry run: print what would be created, change nothing
    python -m tools.sip_setup --apply         # create them (needs LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET)

Carrier passwords come from the environment (`<auth_env>_USER`, `<auth_env>_PASS`), never from the YAML. After --apply, copy the
printed outbound trunk ids into `dialer.trunks` (caller ID -> trunk id, or a list for failover, local carrier first).
Written against livekit-api 1.2 and 2.0 request types; never run against a live server or carrier.
"""
from __future__ import annotations

import argparse
import asyncio
import os
from typing import Any

from google.protobuf.json_format import MessageToDict
from livekit import api

from agent.config import load_config

AGENT_NAME = "voice-agent"


def build_requests(sip: dict[str, Any], env: dict[str, str] | None = None) -> list[tuple[str, str, Any]]:
    """[(label, service method, request)] in the order they must be created. Pure: touches no network."""
    env = os.environ if env is None else env
    out: list[tuple[str, str, Any]] = []
    inb = sip.get("inbound")
    if inb:
        out.append(("inbound trunk", "create_sip_inbound_trunk", api.CreateSIPInboundTrunkRequest(trunk=api.SIPInboundTrunkInfo(
            name=inb["name"], numbers=inb.get("numbers", []), allowed_addresses=inb.get("allowed_addresses", [])))))
        out.append(("dispatch rule", "create_sip_dispatch_rule", api.CreateSIPDispatchRuleRequest(dispatch_rule=api.SIPDispatchRuleInfo(
            name=inb["name"] + "-dispatch",
            rule=api.SIPDispatchRule(dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix=inb.get("room_prefix", "in-"))),
            room_config=api.RoomConfiguration(agents=[api.RoomAgentDispatch(agent_name=AGENT_NAME)])))))
    for t in sip.get("outbound", []):
        prefix = t.get("auth_env")
        user, pw = (env.get(f"{prefix}_USER", ""), env.get(f"{prefix}_PASS", "")) if prefix else ("", "")
        out.append((f"outbound trunk {t['name']} (caller ID {t['caller_id']})", "create_sip_outbound_trunk", api.CreateSIPOutboundTrunkRequest(
            trunk=api.SIPOutboundTrunkInfo(name=t["name"], address=t["address"], numbers=t.get("numbers", []), auth_username=user, auth_password=pw))))
    return out


def describe(req: Any) -> dict:
    d = MessageToDict(req, preserving_proto_field_name=True)
    for k in ("auth_password",):
        d.get("trunk", {}).pop(k, None)  # never print the carrier password
    return d


async def apply(requests: list[tuple[str, str, Any]]) -> None:
    lk = api.LiveKitAPI(os.environ["LIVEKIT_URL"], os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
    try:
        for label, method, req in requests:
            res = await getattr(lk.sip, method)(req)
            print(f"created {label}: {getattr(res, 'sip_trunk_id', '') or getattr(res, 'sip_dispatch_rule_id', '')}")
    finally:
        await lk.aclose()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.environ.get("TENANT_CONFIG", "config/demo-co.yaml"))
    ap.add_argument("--apply", action="store_true", help="create the trunks and rule (default: print only)")
    ap.add_argument("--allow-open-inbound", action="store_true", help="allow --apply when inbound.allowed_addresses is empty (accepts calls from any address)")
    args = ap.parse_args()
    sip = load_config(args.config).get("sip") or {}
    reqs = build_requests(sip)
    if not reqs:
        raise SystemExit("no `sip:` block in the config")
    for label, method, req in reqs:
        print(f"-- {label}: {method}\n{describe(req)}")
    if args.apply:
        if sip.get("inbound") and not sip["inbound"].get("allowed_addresses") and not args.allow_open_inbound:
            raise SystemExit("inbound.allowed_addresses is empty, so any address could send calls to the agent. Fill it in, or pass --allow-open-inbound for a test.")
        asyncio.run(apply(reqs))
    else:
        print("\nDry run. Nothing was created. Add --apply to create these.")


if __name__ == "__main__":
    main()
