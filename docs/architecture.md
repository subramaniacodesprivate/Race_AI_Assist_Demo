# Architecture (v2: speech to speech)

This version follows the architecture our counterparts run today (meeting notes and Miro board),
with two adaptations for a personal AWS account and a demo without the real CCU:

1. **Audio comes from our own Android app** on the phone (with an Android Auto screen), not from the
   Jabra/ALSA path on the CCU. The phone reaches AWS over GSM.
2. **The CCU is simulated on EC2** (Graviton, virtual CAN, ESP simulator, CAN UI), so the tool-call
   path from the cloud to the CCU runs over a WebRTC data channel on a second signaling channel.

## Components

| Component | Where | Role | Reference setup |
|---|---|---|---|
| VDVC Voice app | Phone, Android Auto | Sign-in, WebRTC **viewer** on `vdvc-voice`: mic up, assistant voice down, data channel for transcripts/state; car screen with Talk/Stop | v2c Android app on the HMI (USB) |
| KVS signaling | AWS (stack region) | Brokers SDP offers/answers and ICE candidates; hands out TURN credentials | "Anmeldung & Signaling" (eu-central-1) |
| Gateway (`gateway_server.py --kvs`) | EC2 t4g.small, Docker with host networking | WebRTC **master** on both channels, session management, audio relay, tool tunnel, prompts and tool definitions | ECS on EC2, host networking, Elastic IP (eu-north-1) |
| Amazon Nova 2 Sonic | Bedrock, `bedrockRegion` | Speech-to-speech: turn-taking, barge-in, tool use, spoken answer | same |
| Claude Sonnet (`consult_reasoner`) | Bedrock, global profile | Complex decisions: handling problems in the driver's words, recommendations, summaries | "Complex Decision / Consult_Reasoner" |
| v2c-pipeline | CCU (EC2) | WebRTC **viewer** on `vdvc-vehicle`; relays tool calls to tool2can-MCP; publishes vehicle state | v2c-Pipeline (also carries audio there) |
| tool2can-MCP | CCU (EC2) | MCP server: validates tools, resolves relative changes, confirmation hold, encodes CAN, waits for the ESP status | Tool-Handler / CAN-Mapper → tool2can-MCP |
| ESP simulator + CAN UI | CCU (EC2) | 0x3A0 request → 0x3A1 status, 0x3A2 vehicle state; trace UI | ESP on vehicle bus / `canfd1` |

## One voice command, end to end

```mermaid
sequenceDiagram
  autonumber
  participant D as Driver
  participant A as App (phone / Android Auto)
  participant K as KVS signaling
  participant G as Gateway (master)
  participant S as Nova 2 Sonic
  participant C as CCU v2c-pipeline
  participant M as tool2can-MCP
  participant E as ESP (vcan0)
  Note over C,G: at boot: CCU joins vdvc-vehicle as viewer, data channel stays open
  D->>A: tap Talk (phone or car screen)
  A->>A: Cognito refresh token → AWS credentials (viewer role)
  A->>K: presigned WSS, SDP offer (incl. TURN candidates)
  K->>G: offer
  G->>S: sessionStart, promptStart (voice, 6 tools), system prompt + current levels
  G->>K: SDP answer
  A-->>G: DTLS/SRTP (direct or via TURN)
  D->>A: "Set traction control to six"
  A->>G: Opus 48 kHz
  G->>S: LPCM 16 kHz chunks (32 ms)
  S->>G: textOutput (driver transcript), toolUse adjust_vehicle_dynamics
  G->>C: data channel: tool_call
  C->>M: MCP call_tool
  M->>E: 0x3A0 VDVC_Request (TrcCtrlLvlReq 6, seq, alive, CRC)
  E->>M: 0x3A1 VDVC_Status (AppliedSeqId = seq, level 6)
  M->>C: {"status":"applied","changed":{"traction_control":[4,6]}}
  C->>G: tool_result (+ new state)
  G->>S: toolResult
  S->>G: audioOutput 24 kHz "Traction control is now six."
  G->>A: Opus + data channel (transcript, tool, state)
  A->>D: car speakers / phone speaker; car screen updates
```

## Why these choices

- **Speech to speech instead of ASR → LLM → TTS.** Nova 2 Sonic does turn detection, interruption
  (barge-in) and tool calls inside one stream. Simple commands stay well under a second from end of
  speech to the start of the answer; the tool round trip through WebRTC and CAN adds ~50–150 ms
  (measured 45 ms in the local loopback test, plus the network RTT to the gateway).
- **Claude Sonnet only when needed.** Sonic decides when to call `consult_reasoner` (prompted for
  problems in the driver's own words, "why" questions, multi-parameter recommendations, summaries).
  Sonic says a short filler ("let me check with engineering") while Sonnet thinks (3–5 s), then
  speaks the advice and asks before applying it. If Sonnet is not enabled in the account, the gateway
  falls back to Nova Lite automatically.
- **Tool tunnel over WebRTC, MCP on the CCU.** The cloud never encodes CAN. The gateway forwards Sonic's
  tool call unchanged; the CCU's tool2can-MCP owns validation, relative arithmetic, the confirmation
  hold and the deterministic safety gate (ESP off only below 60 km/h, with confirmation). The same MCP
  server could serve an offline, on-board assistant later.
- **Two signaling channels.** IAM separates them: the phone can only be a viewer on `vdvc-voice`, the
  CCU only on `vdvc-vehicle`, the gateway is the only master. A phone cannot pretend to be the vehicle.
- **Gateway on EC2 with host networking.** WebRTC needs many UDP ports; host networking avoids NAT
  inside the instance and lets the container use the instance role with IMDSv2 hop limit 1. The same
  container runs on ECS (EC2 launch type, `networkMode: host`) without changes — see future setup.

## Latency budget (typical, India ↔ Tokyo)

| Step | Time |
|---|---|
| Phone → gateway (GSM, TURN) | 30–80 ms one way |
| Gateway (Mumbai) → Bedrock Tokyo | ~60 ms one way |
| Nova 2 Sonic end-of-speech detection + first audio | ~500–800 ms |
| Tool tunnel + CAN round trip (gateway → CCU → ESP → back) | 50–150 ms |
| Claude Sonnet consult (only for complex questions) | +3–5 s, covered by a spoken filler |

## Data-channel protocol and specs

- `specs/webrtc/README.md` — channels, message types, tool result statuses.
- `specs/llm/tools.json` — the six tools; `target` says whether the CCU or the cloud answers.
- `specs/llm/system-prompt.md` — Sonic persona ("Jarvis"), semantics, confirmation rule.
- `specs/llm/reasoner-prompt.md` — Claude Sonnet: JSON answer with advice and at most three changes.
- `specs/can/vdvc.dbc`, `specs/functions.json`, `specs/presets.json` — unchanged from v1.

## What is intentionally not built (yet)

- Wake word ("Hey Jarvis") — the app uses Talk/Stop (phone or car screen). Sonic still handles turn-taking
  inside a session.
- Car microphone through the Android Auto projection (`CarAudioRecord`). The app uses the phone's
  communication audio, which Android routes to the car's hands-free microphone and speakers when the
  phone is connected over Bluetooth.
- Wi-Fi Direct / USB link to a real CCU and HMI. See [future setup](future-setup.md).
