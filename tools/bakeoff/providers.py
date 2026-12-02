"""Register candidate vendors here. Each STT class needs `name` and `async transcribe(path) -> (text, seconds_to_first_word)`;
each TTS class needs `name` and `async synthesize(text, lang) -> (audio_bytes, seconds_to_first_byte)`.

None are included: every vendor needs its own key and SDK, and picking one is what the bake-off decides. Example shape:

    class DeepgramStt:
        name = "deepgram"
        async def transcribe(self, path):
            t0 = time.perf_counter()
            ...stream the file, note the time the first word arrives...
            return text, first_word_seconds

    STT = {"deepgram": DeepgramStt}
"""
STT: dict[str, type] = {}
TTS: dict[str, type] = {}
