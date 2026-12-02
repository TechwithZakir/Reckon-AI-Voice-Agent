"""Text-to-speech: which voice speaks to the caller is chosen in the tenant config, with its key in the environment.

    speech:
      tts_provider: azure           # azure | google | elevenlabs | openai | deepgram
      tts: {voice: bn-BD-NabanitaNeural}        # optional; anything the provider's plugin accepts is passed on

    azure       AZURE_SPEECH_KEY and AZURE_SPEECH_REGION      (tts: voice, language)
    google      GOOGLE_APPLICATION_CREDENTIALS                (tts: voice_name, language)
    elevenlabs  ELEVEN_API_KEY                                (tts: voice_id, model, language)
    openai      OPENAI_API_KEY                                (tts: voice, model)
    deepgram    DEEPGRAM_API_KEY                              (tts: model)

Before the text reaches the voice, agent.main passes it through agent.speech.stream.speakable, which spells out Bangla numbers, taka amounts and dates
the way they are spoken (see text_normalizer_bn).
"""
from __future__ import annotations

import os

from ..appsettings import AZURE_VOICES, speech_locale
from .stt import SpeechConfigError, need, only, plugin


def build_tts(cfg: dict):
    provider = str(cfg.get("tts_provider") or "").lower()
    opts = dict(cfg.get("tts") or {})
    english = only(cfg) == "en"  # Bangla is switched off: the defaults below become English ones
    loc = speech_locale(cfg.get("region"), "en" if english else "bn")
    voice = cfg.get("tts_voice")  # chosen on the console; the plugin parameter that names a voice differs per provider
    if voice:
        opts.setdefault({"azure": "voice", "google": "voice_name", "openai": "voice", "elevenlabs": "voice_id", "deepgram": "model", "selfhosted": "voice"}.get(provider, "voice"), voice)
    if provider == "azure":
        need("AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION")
        return plugin("azure").TTS(voice=opts.pop("voice", AZURE_VOICES[loc]), language=opts.pop("language", loc), **opts)
    if provider == "google":
        need("GOOGLE_APPLICATION_CREDENTIALS")
        return plugin("google").TTS(language=opts.pop("language", loc if english else "bn-IN"), **opts)  # Google offers Bangla voices for bn-IN only
    if provider == "elevenlabs":
        need("ELEVEN_API_KEY")
        return plugin("elevenlabs").TTS(**opts)
    if provider == "openai":
        need("OPENAI_API_KEY")
        return plugin("openai").TTS(**opts)
    if provider == "deepgram":
        need("DEEPGRAM_API_KEY")
        return plugin("deepgram").TTS(**opts)
    if provider == "selfhosted":
        need("SPEECH_SELFHOSTED_TTS_URL")
        return plugin("openai").TTS(base_url=os.environ["SPEECH_SELFHOSTED_TTS_URL"], api_key=os.environ.get("SPEECH_SELFHOSTED_API_KEY") or "none",
                                    model=os.environ.get("SPEECH_SELFHOSTED_TTS_MODEL") or "bangla-vits", voice=opts.pop("voice", os.environ.get("SPEECH_SELFHOSTED_TTS_VOICE") or ("af_heart" if english else "female")),
                                    response_format=opts.pop("response_format", "wav"), **opts)  # WAV: nothing to encode or decode on the way
    if provider in ("", "tbd_after_bakeoff"):
        raise SpeechConfigError("speech.tts_provider is not set: choose azure, google, elevenlabs, openai, deepgram or selfhosted in the tenant config (see agent/speech/tts.py)")
    raise SpeechConfigError(f"unknown speech.tts_provider {provider!r}: use azure, google, elevenlabs, openai, deepgram or selfhosted")
