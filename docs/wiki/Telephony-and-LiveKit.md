# Telephony and LiveKit

## Self-hosted LiveKit
LiveKit carries every call. You run it yourself.
- **On your computer (testing):** the LiveKit server runs on Windows as one program, started with `.\scripts\start-livekit-local.ps1`. Windows has no SIP or recording service, so use it for browser voice tests.
- **On Ubuntu (production):** LiveKit, its SIP bridge, Egress (recording) and Redis run in Docker with host networking: `deploy/ubuntu/docker-compose.yml`. See [Deploy on Ubuntu](Deploy-on-Ubuntu).

## Real phone calls
Real calls need a SIP trunk from a carrier that may legally serve you. In Bangladesh the licence for this is the IP telephony (IPTSP) licence from BTRC, so choose a licensed provider and check BTRC's current rules. Ask each provider for local numbers, IP or username authentication, G.711 audio, their source addresses (they go in your firewall), permission for AI-placed outbound calls, and a second trunk for failover.

Enter the carrier line under **Numbers and routing** and press **Apply to LiveKit**: the console creates the trunks through LiveKit's API. Outbound lines have a priority and fail over in order; a line can be taken out of service (calls then refuse politely) and the health of each line is shown from SIP status codes.

![Numbers and routing](../screenshots/numbers-and-routing.png)

## Test without a phone line
**Try the agent, Voice test from this browser** creates a LiveKit room, sends the agent into it and joins you by microphone. Dry run is on by default, so nothing is saved.

Checklist for the first real calls: `docs/telephony-test.md`.
