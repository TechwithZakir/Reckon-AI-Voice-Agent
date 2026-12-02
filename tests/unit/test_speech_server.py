"""The open-source speech server (tools/speech_server), tested with stand-ins for the models."""
import io
import wave

import httpx
import pytest

pytest.importorskip("multipart")
from tools.speech_server.server import clean_for_bangla_voice, create_app, wav_bytes  # noqa: E402


class FakeStt:
    name = "fake-whisper"

    def __init__(self):
        self.calls = []

    def transcribe(self, audio, language):
        self.calls.append((len(audio), language))
        return "আপনার অর্ডার"


class FakeTts:
    voices = {"female": 1, "male": 2, "af_heart": 3}
    default_voice = "female"

    def __init__(self):
        self.calls = []

    def language_of(self, voice):
        return "en" if voice == "af_heart" else "bn"

    def synthesize(self, text, voice):
        self.calls.append((text, voice))
        return [0.0, 0.5, -0.5, 1.0] * 1000, 22050


def client(stt=None, tts=None, key=""):
    app = create_app(stt, tts, key)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def test_text_for_the_bangla_voice_loses_what_it_cannot_say():
    assert clean_for_bangla_voice("**আপনার** `অর্ডার` ঠিক আছে।") == "আপনার অর্ডার ঠিক আছে।"
    assert clean_for_bangla_voice("আপনার order আজ পৌঁছাবে") == "আপনার আজ পৌঁছাবে"
    assert clean_for_bangla_voice("hello") == ""


def test_a_wav_file_is_valid_and_clips_out_of_range_samples():
    data = wav_bytes([0.0, 0.5, -0.5, 2.0, -2.0], 22050)
    with wave.open(io.BytesIO(data)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 22050, 5)
        frames = w.readframes(5)
    assert int.from_bytes(frames[6:8], "little", signed=True) == 32767 and int.from_bytes(frames[8:10], "little", signed=True) == -32768


async def test_health_and_models_say_what_is_loaded():
    c = client(FakeStt(), FakeTts())
    assert (await c.get("/health")).json() == {"ok": True, "stt": "fake-whisper", "tts_voices": ["female", "male", "af_heart"]}
    assert [m["id"] for m in (await c.get("/v1/models")).json()["data"]] == ["fake-whisper", "voices"]
    assert (await client().get("/health")).json() == {"ok": True, "stt": None, "tts_voices": []}


async def test_speech_to_text_returns_the_text_in_the_openai_shape():
    stt = FakeStt()
    c = client(stt, FakeTts())
    r = await c.post("/v1/audio/transcriptions", files={"file": ("a.wav", b"RIFFdata", "audio/wav")}, data={"model": "whisper", "language": "bn"})
    assert r.status_code == 200 and r.json() == {"text": "আপনার অর্ডার"} and stt.calls == [(8, "bn")]
    assert "x-processing-seconds" in r.headers
    r = await c.post("/v1/audio/transcriptions", files={"file": ("a.wav", b"x", "audio/wav")}, data={"response_format": "text"})
    assert r.text == "আপনার অর্ডার" and stt.calls[-1][1] == "bn"  # no language given: Bangla
    assert (await c.post("/v1/audio/transcriptions", files={"file": ("a.wav", b"", "audio/wav")})).status_code == 400
    assert (await client(None, FakeTts()).post("/v1/audio/transcriptions", files={"file": ("a.wav", b"x", "audio/wav")})).status_code == 503


async def test_text_to_speech_returns_wav_with_the_chosen_voice_and_falls_back_to_the_default():
    tts = FakeTts()
    c = client(FakeStt(), tts)
    r = await c.post("/v1/audio/speech", json={"input": "আপনার **অর্ডার** ঠিক আছে।", "voice": "male"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
    assert tts.calls == [("আপনার অর্ডার ঠিক আছে।", "male")]
    await c.post("/v1/audio/speech", json={"input": "আপনার অর্ডার", "voice": "alloy"})
    assert tts.calls[-1][1] == "female"  # a voice name the server does not have: the default voice
    assert (await client(FakeStt(), None).post("/v1/audio/speech", json={"input": "আপনার"})).status_code == 503


async def test_an_english_only_sentence_becomes_a_short_pause_instead_of_an_error():
    tts = FakeTts()
    r = await client(FakeStt(), tts).post("/v1/audio/speech", json={"input": "Your order is on the way."})
    assert r.status_code == 200 and tts.calls == []
    with wave.open(io.BytesIO(r.content)) as w:
        assert 0.1 < w.getnframes() / w.getframerate() < 0.5


async def test_a_server_key_is_checked_when_one_is_set():
    c = client(FakeStt(), FakeTts(), key="sekret")
    assert (await c.get("/v1/models")).status_code == 401
    assert (await c.get("/v1/models", headers={"Authorization": "Bearer wrong"})).status_code == 401
    assert (await c.get("/v1/models", headers={"Authorization": "Bearer sekret"})).status_code == 200
    assert (await c.get("/health")).status_code == 200  # the health check never needs the key


async def test_an_english_voice_reads_english_and_keeps_its_letters_and_a_bangla_only_text_becomes_a_pause():
    tts = FakeTts()
    c = client(FakeStt(), tts)
    r = await c.post("/v1/audio/speech", json={"input": "Your **order** arrives at 1 pm.", "voice": "af_heart"})
    assert r.status_code == 200 and tts.calls == [("Your order arrives at 1 pm.", "af_heart")]
    r = await c.post("/v1/audio/speech", json={"input": "আপনার অর্ডার", "voice": "af_heart"})
    assert r.status_code == 200 and len(tts.calls) == 1  # nothing an English voice can say: a pause, no synthesis
    with wave.open(io.BytesIO(r.content)) as w:
        assert w.getnframes() / w.getframerate() < 0.5
