"""Recordings can be kept in a bucket (AWS S3 and compatible, including Google Cloud Storage) or in a folder on the server."""
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet

from agent.ai.llm import StubLlm
from agent.ai.sources import MemorySources
from agent.appstore import MemoryAppStore
from agent.crm.memory import MemoryAdapter
from agent.dialer import DialPolicy, Dialer, FakeBackend
from agent.integrations import Integrations, SecretBox
from agent.recording import LocalStore, RecordingStore, build_store, recording_key, start_egress
from api.app import create_app, parse_tokens

H = lambda t: {"Authorization": f"Bearer {t}"}  # noqa: E731
S3ENV = {"RECORDING_S3_BUCKET": "b", "RECORDING_S3_REGION": "r", "RECORDING_S3_ACCESS_KEY": "a", "RECORDING_S3_SECRET": "s"}


def clean(monkeypatch):
    for k in list(S3ENV) + ["RECORDING_STORAGE", "RECORDING_LOCAL_DIR", "RECORDING_S3_ENDPOINT"]:
        monkeypatch.delenv(k, raising=False)


def test_the_storage_follows_recording_storage_and_is_none_until_its_settings_are_complete(tmp_path):
    assert build_store({}) is None and isinstance(build_store(S3ENV), RecordingStore) and build_store(S3ENV).kind == "s3"
    assert isinstance(build_store({**S3ENV, "RECORDING_STORAGE": "s3"}), RecordingStore)
    assert build_store({"RECORDING_STORAGE": "local"}) is None and build_store({"RECORDING_STORAGE": "local", "RECORDING_LOCAL_DIR": "  "}) is None
    st = build_store({"RECORDING_STORAGE": "local", "RECORDING_LOCAL_DIR": str(tmp_path)})
    assert isinstance(st, LocalStore) and st.kind == "local"
    gcs = build_store({**S3ENV, "RECORDING_S3_ENDPOINT": "https://storage.googleapis.com"})
    assert gcs.link("recordings/x.ogg").startswith("https://storage.googleapis.com/b/recordings/x.ogg?")  # Google Cloud Storage through its S3 endpoint


async def test_a_folder_store_writes_reads_deletes_and_refuses_names_outside_its_folder(tmp_path):
    st = LocalStore(str(tmp_path), b"k" * 32)
    await st.put("recordings/c1.ogg", b"audio")
    assert await st.exists("recordings/c1.ogg") and (tmp_path / "recordings" / "c1.ogg").read_bytes() == b"audio"
    await st.delete("recordings/c1.ogg")
    await st.delete("recordings/c1.ogg")  # deleting twice is fine
    assert not await st.exists("recordings/c1.ogg")
    with pytest.raises(ValueError):
        st.path("../outside.ogg")
    ok, msg = await st.check()
    assert ok and "read back" in msg and not list((tmp_path / "connection-test").iterdir())
    (tmp_path / "f.txt").write_text("x")
    bad_ok, bad_msg = await LocalStore(str(tmp_path / "f.txt" / "sub")).check()
    assert bad_ok is False and "not writable" in bad_msg


async def test_a_playback_link_works_until_it_expires_and_cannot_be_forged_or_stretched(tmp_path):
    now = [1000.0]
    st = LocalStore(str(tmp_path), b"s" * 32, clock=lambda: now[0])
    await st.put("recordings/c1.ogg", b"audio")
    url = st.link("recordings/c1.ogg")
    t = url.split("t=", 1)[1]
    assert url.startswith("/api/recordings/file?t=") and st.open_link(t) == (tmp_path / "recordings" / "c1.ogg").resolve()
    assert st.open_link(t.rsplit(".", 1)[0] + "." + "0" * 40) is None and st.open_link("junk") is None and st.open_link("") is None
    assert LocalStore(str(tmp_path), b"o" * 32, clock=lambda: now[0]).open_link(t) is None  # another secret
    now[0] += 901
    assert st.open_link(t) is None  # expired after 15 minutes
    with pytest.raises(RuntimeError):
        LocalStore(str(tmp_path)).link("recordings/c1.ogg")


async def test_the_egress_request_for_a_folder_has_a_file_path_and_no_upload_target(tmp_path):
    seen = {}

    class Egress:
        async def start_room_composite_egress(self, req):
            seen["req"] = req
            return SimpleNamespace(egress_id="EG_2")
    assert await start_egress(SimpleNamespace(egress=Egress()), "room-1", "call-1", LocalStore(str(tmp_path))) == "EG_2"
    out = seen["req"].file_outputs[0]
    assert out.filepath == str(tmp_path / recording_key("call-1")) and not out.HasField("s3") and seen["req"].audio_only is True


async def test_the_integrations_page_offers_the_choice_and_a_folder_counts_as_set_up(tmp_path, monkeypatch):
    clean(monkeypatch)
    store = MemoryAppStore()
    i = Integrations(store, SecretBox(key=Fernet.generate_key()), environ={})
    crm = MemoryAdapter()
    app = create_app(crm=crm, data=MemorySources(seed=False), llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens("adm:admin"), appstore=store, integrations=i, config={})
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    g = next(x for x in (await c.get("/api/ops/integrations", headers=H("adm"))).json() if x["id"] == "recording")
    choice = next(f for f in g["fields"] if f["name"] == "RECORDING_STORAGE")
    assert [v for v, _ in choice["choices"]] == ["s3", "local"] and not g["ready"]
    await i.set("RECORDING_STORAGE", "local", "adm")
    ok, msg = await i.test("recording")
    assert not ok and "give the folder" in msg
    await i.set("RECORDING_LOCAL_DIR", str(tmp_path / "rec"), "adm")
    assert next(x for x in await i.status() if x["id"] == "recording")["ready"]
    ok, msg = await i.test("recording")
    assert ok and "folder" in msg
    with pytest.raises(Exception, match="must be one of"):
        await i.set("RECORDING_STORAGE", "dropbox", "adm")


async def test_a_reviewer_plays_a_folder_recording_through_a_signed_link_and_a_bad_link_is_refused(tmp_path, monkeypatch):
    clean(monkeypatch)
    monkeypatch.setenv("RECORDING_STORAGE", "local")
    monkeypatch.setenv("RECORDING_LOCAL_DIR", str(tmp_path))
    (tmp_path / "recordings").mkdir()
    (tmp_path / "recordings" / "c1.ogg").write_bytes(b"OggS-audio")
    data = MemorySources(seed=True)
    first = (await data.calls())[0].id

    async def key(call_id):
        return "recordings/c1.ogg"
    data.recording_key = key  # type: ignore[assignment]
    store = MemoryAppStore()
    crm = MemoryAdapter()
    i = Integrations(store, SecretBox(key=Fernet.generate_key()), environ={})
    app = create_app(crm=crm, data=data, llm=StubLlm(), dialer=Dialer(crm, FakeBackend(), DialPolicy()), tokens=parse_tokens("v:viewer,qa:qa"), appstore=store, integrations=i, config={})
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    assert (await c.get(f"/api/calls/{first}/audio", headers=H("v"))).status_code == 403  # viewers cannot listen
    r = await c.get(f"/api/calls/{first}/audio", headers=H("qa"))
    assert r.status_code == 200 and r.json()["storage"] == "local" and r.json()["url"].startswith("/api/recordings/file?t=")
    got = await c.get(r.json()["url"])  # the audio element of the page sends no sign-in header
    assert got.status_code == 200 and got.content == b"OggS-audio" and got.headers["content-type"] == "audio/ogg"
    assert (await c.get("/api/recordings/file?t=forged.token")).status_code == 404 and (await c.get("/api/recordings/file")).status_code == 404
