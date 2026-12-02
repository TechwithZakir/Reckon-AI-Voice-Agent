# Recording

Switch it on under **Agent settings, Recording and survey**. LiveKit Egress records each call's audio (mixed, audio only, Ogg). Choose where it is kept on **Integrations, Call recording storage**:

| Storage | Notes |
|---|---|
| A bucket | AWS S3, Cloudflare R2, MinIO, DigitalOcean Spaces, or Google Cloud Storage through its S3-compatible address with an HMAC key |
| A folder on the server | LiveKit Egress must write to the same folder (same machine or a shared volume) |

Google Drive is not offered: LiveKit Egress cannot write to it.

QA reviewers and above play a recording from the call page through a 15-minute signed link; each listen is audited. Recordings are deleted after `retention.audio_days` (default 90) by `python -m agent.retention`. The agent says the call is recorded whenever recording is on.

**Consent.** Recording-law sources say Bangladesh needs every party's consent, but that is unofficial and unverified. Have Bangladeshi counsel confirm the wording and the retention periods before you record real callers.

Not yet run against a real Egress service or bucket; the signing is checked against Amazon's published test vector.
