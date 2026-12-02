"""The real models behind the speech server. Imported only in the speech environment (.venv-speech): it needs faster-whisper, PyTorch, Coqui TTS and Kokoro."""
from __future__ import annotations

import io
import os
import site
import sys
import warnings
from pathlib import Path


def _add_cuda_dlls() -> None:
    """On Windows the CUDA libraries installed with pip (nvidia-cublas-cu12, nvidia-cudnn-cu12) live under site-packages/nvidia/*/bin and must be on the DLL search path."""
    if sys.platform != "win32":
        return
    for base in site.getsitepackages():
        for b in Path(base, "nvidia").glob("*/bin"):
            os.add_dll_directory(str(b))
            os.environ["PATH"] = str(b) + os.pathsep + os.environ.get("PATH", "")


def _gpu() -> bool:
    import torch
    return torch.cuda.is_available()


class WhisperEngine:
    """Speech to text with faster-whisper (CTranslate2), one model per language: `models` maps "en" or "bn" to a model name or folder.
    On the GPU: int8 weights with float32 maths, which measured fastest on a GTX 1630 (no tensor cores: float16 was 2 to 8 times slower);
    on a newer card set SPEECH_STT_COMPUTE=int8_float16. Greedy decoding: the fastest setting, and a phone turn is short."""

    def __init__(self, models: dict[str, str]) -> None:
        _add_cuda_dlls()
        import numpy as np
        from faster_whisper import WhisperModel
        gpu = _gpu()
        compute = os.environ.get("SPEECH_STT_COMPUTE") or ("int8_float32" if gpu else "int8")
        self.models, self.first = {}, next(iter(models))
        for lang, path in models.items():
            self.models[lang] = WhisperModel(path, device="cuda" if gpu else "cpu", compute_type=compute)
            self.models[lang].transcribe(np.zeros(16000, dtype="float32"), language=lang, beam_size=1)  # warm up: the first request is slow otherwise
        self.name = "+".join(Path(p).name for p in models.values())

    @staticmethod
    def decode(audio: bytes):
        """16 kHz mono float samples from a WAV or FLAC upload (the formats a phone pipeline sends), without going through PyAV."""
        import numpy as np
        import soundfile as sf
        data, rate = sf.read(io.BytesIO(audio), dtype="float32", always_2d=True)
        mono = data.mean(axis=1)
        if rate != 16000:
            mono = np.interp(np.linspace(0, len(mono) - 1, int(len(mono) * 16000 / rate)), np.arange(len(mono)), mono).astype("float32")
        return mono

    def transcribe(self, audio: bytes, language: str) -> str:
        lang = language if language in self.models else self.first  # a language this server has no model for is heard with the first model
        segments, _ = self.models[lang].transcribe(self.decode(audio), language=lang, beam_size=1, temperature=0.0, vad_filter=False,
                                                   condition_on_previous_text=False, without_timestamps=True)
        return " ".join(s.text.strip() for s in segments).strip()


class VoiceEngine:
    """The agent's voices. Bangla: Coqui VITS, one model per voice (`bangla` maps a voice name to the folder holding pytorch_model.pth and config.json).
    English: Kokoro (`english` lists its voice names, for example af_heart). `language_of(voice)` says which language a voice speaks."""

    def __init__(self, bangla: dict[str, str], english: list[str]) -> None:
        _add_cuda_dlls()
        warnings.filterwarnings("ignore")
        gpu = _gpu()
        self._vits, self._kokoro, self._lang = {}, {}, {}
        if bangla:
            from TTS.api import TTS
            for name, d in bangla.items():
                self._vits[name] = TTS(model_path=str(Path(d, "pytorch_model.pth")), config_path=str(Path(d, "config.json")), progress_bar=False, gpu=gpu)
                self._lang[name] = "bn"
        if english:
            from kokoro import KPipeline
            pipes = {}
            for v in english:
                code = "b" if v.startswith(("bf_", "bm_")) else "a"  # British or American English
                pipes.setdefault(code, KPipeline(lang_code=code, device="cuda" if gpu else "cpu"))
                self._kokoro[v] = pipes[code]
                self._lang[v] = "en"
        self.voices = dict.fromkeys(list(self._kokoro) + list(self._vits), 1)
        self.default_voice = next(iter(self.voices))
        for name in self.voices:  # warm up each voice: the first synthesis builds GPU kernels
            self.synthesize("ওয়ার্মআপ।" if self._lang[name] == "bn" else "Warm up.", name)

    def language_of(self, voice: str) -> str:
        return self._lang.get(voice, "en")

    def synthesize(self, text: str, voice: str):
        if voice in self._kokoro:
            import numpy as np
            parts = [a.cpu().numpy() if hasattr(a, "cpu") else np.asarray(a) for _, _, a in self._kokoro[voice](text, voice=voice, speed=1.0)]
            return (np.concatenate(parts) if parts else np.zeros(2400, dtype="float32")), 24000
        engine = self._vits[voice]
        return engine.tts(text), engine.synthesizer.output_sample_rate
