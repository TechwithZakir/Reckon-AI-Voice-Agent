"""A small speech server for your own machine: open-source speech to text and text to speech behind the OpenAI audio API.

    POST /v1/audio/transcriptions   the caller's speech -> text   (faster-whisper; a Bengali fine-tune, converted once)
    POST /v1/audio/speech           the agent's words  -> audio   (Coqui VITS Bangla voices)
    GET  /v1/models, GET /health

The agent uses it through the "Self-hosted (open source)" speech provider. It runs in its own Python environment (.venv-speech) because it needs
PyTorch and CUDA libraries the agent itself does not. Models are loaded once at start and kept on the GPU, which is what keeps replies from lagging.
Settings come from the environment (see scripts/start-speech-server.ps1): SPEECH_STT_MODELS, SPEECH_TTS_EN_VOICES, SPEECH_TTS_VOICES, SPEECH_SERVER_KEY.
"""
from __future__ import annotations

import asyncio
import os
import re
import struct
import time

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

BENGALI = re.compile("[ঀ-৿]")


def clean_for_bangla_voice(text: str) -> str:
    """The Bangla voices know Bengali letters, digits and the usual sentence marks. Markdown marks, emoji and Latin letters would be dropped or read badly."""
    text = re.sub(r"[*_`#>~|\[\]{}<>\\]", " ", text)
    text = re.sub(r"[A-Za-z]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def clean_for_english_voice(text: str) -> str:
    """Markdown marks and emoji are not read out; letters, digits and the usual punctuation stay."""
    text = re.sub(r"[*_`#>~|\[\]{}<>\\]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def wav_bytes(samples, rate: int) -> bytes:
    """16-bit mono WAV from float samples in [-1, 1] (a list or a numpy array)."""
    import array
    pcm = array.array("h", (max(-32768, min(32767, int(float(x) * 32767))) for x in samples))
    data = pcm.tobytes()
    return b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + b"data" + struct.pack("<I", len(data)) + data


class SpeechBody(BaseModel):
    model: str = "bangla-vits"
    input: str = Field(max_length=2000)
    voice: str = ""
    response_format: str = "wav"
    speed: float = 1.0


def create_app(stt, tts, api_key: str = "") -> FastAPI:
    """`stt` has .name and .transcribe(audio_bytes, language) -> str; `tts` has .voices, .default_voice, .language_of(voice) and .synthesize(text, voice) -> (samples, rate)."""
    app = FastAPI(title="Speech server (open source)", docs_url=None, redoc_url=None)
    lock_stt, lock_tts = asyncio.Lock(), asyncio.Lock()  # one request at a time per model: a GPU does not make two at once faster

    def guard(authorization: str = Header(default="")):
        if api_key and authorization != "Bearer " + api_key:
            raise HTTPException(401, "wrong or missing server key")

    @app.get("/health")
    async def health():
        return {"ok": True, "stt": stt.name if stt else None, "tts_voices": list(tts.voices) if tts else []}

    @app.get("/v1/models", dependencies=[Depends(guard)])
    async def models():
        data = ([{"id": stt.name, "object": "model"}] if stt else []) + ([{"id": "voices", "object": "model"}] if tts else [])
        return {"object": "list", "data": data}

    @app.post("/v1/audio/transcriptions", dependencies=[Depends(guard)])
    async def transcribe(file: UploadFile = File(...), model: str = Form(""), language: str = Form(""), response_format: str = Form("json")):
        if stt is None:
            raise HTTPException(503, "speech to text is not loaded on this server")
        audio = await file.read()
        if not audio:
            raise HTTPException(400, "the audio file is empty")
        started = time.perf_counter()
        async with lock_stt:
            text = await asyncio.get_running_loop().run_in_executor(None, stt.transcribe, audio, language or "bn")
        took = time.perf_counter() - started
        if response_format == "text":
            return Response(text, media_type="text/plain")
        return JSONResponse({"text": text}, headers={"X-Processing-Seconds": f"{took:.3f}"})

    @app.post("/v1/audio/speech", dependencies=[Depends(guard)])
    async def speech(b: SpeechBody):
        if tts is None:
            raise HTTPException(503, "text to speech is not loaded on this server")
        voice = b.voice if b.voice in tts.voices else tts.default_voice
        english = tts.language_of(voice) == "en"
        text = clean_for_english_voice(b.input) if english else clean_for_bangla_voice(b.input)
        started = time.perf_counter()
        if not (re.search(r"[A-Za-z0-9]", text) if english else BENGALI.search(text)):
            samples, rate = [0.0] * 4410, 22050  # nothing this voice can say (the other language): a short pause rather than an error that would cut the call
        else:
            async with lock_tts:
                samples, rate = await asyncio.get_running_loop().run_in_executor(None, tts.synthesize, text, voice)
        took = time.perf_counter() - started
        body = wav_bytes(samples, rate)
        return Response(body, media_type="audio/wav", headers={"X-Processing-Seconds": f"{took:.3f}"})

    return app


def build_engines():
    """Load the real models (needs the speech environment). Returns (stt, tts)."""
    from .engines import VoiceEngine, WhisperEngine
    pairs = lambda raw: {k.strip(): v.strip() for k, v in (p.split("=", 1) for p in raw.split(";") if "=" in p)}  # noqa: E731
    stt_models = pairs(os.environ.get("SPEECH_STT_MODELS", ""))  # "en=distil-medium.en;bn=D:/models/whisper-medium-bn-ct2"
    bangla = pairs(os.environ.get("SPEECH_TTS_VOICES", ""))  # "female=D:/models/bangla_tts_female;male=..."
    english = [v.strip() for v in os.environ.get("SPEECH_TTS_EN_VOICES", "").split(",") if v.strip()]  # "af_heart,am_michael"
    return (WhisperEngine(stt_models) if stt_models else None), (VoiceEngine(bangla, english) if bangla or english else None)


def main() -> None:
    import uvicorn
    stt, tts = build_engines()
    app = create_app(stt, tts, os.environ.get("SPEECH_SERVER_KEY", ""))
    uvicorn.run(app, host=os.environ.get("SPEECH_SERVER_HOST", "127.0.0.1"), port=int(os.environ.get("SPEECH_SERVER_PORT", "8000")), log_level="info")


if __name__ == "__main__":
    main()
