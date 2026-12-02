# Reckon AI Voice Agent

*Developed by [Reckon Technologies Ltd.](https://www.reckon.tech)*

An AI voice agent that answers your company's phone line in English (phase 1) and Bangla (phase 2), checks who is calling, answers from your own data and knowledge base, and hands over to a person when it should. A web console lets your team run it: watch calls, review them, change how the agent behaves, and manage numbers, keys and people.

![Dashboard](../screenshots/dashboard.png)

## Where the project stands
- **Built and tested:** the agent, the console, the built-in CRM, per-person accounts, call recording, cost and satisfaction figures, phone-line management, self-hosted LiveKit and open-source speech. About 590 automated tests pass, plus three browser test suites.
- **Not yet done:** a real call. Nothing has run against a real phone carrier, a real language-model key, a production server or real callers. Everything outside your own computer was tested with fakes or mocks. See [Status and what is missing](Status-and-what-is-missing).

## Pages of this wiki
| Page | What it covers |
|---|---|
| [Getting started](Getting-started) | Run it on your computer in a few minutes |
| [The console](The-console) | Every page of the web console, with screenshots |
| [How a call works](How-a-call-works) | The call flow and the safety rules |
| [Speech: open source](Speech-open-source) | Self-hosted hearing and voice, measured on a real GPU |
| [Telephony and LiveKit](Telephony-and-LiveKit) | Self-hosted LiveKit, SIP, carriers |
| [Recording](Recording) | Where call audio is kept |
| [Deploy on Ubuntu](Deploy-on-Ubuntu) | The production layout |
| [Security](Security) | Accounts, keys, what is checked on every call |
| [Status and what is missing](Status-and-what-is-missing) | What only you can supply |

The project site (`docs/index.html`) shows the same story as a landing page, and the repository's `docs/` folder holds the longer guides these pages summarise.
