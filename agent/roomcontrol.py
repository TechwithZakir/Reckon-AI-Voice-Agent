"""What the console can do to a call that is going on: listen in, take over from the agent, hand back, and send the agent a private note.

All of it goes through LiveKit. A short-lived token lets a person join the call's room (listening only, or speaking); a small data message on the topic "control"
tells the agent in that room to pause, resume, or read a note (the handler is in agent/main.py). The settings come from LIVEKIT_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET,
read at the moment of use, so keys saved on the Integrations page work without a restart. Names were checked against livekit-api 1.2; no live server has been tried.
"""
from __future__ import annotations

import json
import os
from datetime import timedelta


class NotConfigured(Exception):
    pass


class RoomControl:
    def __init__(self, environ=None) -> None:
        self.env = os.environ if environ is None else environ

    def _settings(self) -> tuple[str, str, str]:
        url, key, secret = (self.env.get(k, "") for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"))
        if not (url and key and secret):
            raise NotConfigured("LiveKit is not set up. Add its URL, key and secret on the Integrations page.")
        return url, key, secret

    def configured(self) -> bool:
        try:
            self._settings()
            return True
        except NotConfigured:
            return False

    async def send(self, room: str, payload: dict) -> None:
        from livekit import api
        url, key, secret = self._settings()
        lk = api.LiveKitAPI(url, key, secret)
        try:
            await lk.room.send_data(api.SendDataRequest(room=room, data=json.dumps(payload).encode(), topic="control", kind=api.DataPacket.Kind.RELIABLE))
        finally:
            await lk.aclose()

    def token(self, room: str, identity: str, name: str, *, speak: bool) -> dict:
        """Listening is silent and hidden from the other side; speaking publishes the person's microphone."""
        from livekit import api
        url, key, secret = self._settings()
        t = (api.AccessToken(key, secret).with_identity(identity[:60]).with_name(name).with_ttl(timedelta(minutes=30))
             .with_grants(api.VideoGrants(room_join=True, room=room, can_publish=speak, can_subscribe=True, hidden=not speak)))
        return {"url": url, "token": t.to_jwt()}
