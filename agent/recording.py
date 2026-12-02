"""Call recordings: where the audio is kept, how the console plays it, and when it is deleted.

LiveKit Egress writes each call's audio (an Ogg file, audio only) straight to a bucket on S3-compatible storage that you own (AWS S3, Cloudflare R2, MinIO,
DigitalOcean Spaces, ...). This module holds the bucket settings, makes short-lived signed links so a QA reviewer's browser can play a recording without the
bucket being public, deletes recordings past `retention.audio_days`, and tests the settings. Requests are signed with AWS Signature V4 using the standard library
(no new dependency); the signing is checked against Amazon's published test vector in tests/unit/test_recording.py.

Storage is chosen with RECORDING_STORAGE: `s3` (default; any S3-compatible storage, including Google Cloud Storage through its S3 interoperability endpoint)
or `local` (a folder on the server, RECORDING_LOCAL_DIR; LiveKit Egress must write to the same folder, for example a shared volume).

S3 settings: RECORDING_S3_BUCKET, RECORDING_S3_REGION, RECORDING_S3_ACCESS_KEY, RECORDING_S3_SECRET and, for non-AWS storage, RECORDING_S3_ENDPOINT
(for example https://<account>.r2.cloudflarestorage.com). Enter them on the Integrations page. Recording itself is switched on in Agent settings.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
import uuid
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

PRESIGN_SECONDS = 900  # a playback link works for 15 minutes


@dataclass(frozen=True)
class S3Config:
    bucket: str
    region: str
    access_key: str
    secret: str
    endpoint: str = ""  # empty: AWS S3

    @classmethod
    def from_env(cls, env=None) -> "S3Config | None":
        env = os.environ if env is None else env
        vals = [env.get(k, "") for k in ("RECORDING_S3_BUCKET", "RECORDING_S3_REGION", "RECORDING_S3_ACCESS_KEY", "RECORDING_S3_SECRET")]
        if not all(vals):
            return None
        return cls(*vals, endpoint=env.get("RECORDING_S3_ENDPOINT", "").rstrip("/"))

    @property
    def path_style(self) -> bool:
        return bool(self.endpoint)  # custom endpoints use https://endpoint/bucket/key; AWS uses https://bucket.s3.region.amazonaws.com/key

    def location(self, key: str) -> tuple[str, str, str]:
        """(host, canonical path, base url) for an object key."""
        k = quote(key, safe="/-_.~")
        if self.path_style:
            endpoint = self.endpoint.rstrip("/")
            host = endpoint.split("://", 1)[-1]
            scheme = endpoint.split("://", 1)[0] if "://" in endpoint else "https"
            return host, f"/{self.bucket}/{k}", f"{scheme}://{host}"
        host = f"{self.bucket}.s3.amazonaws.com" if self.region == "us-east-1" else f"{self.bucket}.s3.{self.region}.amazonaws.com"
        return host, f"/{k}", f"https://{host}"


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def _signing_key(secret: str, date: str, region: str) -> bytes:
    return _hmac(_hmac(_hmac(_hmac(("AWS4" + secret).encode(), date), region), "s3"), "aws4_request")


def _stamp(now: datetime) -> tuple[str, str]:
    now = now.astimezone(timezone.utc)
    return now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")


def presign_get(cfg: S3Config, key: str, *, expires: int = PRESIGN_SECONDS, now: datetime | None = None) -> str:
    """A link that lets whoever holds it read this one object, for `expires` seconds."""
    amz, date = _stamp(now or datetime.now(timezone.utc))
    host, path, base = cfg.location(key)
    scope = f"{date}/{cfg.region}/s3/aws4_request"
    params = {"X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": f"{cfg.access_key}/{scope}", "X-Amz-Date": amz, "X-Amz-Expires": str(expires), "X-Amz-SignedHeaders": "host"}
    query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(params.items()))
    canonical = "\n".join(["GET", path, query, f"host:{host}\n", "host", "UNSIGNED-PAYLOAD"])
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    sig = hmac.new(_signing_key(cfg.secret, date, cfg.region), to_sign.encode(), hashlib.sha256).hexdigest()
    return f"{base}{path}?{query}&X-Amz-Signature={sig}"


def signed_headers(cfg: S3Config, method: str, key: str, body: bytes = b"", *, now: datetime | None = None) -> tuple[str, dict]:
    """(url, headers) for a request whose Authorization header carries the signature (used for PUT and DELETE)."""
    amz, date = _stamp(now or datetime.now(timezone.utc))
    host, path, base = cfg.location(key)
    payload = hashlib.sha256(body).hexdigest()
    scope = f"{date}/{cfg.region}/s3/aws4_request"
    canonical = "\n".join([method, path, "", f"host:{host}\nx-amz-content-sha256:{payload}\nx-amz-date:{amz}\n", "host;x-amz-content-sha256;x-amz-date", payload])
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    sig = hmac.new(_signing_key(cfg.secret, date, cfg.region), to_sign.encode(), hashlib.sha256).hexdigest()
    auth = f"AWS4-HMAC-SHA256 Credential={cfg.access_key}/{scope}, SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature={sig}"
    return f"{base}{path}", {"Authorization": auth, "x-amz-date": amz, "x-amz-content-sha256": payload, "Host": host}


class RecordingStore:
    kind = "s3"

    def __init__(self, cfg: S3Config, client: httpx.AsyncClient | None = None, clock=lambda: datetime.now(timezone.utc)) -> None:
        self.cfg, self._client, self.clock = cfg, client or httpx.AsyncClient(timeout=15), clock

    async def put(self, key: str, data: bytes) -> None:
        url, h = signed_headers(self.cfg, "PUT", key, data, now=self.clock())
        r = await self._client.put(url, content=data, headers=h)
        r.raise_for_status()

    async def delete(self, key: str) -> None:
        url, h = signed_headers(self.cfg, "DELETE", key, now=self.clock())
        r = await self._client.delete(url, headers=h)
        if r.status_code not in (200, 204, 404):
            r.raise_for_status()

    async def exists(self, key: str) -> bool:
        url, h = signed_headers(self.cfg, "HEAD", key, now=self.clock())
        return (await self._client.head(url, headers=h)).status_code == 200

    def link(self, key: str) -> str:
        return presign_get(self.cfg, key, now=self.clock())

    async def check(self) -> tuple[bool, str]:
        """Write a tiny object, read it back through a signed link, delete it: proves the bucket, region and keys all work."""
        key = f"connection-test/{uuid.uuid4().hex}.txt"
        try:
            await self.put(key, b"voice agent connection test")
            ok = (await self._client.get(self.link(key))).status_code == 200
            await self.delete(key)
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            return False, ("The storage refused these keys (" + str(code) + "). Check the access key, secret and that the bucket allows this key to write." if code in (401, 403) else f"The storage answered {code}. Check the bucket name, region and endpoint.")
        except httpx.HTTPError as e:
            return False, f"Could not reach the storage ({type(e).__name__}). Check the endpoint."
        return (True, "The storage accepted a test file, a signed link read it back, and it was deleted again.") if ok else (False, "The test file was written but could not be read back through a signed link.")


LOCAL_LINK = "/api/recordings/file"


class LocalStore:
    """Recordings kept in a folder on the server. LiveKit Egress writes into the folder (it must see the same path, for example a shared volume); the
    console plays them through a short-lived signed link served by the API itself, so the folder is never exposed."""
    kind = "local"

    def __init__(self, directory: str, secret: bytes = b"", clock=time.time) -> None:
        self.root, self.secret, self.clock = Path(directory), secret, clock

    def path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError("that recording name points outside the folder")
        return p

    async def put(self, key: str, data: bytes) -> None:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    async def delete(self, key: str) -> None:
        self.path(key).unlink(missing_ok=True)

    async def exists(self, key: str) -> bool:
        return self.path(key).is_file()

    def _sig(self, body: str) -> str:
        return hmac.new(self.secret, body.encode(), hashlib.sha256).hexdigest()[:40]

    def link(self, key: str) -> str:
        if not self.secret:
            raise RuntimeError("this store cannot make links: it has no signing secret")
        body = base64.urlsafe_b64encode(f"{key}|{int(self.clock()) + PRESIGN_SECONDS}".encode()).decode().rstrip("=")
        return f"{LOCAL_LINK}?t={body}.{self._sig(body)}"

    def open_link(self, token: str) -> Path | None:
        """The file a link names, or None when the link is forged, expired or points at nothing."""
        try:
            body, sig = token.rsplit(".", 1)
            if not self.secret or not hmac.compare_digest(sig, self._sig(body)):
                return None
            key, exp = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode().rsplit("|", 1)
            p = self.path(key)
            return p if int(exp) >= self.clock() and p.is_file() else None
        except (ValueError, UnicodeDecodeError):
            return None

    async def check(self) -> tuple[bool, str]:
        key = f"connection-test/{uuid.uuid4().hex}.txt"
        try:
            await self.put(key, b"voice agent connection test")
            ok = (await self.exists(key)) and self.path(key).read_bytes() == b"voice agent connection test"
            await self.delete(key)
        except OSError as e:
            return False, f"The folder is not writable ({type(e).__name__}). Check that it exists and this server may write to it."
        return (True, "A test file was written to the folder, read back and deleted. LiveKit Egress must be able to write to the same folder.") if ok else (False, "The test file could not be read back.")


def build_store(env=None, *, secret: bytes = b"", client: httpx.AsyncClient | None = None):
    """The storage chosen by RECORDING_STORAGE, or None while its settings are incomplete."""
    env = os.environ if env is None else env
    if (env.get("RECORDING_STORAGE") or "s3").lower() == "local":
        d = env.get("RECORDING_LOCAL_DIR", "").strip()
        return LocalStore(d, secret) if d else None
    cfg = S3Config.from_env(env)
    return RecordingStore(cfg, client) if cfg else None


def recording_key(call_id: str) -> str:
    return f"recordings/{call_id}.ogg"


async def start_egress(lk, room: str, call_id: str, cfg) -> str:
    """Ask LiveKit Egress to record the room's audio (mixed, audio only, Ogg) into the chosen storage. Returns the egress id. `lk` is a livekit.api.LiveKitAPI.
    `cfg` is an S3Config, a RecordingStore or a LocalStore."""
    from livekit import api
    cfg = getattr(cfg, "cfg", cfg)  # a RecordingStore holds its S3Config
    if isinstance(cfg, LocalStore):
        out = api.EncodedFileOutput(file_type=api.EncodedFileType.OGG, filepath=str(cfg.root / recording_key(call_id)))  # no upload target: Egress writes to its own disk
    else:
        out = api.EncodedFileOutput(file_type=api.EncodedFileType.OGG, filepath=recording_key(call_id),
                                    s3=api.S3Upload(access_key=cfg.access_key, secret=cfg.secret, region=cfg.region, endpoint=cfg.endpoint, bucket=cfg.bucket, force_path_style=cfg.path_style))
    req = api.RoomCompositeEgressRequest(room_name=room, audio_only=True, file_outputs=[out])
    info = await lk.egress.start_room_composite_egress(req)
    return info.egress_id


async def note_recording(pool, call_id: str, egress_id: str) -> None:
    async with pool.guard() as con:
        await con.execute("INSERT INTO call_recordings (call_id, object_key, egress_id) VALUES ($1, $2, $3) ON CONFLICT (call_id) DO UPDATE SET object_key = $2, egress_id = $3",
                          call_id, recording_key(call_id), egress_id)


async def purge_recordings(pool, store, days: int, *, dry_run: bool = False) -> dict:
    """Delete recordings of calls older than `days`, from the bucket and from the table. A failure to delete one object leaves its row, so the next run tries again."""
    if days < 7:
        raise ValueError("refusing to purge recordings younger than 7 days: check retention.audio_days")
    async with pool.guard() as con:
        rows = await con.fetch("SELECT r.call_id, r.object_key FROM call_recordings r WHERE r.started_at < now() - make_interval(days => $1)", days)
    deleted = 0
    for r in rows:
        if dry_run:
            continue
        try:
            await store.delete(r["object_key"])
        except (httpx.HTTPError, OSError):
            continue
        async with pool.guard() as con:
            await con.execute("DELETE FROM call_recordings WHERE call_id = $1", r["call_id"])
            await con.execute("INSERT INTO audit_log (actor, action, target, detail) VALUES ('retention', 'retention.recording', $1, '{}'::jsonb)", r["call_id"])
        deleted += 1
    return {"recordings_would_delete" if dry_run else "recordings_deleted": len(rows) if dry_run else deleted, "older_than_days": days}

