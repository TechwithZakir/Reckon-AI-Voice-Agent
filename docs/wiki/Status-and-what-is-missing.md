# Status and what is missing

## Built and tested
- The agent (prompt, tools, safety rules), text and voice tests, escalation, after-hours handling.
- The console (all pages above), per-person accounts, audit log, versioned settings, integrations with encrypted keys and connection tests.
- Built-in CRM on Postgres; knowledge base; analytics, cost and satisfaction figures; call recording and playback; phone-line management with failover.
- Self-hosted LiveKit and open-source speech (English phase 1, Bangla ready).
- Packaging for Ubuntu (scripts and Docker files). About 590 Python tests and three browser suites pass.

## Not yet done (needs something from you)
| What | Why |
|---|---|
| A language-model key | The agent cannot reply without one |
| A real call | Nothing has run against a phone carrier, a real caller or a production server |
| A phone carrier (SIP trunk) | Real inbound and outbound calls |
| An SMS gateway | Verification codes cannot reach callers without it |
| Real phone recordings | To choose speech models on measured accuracy (`tools/bakeoff`) |
| A GPU server | The open-source speech needs a GPU; the planned cloud region is Mumbai |
| Legal decisions | Calling hours, recording consent and wording, retention periods |
| An identity provider | Optional: staff sign-in through your company directory |

Frappe and Salesforce synchronisation is built, tested against mocks, and switched off until you want it.

The detailed list, with the command that checks each item, is `docs/DECISIONS-NEEDED.md`.
