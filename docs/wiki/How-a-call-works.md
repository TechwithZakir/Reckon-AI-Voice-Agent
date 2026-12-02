# How a call works

```
caller ── phone carrier ── LiveKit SIP ── LiveKit room ── agent worker ── language model
                                              │               │
                                      speech to text    tools: CRM, knowledge base, SMS
                                      text to speech
```

1. The carrier delivers the call to LiveKit's SIP service, which puts the caller in a room. The worker joins the room.
2. Speech to text turns what the caller says into text; the language model decides what to say and which tools to use; text to speech speaks the answer. Numbers and dates are spelled out as they are spoken.
3. The settings in force are those saved when the call started (opening hours, languages, limits). Calls in progress finish on the version they started with.

## Safety rules the code enforces (and the tests prove)
1. **Verification first.** Customer data and any change need a code sent by SMS and read back by the caller.
2. **Idempotent writes.** Every CRM write carries the call id, so a replay never duplicates.
3. **Ownership checks.** Every id the model produces is checked against the verified customer.
4. **Confirmed writes only.** A change needs a read-back and an explicit yes, with at most three writes per call.
5. **Python computes numbers.** The model phrases from facts it is given; transcripts and facts are data, not instructions.
6. **Suggestions never save.** AI wrap-ups, review scores and drafts need a person's approval.
7. **Outbound calls obey the dial policy.** Unknown numbers are restricted (no account details), and calling hours, daily limits and do-not-call lists apply.

## When a person takes over
Hard triggers (legal threats, safety, fraud, repeated misunderstanding, very upset caller, a tool that keeps failing) send the call to a person with one fixed line, no model involved. Outside opening hours the agent can take a callback, play a closing message, or hand over, as you choose. A kill switch routes every new call to humans.
