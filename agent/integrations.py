"""The outside services the agent uses, and where their keys are entered.

Keys are typed into the console (Integrations page), encrypted with SecretBox and kept by the app store; at start-up and on every change they are put into
the process environment, which is where every other part of the project already reads them (ANTHROPIC_API_KEY, LIVEKIT_URL, ...). A key set in the
server's own environment still works: the page shows where each value comes from, and a saved value takes precedence over it.

The browser never receives a secret back, only whether one is set. Secrets are never logged and never put in an audit row (the audit row names the key only).

Encryption: Fernet. The master key is APP_SECRET_KEY (a Fernet key) or, if that is unset, a key file created on first use (.local/secret.key, readable by the
owner only). A database copy alone therefore cannot be read; set APP_SECRET_KEY when several servers share one database.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import httpx
from cryptography.fernet import Fernet, InvalidToken

from . import llmconfig
from .recording import build_store


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    secret: bool = True
    hint: str = ""
    choices: tuple = ()  # a fixed list of values shown as a drop-down: ((value, label), ...)
    optional: bool = False  # not needed for the service to count as set up (it has a default)


@dataclass(frozen=True)
class Group:
    id: str
    title: str
    purpose: str
    fields: tuple[Field, ...]
    testable: bool = True


GROUPS: tuple[Group, ...] = (
    Group("llm", "Language model", "Writes the agent's replies, and powers Ask AI, AI drafts and Try the agent. Choose Anthropic, or any server that speaks the OpenAI chat API (OpenAI, OpenRouter, Together, Groq, or your own vLLM or Ollama). Fill in the section for the provider you choose; the other is ignored.",
          (Field("LLM_PROVIDER", "Provider", False, "", (("anthropic", "Anthropic"), ("openai", "OpenAI-compatible")), True),
           Field("ANTHROPIC_API_KEY", "Anthropic: API key", True, "starts with sk-ant-", (), False),
           Field("ANTHROPIC_BASE_URL", "Anthropic: endpoint", False, "default https://api.anthropic.com", (), True),
           Field("ANTHROPIC_MODEL", "Anthropic: model", False, "default claude-sonnet-5-5", (), True),
           Field("LLM_OPENAI_API_KEY", "OpenAI-compatible: API key", True, "", (), False),
           Field("LLM_OPENAI_BASE_URL", "OpenAI-compatible: endpoint", False, "default https://api.openai.com/v1; Ollama: http://localhost:11434/v1", (), True),
           Field("LLM_OPENAI_MODEL", "OpenAI-compatible: model", False, "for example gpt-4o, or the model name your server serves", (), False))),
    Group("livekit", "Calls (LiveKit)", "Connects the agent to phone calls and places outbound calls. The agent worker must be restarted after a change.",
          (Field("LIVEKIT_URL", "Server URL", False, "wss://your-project.livekit.cloud"), Field("LIVEKIT_API_KEY", "API key"), Field("LIVEKIT_API_SECRET", "API secret"))),
    Group("deepgram", "Speech: Deepgram", "Speech to text (and optionally text to speech) when speech.stt_provider or tts_provider is deepgram.", (Field("DEEPGRAM_API_KEY", "API key"),)),
    Group("openai", "Speech: OpenAI", "Speech to text and text to speech when the provider is openai.", (Field("OPENAI_API_KEY", "API key"),)),
    Group("elevenlabs", "Speech: ElevenLabs", "Text to speech when speech.tts_provider is elevenlabs.", (Field("ELEVEN_API_KEY", "API key"),)),
    Group("azure", "Speech: Azure", "Speech to text and text to speech when the provider is azure.", (Field("AZURE_SPEECH_KEY", "Speech key"), Field("AZURE_SPEECH_REGION", "Region", False, "for example southeastasia"))),
    Group("selfhosted", "Speech: self-hosted (open source)", "Speech to text and text to speech on your own server, with open-source models, when the provider is selfhosted. Any server that speaks the OpenAI audio API works, for example Speaches with faster-whisper for hearing callers. Nothing leaves your network.",
          (Field("SPEECH_SELFHOSTED_STT_URL", "Speech-to-text server", False, "the bundled speech server: http://127.0.0.1:8000/v1", (), True), Field("SPEECH_SELFHOSTED_STT_MODEL", "Speech-to-text model", False, "any name works with the bundled speech server; Speaches needs the model it has loaded", (), True),
           Field("SPEECH_SELFHOSTED_TTS_URL", "Text-to-speech server", False, "the bundled speech server: http://127.0.0.1:8000/v1 (the same address as above)", (), True), Field("SPEECH_SELFHOSTED_TTS_MODEL", "Text-to-speech model", False, "the model name your server expects", (), True),
           Field("SPEECH_SELFHOSTED_TTS_VOICE", "Voice name", False, "the bundled server has female and male", (), True), Field("SPEECH_SELFHOSTED_API_KEY", "Server key (only if your server asks for one)", True, "", (), True))),
    Group("google", "Speech: Google", "Speech to text and text to speech when the provider is google. Give the path of the service-account file on the server.",
          (Field("GOOGLE_APPLICATION_CREDENTIALS", "Service-account file path", False, r"for example C:\keys\voice-agent.json"),)),
    Group("recording", "Call recording storage", "Where call audio is kept. Choose a bucket (AWS S3, Cloudflare R2, MinIO, DigitalOcean Spaces, Google Cloud Storage) or a folder on the server. LiveKit Egress writes the files; the console plays them through short-lived signed links, so nothing is public. Recording itself is switched on under Agent settings.",
          (Field("RECORDING_STORAGE", "Keep recordings in", False, "", (("s3", "A bucket: AWS S3 or compatible"), ("local", "A folder on the server")), True),
           Field("RECORDING_S3_BUCKET", "Bucket", False, "bucket storage only: the bucket name", (), True), Field("RECORDING_S3_REGION", "Region", False, "bucket storage only: for example ap-southeast-1, or auto for R2", (), True),
           Field("RECORDING_S3_ENDPOINT", "Endpoint", False, "empty for AWS S3. Cloudflare R2: https://<account>.r2.cloudflarestorage.com. Google Cloud Storage: https://storage.googleapis.com with an HMAC key. MinIO: its address", (), True),
           Field("RECORDING_S3_ACCESS_KEY", "Access key", True, "bucket storage only", (), True), Field("RECORDING_S3_SECRET", "Secret key", True, "bucket storage only", (), True),
           Field("RECORDING_LOCAL_DIR", "Folder", False, "folder storage only: for example D:/recordings or /data/recordings. LiveKit Egress must be able to write to this same folder", (), True))),
    Group("sms", "SMS gateway", "Sends the verification codes. Set the gateway's address in the config (sms.adapter: http); the token goes here.", (Field("SMS_API_TOKEN", "API token"),), testable=False),
)
FIELDS = {f.name: (g, f) for g in GROUPS for f in g.fields}


class SecretBox:
    def __init__(self, key: bytes | str | None = None, key_file: str | Path = ".local/secret.key") -> None:
        key = key or os.environ.get("APP_SECRET_KEY")
        if not key:
            p = Path(key_file)
            if p.exists():
                key = p.read_bytes().strip()
            else:
                key = Fernet.generate_key()
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(key)
                try:
                    os.chmod(p, 0o600)
                except OSError:
                    pass
        self._f = Fernet(key)
        self._key = key if isinstance(key, bytes) else key.encode()

    def derive(self, label: str) -> bytes:
        """A secret for signing short-lived links, derived from the master key and never stored."""
        import hashlib
        import hmac
        return hmac.new(self._key, label.encode(), hashlib.sha256).digest()

    def seal(self, text: str) -> str:
        return self._f.encrypt(text.encode()).decode()

    def open(self, token: str) -> str | None:
        try:
            return self._f.decrypt(token.encode()).decode()
        except InvalidToken:
            return None  # saved under another master key: treated as not set


class IntegrationError(ValueError):
    pass


class Integrations:
    def __init__(self, store, box: SecretBox, environ=None) -> None:
        self.store, self.box = store, box
        self.env = os.environ if environ is None else environ
        self._original: dict[str, str | None] = {}  # what the server's own environment had, to put back when a saved value is removed

    async def _saved(self) -> dict[str, str]:
        out = {}
        for name, enc in (await self.store.secrets()).items():
            v = self.box.open(enc) if name in FIELDS else None
            if v:
                out[name] = v
        return out

    async def apply(self) -> int:
        """Put every saved value into the environment (start-up, and after each change). Returns how many were applied."""
        saved = await self._saved()
        for name, v in saved.items():
            self._original.setdefault(name, self.env.get(name))
            self.env[name] = v
        return len(saved)

    async def status(self) -> list[dict]:
        saved = await self._saved()
        out = []
        for g in GROUPS:
            rows = []
            for f in g.fields:
                src = "saved" if f.name in saved else ("environment" if self.env.get(f.name) else None)
                rows.append({"name": f.name, "label": f.label, "secret": f.secret, "hint": f.hint, "choices": [list(c) for c in f.choices], "optional": f.optional, "set": src is not None, "source": src,
                             "value": (saved.get(f.name) or self.env.get(f.name) or "") if (not f.secret and src) else ""})
            ready = any(r["set"] for r in rows if r["name"].endswith("_URL")) if g.id == "selfhosted" else (llmconfig.resolve(self.env) is not None) if g.id == "llm" else (build_store(self.env) is not None) if g.id == "recording" else all(r["set"] for r in rows if not r["optional"])
            out.append({"id": g.id, "title": g.title, "purpose": g.purpose, "testable": g.testable, "fields": rows, "ready": ready})
        return out

    async def set(self, name: str, value: str, actor: str) -> None:
        if name not in FIELDS:
            raise IntegrationError(f"{name} is not a setting this page manages")
        value = (value or "").strip()
        if not value or len(value) > 4000 or any(c in value for c in "\r\n\x00"):
            raise IntegrationError("the value is empty, too long, or has a line break in it")
        field = FIELDS[name][1]
        if field.choices and value not in [c[0] for c in field.choices]:
            raise IntegrationError(f"{field.label} must be one of: " + ", ".join(c[0] for c in field.choices))
        if (name.endswith("_BASE_URL") or name.startswith("SPEECH_SELFHOSTED_") and name.endswith("_URL")) and not value.startswith(("http://", "https://")):
            raise IntegrationError("the endpoint must start with http:// or https://")
        await self.store.secret_put(name, self.box.seal(value), actor)
        self._original.setdefault(name, self.env.get(name))
        self.env[name] = value

    async def delete(self, name: str, actor: str) -> None:
        if name not in FIELDS:
            raise IntegrationError(f"{name} is not a setting this page manages")
        await self.store.secret_delete(name)
        original = self._original.pop(name, self.env.get(name))
        if original is None:
            self.env.pop(name, None)
        else:
            self.env[name] = original

    # ---- connection tests: one cheap read-only request per service; the answer never includes a key
    async def test(self, group: str, client: httpx.AsyncClient | None = None) -> tuple[bool, str]:
        g = next((x for x in GROUPS if x.id == group), None)
        if not g or not g.testable:
            raise IntegrationError("there is no connection test for that service")
        missing = llmconfig.missing(self.env) if g.id == "llm" else [f.label for f in g.fields if not f.optional and not self.env.get(f.name)]
        if missing:
            return False, "Not set yet: " + ", ".join(missing)
        own = client is None
        client = client or httpx.AsyncClient(timeout=10)
        try:
            return await _TESTS[group](self.env, client)
        except httpx.HTTPError as e:
            return False, f"Could not reach the service ({type(e).__name__})."
        finally:
            if own:
                await client.aclose()


def _verdict(r: httpx.Response, name: str) -> tuple[bool, str]:
    if r.status_code in (200, 201):
        return True, f"{name} accepted the key."
    if r.status_code in (401, 403):
        return False, f"{name} refused the key ({r.status_code}). Check it was copied whole and is still active."
    return False, f"{name} answered {r.status_code}."


async def _llm(env, c):
    st = llmconfig.resolve(env)
    if st.provider == "anthropic":
        r = await c.get(f"{st.base_url}/v1/models", headers={"x-api-key": st.api_key, "anthropic-version": "2023-06-01"})
        ok, msg = _verdict(r, "Anthropic")
        return ok, msg + (f" Model in use: {st.model}." if ok else "")
    r = await c.get(f"{st.base_url}/models", headers={"Authorization": "Bearer " + st.api_key})
    ok, msg = _verdict(r, "The OpenAI-compatible server")
    if r.status_code == 404:
        return False, "The server answered 404 at " + st.base_url + "/models. Check the endpoint: it usually ends with /v1."
    if ok:
        try:
            names = {m.get("id") for m in r.json().get("data", [])}
        except ValueError:
            names = set()
        if names and st.model not in names:
            return False, f"The server accepted the key but does not list a model called {st.model}. Check the model name."
        return True, msg + f" Model in use: {st.model}."
    return ok, msg


async def _openai(env, c):
    return _verdict(await c.get("https://api.openai.com/v1/models", headers={"Authorization": "Bearer " + env["OPENAI_API_KEY"]}), "OpenAI")


async def _deepgram(env, c):
    return _verdict(await c.get("https://api.deepgram.com/v1/projects", headers={"Authorization": "Token " + env["DEEPGRAM_API_KEY"]}), "Deepgram")


async def _eleven(env, c):
    return _verdict(await c.get("https://api.elevenlabs.io/v1/user", headers={"xi-api-key": env["ELEVEN_API_KEY"]}), "ElevenLabs")


async def _azure(env, c):
    region = env["AZURE_SPEECH_REGION"].strip().lower()
    if not region.replace("-", "").isalnum():
        return False, "The region should look like southeastasia."
    return _verdict(await c.post(f"https://{region}.api.cognitive.microsoft.com/sts/v1.0/issueToken", headers={"Ocp-Apim-Subscription-Key": env["AZURE_SPEECH_KEY"]}), "Azure Speech")


async def _selfhosted(env, c):
    urls = [(label, env[k].rstrip("/")) for label, k in (("speech to text", "SPEECH_SELFHOSTED_STT_URL"), ("text to speech", "SPEECH_SELFHOSTED_TTS_URL")) if env.get(k)]
    if not urls:
        return False, "Not set yet: give the address of at least one server."
    out = []
    for label, u in urls:
        try:
            r = await c.get(u + "/models", headers={"Authorization": "Bearer " + (env.get("SPEECH_SELFHOSTED_API_KEY") or "none")})
        except Exception as e:  # noqa: BLE001
            return False, f"Could not reach the {label} server ({type(e).__name__}). Check the address and that the server is running."
        if r.status_code >= 400:
            return False, f"The {label} server answered {r.status_code}. Check the address ends with /v1 and the server key."
        out.append(label)
    return True, "Reached the " + " and ".join(out) + " server" + ("s." if len(out) > 1 else ".")


async def _google(env, c):
    import json
    p = Path(env["GOOGLE_APPLICATION_CREDENTIALS"])
    if not p.is_file():
        return False, "That file does not exist on the server."
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "That file is not valid JSON."
    ok = d.get("type") == "service_account" and d.get("client_email") and d.get("private_key")
    return (True, f"Service-account file found ({d['client_email']}). Google is only contacted when a call needs speech.") if ok else (False, "That is not a service-account key file.")


async def _recording(env, c):
    store = build_store(env, client=c, secret=b"x")
    if store is None:
        return False, "Not set yet: " + ("give the folder." if (env.get("RECORDING_STORAGE") or "s3") == "local" else "give the bucket, region and keys.")
    return await store.check()


async def _livekit(env, c):
    from livekit import api
    lk = api.LiveKitAPI(env["LIVEKIT_URL"], env["LIVEKIT_API_KEY"], env["LIVEKIT_API_SECRET"])
    try:
        await lk.room.list_rooms(api.ListRoomsRequest())
    except Exception as e:  # noqa: BLE001 - any failure is shown as a sentence, never a traceback
        return False, f"LiveKit did not accept these settings ({type(e).__name__}). Check the URL, key and secret belong to the same project."
    finally:
        await lk.aclose()
    return True, "LiveKit accepted the key and secret."


_TESTS = {"selfhosted": _selfhosted, "recording": _recording, "llm": _llm, "openai": _openai, "deepgram": _deepgram, "elevenlabs": _eleven, "azure": _azure, "google": _google, "livekit": _livekit}
