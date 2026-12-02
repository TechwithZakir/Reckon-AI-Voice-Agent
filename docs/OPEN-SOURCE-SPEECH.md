# Open-source speech on your own machine

## Phase 1: English only (the current setting)
`config/local.yaml` starts the agent with English as its only language (`agent_languages: [en]`; a different choice saved in Agent settings, Languages, wins). Start the speech server with `.\scripts\start-speech-server.ps1` (add `-Bangla` to load the Bangla models too).

| Role | Model | Licence |
|---|---|---|
| Hearing the caller | `distil-medium.en` (faster-whisper); `small.en` is about 0.4 s faster and slightly less exact: change `$stt` in the script | MIT |
| The agent's voice | Kokoro 82M, American and British voices `af_heart` (default), `af_bella`, `am_michael`, `bf_emma` | Apache 2.0 |

Measured on this computer (GTX 1630), through the real LiveKit plugins: the voice's first audio is ready in **0.3 to 0.6 s**, hearing takes **0.8 to 0.9 s** per phrase, and 100% of the words came back on clean synthetic speech. Real accented phone English will do worse: test it with `tools/bakeoff` on your own recordings. Other hearing models measured the same way: base.en 0.26 s, small.en 0.46 s, distil-small.en 0.36 s, distil-medium.en 0.87 s. English is far faster than Bangla here because the English models are smaller. A call's total delay (end of speech wait, language model, first words) should come to roughly 2 to 3 seconds.

Choose the voice on Integrations, "Speech: self-hosted", Voice name (for example `am_michael`), or leave it empty for `af_heart`.


The agent can hear and speak through models you run yourself, so no audio goes to a cloud vendor. The project ships its own small speech server (`tools/speech_server`) that puts two open models behind the OpenAI audio API, and the agent uses it through the **Self-hosted (open source)** speech provider.

| Role | Model | Licence | Where it runs |
|---|---|---|---|
| Hearing the caller | Bangla Whisper, `IamSanjid/tugstugi_bengaliai-regional-asr_whisper-medium-ct2` (a faster-whisper conversion of the Bengali.AI competition model; `whisper-small-bn-ct2` from `livli/` is the faster, less exact alternative) | MIT (card) | GPU, int8 weights with float32 maths |
| The agent's voice | Coqui VITS Bangla voices `bangla-speech-processing/bangla_tts_female` and `..._male` | MIT (card) | GPU |

## What was measured (this computer: Ryzen 5 5600G, GTX 1630 4 GB, 8 GB RAM)
Through the real LiveKit plugins, on Bangla sentences of 4 to 6 seconds:
- **Voice:** the first audio is ready in **0.35 to 0.7 s** (14 times faster than real time on the GPU; on the CPU it was only 2 times faster, which lags).
- **Hearing:** **1.3 to 1.8 s** per utterance with the medium model (about 1.0 s with the small one). Whisper always works on a 30-second window, so the time does not shrink for short phrases.
- **Quality:** on the round trip (voice, then hearing) about 95% of the letters matched. That is a smoke test with the same family of voices, not an accuracy figure: measure real phone recordings with `tools/bakeoff`.
- What did **not** work on this GPU: the larger `large-v3-turbo` Bengali model took 3.4 s per utterance, and float16 maths was 2 to 8 times slower than int8 with float32 maths because this card has no tensor cores. A newer GPU (RTX 3060 or better) would cut the hearing time a lot; set `SPEECH_STT_COMPUTE=int8_float16` there.
- A call also spends time on the caller finishing speaking (about half a second, adjustable), on the language model, and on the first sentence of the reply. Expect a total of roughly 3 to 4 seconds from the caller stopping to the agent starting to speak: usable, not instant.

## Limits you should know
- **English is not spoken.** The Bangla voices cannot say Latin letters. An English-only sentence becomes a short pause (the server logs nothing and does not fail), and English words inside a Bangla sentence are dropped. Turn English off under Agent settings, Languages, so the agent answers only in Bangla, or give the English role a second voice later (for example Piper or Kokoro behind the same server).
- **Hearing English:** the Bengali model transcribes English speech poorly.
- Numbers and dates are spelled out in Bangla words by the agent before the voice reads them.
- Single GPU, one request at a time per model: it serves one call at a time well. For several simultaneous calls you need a bigger GPU or several servers.

## Install (Windows, what was done here)
1. `py -3.12 -m venv .venv-speech`, then in it: `pip install faster-whisper fastapi "uvicorn[standard]" python-multipart numpy soundfile "coqui-tts[codec]" six`, `pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu126` (the CUDA build, about 2.5 GB) and `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`.
2. Download the models into `.local/models/` (Hugging Face): `bangla_tts_female`, `bangla_tts_male`, `whisper-medium-bn-ct2` (about 1 GB each for the voices, 1.5 GB for the hearing model).
3. `.\scripts\start-speech-server.ps1` starts it on `http://127.0.0.1:8000/v1` (a minute to load). `python -m tools.speech_server.selftest` checks it and prints the timings above.
4. Console: Integrations, "Speech: self-hosted": both addresses `http://127.0.0.1:8000/v1`, voice `female` or `male`. Agent settings, Speech: choose Self-hosted for both. The local config already does the second part.
5. **Region for speech** (Agent settings, Speech) stays Bangladesh by default (bn-BD); it matters for the cloud providers, the open models here are Bangladeshi-trained either way.

## On the Ubuntu server
The same server runs there: create the environment the same way (`pip` needs no Windows-specific steps; CUDA libraries come from the pip packages or the system), put the models in a folder, and run `python -m tools.speech_server.server` as a systemd service with `SPEECH_STT_MODEL_DIR` and `SPEECH_TTS_VOICES` set as in `scripts/start-speech-server.ps1`. A GPU is needed for the delay above: on a CPU-only server the voice runs at about twice real time and hearing takes 8 s or more, which is too slow for calls. Not yet run on Ubuntu.

## Other open options considered
[Speaches](https://speaches-ai.github.io/speaches) (MIT) serves faster-whisper through the same API and is in `deploy/ubuntu/docker-compose.yml` as an optional service; it has no Bangla voice. Models with non-commercial or unclear licences (some research voices, A2TTS-Bengali marked "Restricted", the GPL SourceForge project) were not used.
