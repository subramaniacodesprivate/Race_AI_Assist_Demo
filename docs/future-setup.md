# Future setup

v2 already matches the reference data flow (phone → KVS WebRTC → gateway → Nova 2 Sonic /
Claude Sonnet → tool2can-MCP → CAN). These are the next steps, ordered by value.

```mermaid
flowchart LR
  HU[Head unit<br/>mic + speaker] <-->|Android Auto / USB| APP[VDVC Voice app]
  APP <-->|GSM · KVS WebRTC| GW[Gateway<br/>ECS on EC2, host network]
  GW <--> SONIC[Nova 2 Sonic]
  GW --> SONNET[Claude Sonnet<br/>+ RAG / knowledge graph]
  APP <-->|Wi-Fi Direct · MCP| CCU[Real CCU<br/>tool2can-MCP]
  CCU -->|CAN FD| ESP[ESP]
  CCU -.->|offline| EDGE[On-board assistant<br/>same MCP tools]
```

| Step | What changes | What stays |
|---|---|---|
| **Wake word** "Hey Jarvis" on the phone (openWakeWord / Porcupine) starts the WebRTC session | app only | gateway, tools |
| **Car microphone via Android Auto** (`CarAudioRecord`) instead of Bluetooth hands-free | app: custom WebRTC audio input | everything else |
| **Gateway on ECS** (EC2 launch type, `networkMode: host`, Elastic IP) like the reference | CDK: ECS cluster + service instead of a systemd unit; the same container image | code |
| **Region eu-north-1** to share the counterparts' setup | `bedrockRegion` in `cdk.json` | code |
| **Real CCU**: v2c-pipeline + tool2can-MCP on the vehicle, phone ↔ CCU over Wi-Fi Direct | CCU runtime; the phone relays tool calls (dashed "MCP" link in the Miro board) or the CCU keeps its own cloud link | tool schema, MCP tools, DBC |
| **CAN FD** (`canfd1`, frames 0x7AA cyclic 2 s / 0x7AB) | DBC / ARXML, payload size, E2E profile | tool2can interface |
| **Telemetry + GPS triggers / pace notes** | CCU publishes 0x3A2-style state; gateway or a Lambda checks geofences and injects `textInput` events into the Sonic session | voice path |
| **Knowledge graph / RAG** for the reasoner | Bedrock Knowledge Base queried in `reasoner.py` | Sonic tool `consult_reasoner` |
| **IoT credentials for the CCU** (X.509 / mTLS via the IoT credentials provider) instead of the EC2 role | CCU auth to KVS | channels, IAM actions |
| **Offline / edge assistant** using the same tool2can-MCP tools | new on-board client | MCP server |

## Contracts to keep stable

- `specs/llm/tools.json` (names, schemas, `target`), `specs/webrtc/README.md` (data-channel messages and
  result statuses), `specs/can/vdvc.dbc`, `specs/functions.json`.
- The safety gate stays on the CCU (tool2can → Bridge), whatever model or client calls the tools.
