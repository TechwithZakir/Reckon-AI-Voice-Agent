import importlib.util

import pytest

from agent.speech.stream import speakable
from agent.speech.stt import SpeechConfigError, build_stt
from agent.speech.tts import build_tts

HAS = lambda n: importlib.util.find_spec(f"livekit.plugins.{n}") is not None if importlib.util.find_spec("livekit.plugins") else False
KEYS = ("GOOGLE_APPLICATION_CREDENTIALS", "AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION", "DEEPGRAM_API_KEY", "OPENAI_API_KEY", "ELEVEN_API_KEY")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)


async def collect(chunks, **kw):
    async def gen():
        for c in chunks:
            yield c
    return [x async for x in speakable(gen(), **kw)]


def test_nothing_chosen_says_what_to_set_instead_of_failing_deep_inside_a_call():
    with pytest.raises(SpeechConfigError, match="stt_provider is not set"):
        build_stt({"stt_provider": "TBD_AFTER_BAKEOFF"})
    with pytest.raises(SpeechConfigError, match="tts_provider is not set"):
        build_tts({})


def test_an_unknown_provider_is_named_with_the_valid_ones():
    with pytest.raises(SpeechConfigError, match="unknown speech.stt_provider 'acme'.*google"):
        build_stt({"stt_provider": "acme"})
    with pytest.raises(SpeechConfigError, match="unknown speech.tts_provider 'acme'.*azure"):
        build_tts({"tts_provider": "acme"})


@pytest.mark.parametrize("fn,provider,needs", [(build_stt, "azure", "AZURE_SPEECH_KEY and AZURE_SPEECH_REGION"), (build_stt, "deepgram", "DEEPGRAM_API_KEY"),
                                                (build_tts, "elevenlabs", "ELEVEN_API_KEY"), (build_tts, "openai", "OPENAI_API_KEY"), (build_stt, "google", "GOOGLE_APPLICATION_CREDENTIALS")])
def test_a_missing_key_is_named(fn, provider, needs):
    key = "stt_provider" if fn is build_stt else "tts_provider"
    with pytest.raises(SpeechConfigError, match=needs.replace(" and ", " and ")):
        fn({key: provider})


@pytest.mark.skipif(not HAS("deepgram"), reason="speech plugins not installed (requirements-speech.txt)")
async def test_the_plugins_accept_what_the_factories_pass(monkeypatch):
    for k, v in {"AZURE_SPEECH_KEY": "k", "AZURE_SPEECH_REGION": "southeastasia", "DEEPGRAM_API_KEY": "k", "OPENAI_API_KEY": "k", "ELEVEN_API_KEY": "k"}.items():
        monkeypatch.setenv(k, v)
    assert build_stt({"stt_provider": "azure"}) and build_stt({"stt_provider": "deepgram", "stt": {"model": "nova-3"}}) and build_stt({"stt_provider": "openai"})
    assert build_tts({"tts_provider": "azure"}) and build_tts({"tts_provider": "openai"}) and build_tts({"tts_provider": "elevenlabs", "tts": {"voice_id": "abc"}})
    assert build_tts({"tts_provider": "deepgram"})


def test_a_provider_whose_plugin_is_not_installed_says_how_to_install_it(monkeypatch):
    monkeypatch.setenv("DEEPGRAM_API_KEY", "k")
    import builtins
    real = builtins.__import__

    def deny(name, *a, **k):
        if name.startswith("livekit.plugins.deepgram"):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", deny)
    with pytest.raises(SpeechConfigError, match="requirements-speech.txt"):
        build_stt({"stt_provider": "deepgram"})


async def test_a_number_split_across_pieces_is_normalised_whole():
    out = await collect(["আপনার বিল ", "১,২", "৫০ টাকা। ধন্যবাদ"], normalize=lambda s: s.upper() if False else s.replace("১,২৫০", "ONE"))
    assert "".join(out).replace("  ", " ").startswith("আপনার বিল ONE টাকা।")


async def test_text_is_released_a_sentence_at_a_time_and_the_tail_is_not_lost():
    out = await collect(["Hello there. How are", " you? Fine"], normalize=lambda s: s)
    assert [o.strip() for o in out] == ["Hello there.", "How are you?", "Fine"]


async def test_long_text_without_punctuation_is_still_spoken():
    out = await collect(["word " * 100], normalize=lambda s: s)
    assert len(out) >= 2 and "".join(out).split() == ["word"] * 100
