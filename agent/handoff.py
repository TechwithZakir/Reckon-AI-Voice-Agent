"""Transfer the caller to a person with a SIP transfer (REFER) through LiveKit. Not run against a live server or carrier.

Config: `handoff: {transfer_to: "tel:+8802555500200"}` (a SIP URI or tel: URI that rings your human queue).
"""
from __future__ import annotations

from typing import Awaitable, Callable


def build_transfer(lk_api, room_name: str, participant_identity: str, to: str | None) -> Callable[[], Awaitable[None]] | None:
    """lk_api is the job context's LiveKitAPI. Returns None when no transfer number is configured (calls then end with a callback promise)."""
    if not to:
        return None

    async def transfer() -> None:
        from livekit import api
        await lk_api.sip.transfer_sip_participant(api.TransferSIPParticipantRequest(
            room_name=room_name, participant_identity=participant_identity, transfer_to=to, play_dialtone=False))
    return transfer
