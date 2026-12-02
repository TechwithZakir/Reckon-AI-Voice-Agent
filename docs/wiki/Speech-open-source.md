# Speech: open source on your own GPU

The project ships a small speech server (`tools/speech_server`) that puts open models behind the OpenAI audio API, so no audio goes to a cloud vendor. The agent uses it through the **Self-hosted (open source)** provider. Cloud providers (Azure, Google, Deepgram, OpenAI, ElevenLabs) remain available.

## Phase 1: English
| Role | Model | Licence |
|---|---|---|
| Hearing | `distil-medium.en` (faster-whisper) | MIT |
| Voice | Kokoro 82M: `af_heart` (default), `af_bella`, `am_michael`, `bf_emma` | Apache 2.0 |

## Phase 2: Bangla
| Role | Model | Licence |
|---|---|---|
| Hearing | A Bengali.AI competition Whisper medium, converted for faster-whisper | MIT (model card) |
| Voice | Coqui VITS Bangla voices (female and male) | MIT (model card) |

## Measured (GTX 1630 4 GB, through the real LiveKit plugins)
| | English | Bangla |
|---|---|---|
| Voice, first audio | 0.3 to 0.6 s | 0.35 to 0.7 s |
| Hearing a phrase | 0.8 to 0.9 s | 1.3 to 1.8 s |

Requests queue on one GPU: each extra simultaneous request adds about one hearing time. A call uses roughly 15% of this card in English, so about 3 calls fit comfortably (an estimate). Faster options and why: this card has no tensor cores, so int8 weights with float32 maths were fastest; on RTX 20 series or newer use `SPEECH_STT_COMPUTE=int8_float16`. The accuracy figures were measured on clean synthetic speech, not phone calls: measure real recordings with `tools/bakeoff`.

## Limits
- The Bangla voices cannot speak English (and the English voices cannot speak Bangla): the other language becomes a short pause.
- A CPU-only server is too slow for calls.
- Not yet run on Ubuntu or against real phone audio.

Full guide: `docs/OPEN-SOURCE-SPEECH.md`.
