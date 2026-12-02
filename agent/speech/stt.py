"""Speech-to-text: which service listens to the caller is chosen in the tenant config, with its key in the environment.

    speech:
      stt_provider: google          # google | azure | deepgram | openai
      stt: {language: bn-BD, model: ...}        # optional; anything the provider's plugin accepts is passed on

    google    GOOGLE_APPLICATION_CREDENTIALS (path to a service-account file)
    azure     AZURE_SPEECH_KEY and AZURE_SPEECH_REGION
    deepgram  DEEPGRAM_API_KEY
    openai    OPENAI_API_KEY

The plugin for the chosen service is imported only when it is chosen (pip install -r requirements-speech.txt installs them all). Which one to pick for
Bangla is what tools/bakeoff measures on your own recordings; nothing here decides that for you.
"""
from __future__ import annotations

import os

from ..appsettings import speech_locale


class SpeechConfigError(RuntimeError):
    """The speech settings are incomplete. The message says what to set, in words a person running the server can act on."""


def need(*names: str) -> None:
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise SpeechConfigError("set " + " and ".join(missing) + " in the environment of the agent process")


def plugin(name: str):
    try:
        return __import__(f"livekit.plugins.{name}", fromlist=[name])
    except ImportError:
        raise SpeechConfigError(f"the {name} plugin is not installed: pip install -r requirements-speech.txt") from None


def only(cfg: dict) -> str:
    """'bn' or 'en' when the console has switched the other language off, otherwise ''."""
    on = list(cfg.get("languages") or ["bn", "en"])
    return on[0] if len(on) == 1 else ""


def build_stt(cfg: dict):
    provider = str(cfg.get("stt_provider") or "").lower()
    opts = dict(cfg.get("stt") or {})
    one = only(cfg)
    loc = speech_locale(cfg.get("region"), "en" if one == "en" else "bn")  # Bangladesh first (bn-BD); the region is chosen in Agent settings
    if provider == "google":
        need("GOOGLE_APPLICATION_CREDENTIALS")
        lang = opts.pop("language", loc)
        return plugin("google").STT(languages=opts.pop("languages", lang), **opts)
    if provider == "azure":
        need("AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION")
        # Microsoft documents Bengali speech to text only as bn-IN (bn-BD appears for voices, not for recognition), so Azure hears Bangladeshi Bangla as bn-IN
        return plugin("azure").STT(language=opts.pop("language", "bn-IN" if loc == "bn-BD" else loc), **opts)
    if provider == "deepgram":
        need("DEEPGRAM_API_KEY")
        return plugin("deepgram").STT(language=opts.pop("language", one or "multi"), **opts)
    if provider == "openai":
        need("OPENAI_API_KEY")
        return plugin("openai").STT(language=opts.pop("language", one or "bn"), **opts)
    if provider == "selfhosted":
        need("SPEECH_SELFHOSTED_STT_URL")
        return plugin("openai").STT(base_url=os.environ["SPEECH_SELFHOSTED_STT_URL"], api_key=os.environ.get("SPEECH_SELFHOSTED_API_KEY") or "none",
                                    model=os.environ.get("SPEECH_SELFHOSTED_STT_MODEL") or "whisper", language=opts.pop("language", one or "bn"), **opts)
    if provider in ("", "tbd_after_bakeoff"):
        raise SpeechConfigError("speech.stt_provider is not set: choose google, azure, deepgram, openai or selfhosted in the tenant config (see agent/speech/stt.py)")
    raise SpeechConfigError(f"unknown speech.stt_provider {provider!r}: use google, azure, deepgram, openai or selfhosted")
