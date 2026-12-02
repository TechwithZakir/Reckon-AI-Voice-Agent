# Speech bake-off

Goal: choose one speech vendor for Bangla, English and Banglish phone calls, using numbers instead of demos.

## What you record (a person does this, not the code)
100 short utterances, 3 to 8 seconds each, spoken by at least 4 different people, **over a real phone call** (8 kHz, compressed), some with background noise.

| Group | Count | Content |
|---|---|---|
| `bn` | 50 | Bangla: order status, booking, complaint, policy questions, digits (phone numbers, order numbers, OTP codes), dates and amounts |
| `en` | 30 | English: the same intents, Bangladeshi accent |
| `banglish` | 20 | Mixed, as callers actually speak: "amar order ta kothay?", "delivery address ta change kora jabe?" |

Save the audio next to `manifest.csv`. Columns: `id,lang,audio,text`. `text` is exactly what was said, written in the script it would be written in
(Bangla in Bangla script, Banglish as spoken). See `manifest.example.csv`.

## Run
1. Add the candidate vendors to `providers.py` (key and SDK per vendor).
2. `python -m tools.bakeoff.run --manifest tools/bakeoff/manifest.csv --stt a,b --tts a,b --out out/bakeoff`
3. Open `out/bakeoff/report.md`. For TTS, a native speaker fills in `listening_sheet.csv` (naturalness 1 to 5 and mispronounced words).

## What to decide on
- **STT:** word error rate on `bn` and `banglish` first (English is easier), digit accuracy, first-word latency p95 under 400 ms.
- **TTS:** first-byte latency p95, native-speaker naturalness, and how digits, amounts and dates sound after `agent/speech/text_normalizer_bn.py`.
- Then fill `agent/speech/stt.py` and `tts.py` (one branch each) and note the result in the plan.

Error rates are pooled per group (total edits over total reference words). Case, punctuation, the danda and Bangla versus Western digits are ignored when comparing.
