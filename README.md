# VDVC cloud demo v2 — Vehicle Dynamics Voice Control, speech to speech

A cloud demonstrator of the Vehicle Dynamics Voice Control chain, rebuilt to follow the reference
architecture (Android app → Kinesis Video Streams WebRTC → gateway → Amazon Nova 2 Sonic, with
Claude Sonnet for complex decisions → tool2can-MCP on the CCU → CAN):

**driver's voice → Android app / Android Auto → WebRTC (GSM) → gateway → Nova 2 Sonic (speech ↔ speech)
→ tool call → WebRTC data channel → CCU tool2can-MCP → CAN → ESP → result spoken back**

There is no transcription step and no web front end any more: Nova 2 Sonic listens to the audio
stream and answers with speech. Tool calls run on the vehicle side. The CCU and the ESP are
still simulated on AWS Graviton with a virtual CAN bus and the CAN UI.

```mermaid
flowchart LR
  subgraph Car["Car / phone"]
    APP["VDVC Voice app<br/>Kotlin, Android Auto screen<br/>mic + speaker (car via Bluetooth)"]
  end
  subgraph AWS["Your AWS account"]
    KVS["Kinesis Video Streams<br/>signaling: vdvc-voice, vdvc-vehicle<br/>(SDP/ICE, TURN)"]
    COG["Cognito<br/>user pool + identity pool"]
    subgraph GWI["EC2 t4g.small · Docker, host network"]
      GW["gateway_server.py --kvs<br/>WebRTC MASTER · session · audio relay<br/>tool tunnel · prompts + tools"]
    end
    subgraph TYO["Bedrock (ap-northeast-1 or eu-north-1)"]
      SONIC["Nova 2 Sonic<br/>speech ↔ speech"]
      SONNET["Claude Sonnet<br/>consult_reasoner"]
    end
    subgraph CCUI["EC2 t4g.small · CCU simulator"]
      V2C["v2c-pipeline<br/>WebRTC VIEWER"] --> MCP["tool2can-MCP<br/>:8765 loopback"]
      MCP <-->|"vcan0 · 0x3A0/0x3A1/0x3A2"| ESP["ESP simulator"]
      CANUI["CAN UI :8080"]
    end
  end
  APP -->|"1 · sign-in, AWS credentials"| COG
  APP -->|"2 · signaling (SDP/ICE)"| KVS
  GW -->|signaling| KVS
  V2C -->|signaling| KVS
  APP <-->|"3 · WebRTC: Opus audio + data channel"| GW
  GW <-->|"bidirectional stream"| SONIC
  GW -->|"Converse"| SONNET
  GW <-->|"WebRTC data channel: tool calls / results / state"| V2C
```

| v1 (branch `v1-web`) | v2 (this version) |
|---|---|
| Browser web app (CloudFront, S3) | Android app with an Android Auto screen |
| Amazon Transcribe → text → Nova Lite (Lambda) | Nova 2 Sonic speech-to-speech; Claude Sonnet as reasoner |
| API Gateway + Lambda + DynamoDB | Gateway container on EC2 (WebRTC master, like the reference) |
| AWS IoT Core MQTT → CCU bridge | KVS WebRTC data channel → v2c-pipeline → tool2can-MCP |
| Text reply in the browser | Spoken reply in the car (Bluetooth hands-free or phone speaker) |

The CAN layer (DBC, CRC/alive counter, safety gate, ESP simulator, CAN UI) is unchanged.

## What's in the repo

| Path | What it is |
|---|---|
| `specs/` | **Single source of truth.** Functions, presets, CAN DBC, VSS overlay, voice tool schema, Sonic and reasoner prompts, WebRTC data-channel protocol |
| `android/` | Kotlin app: Cognito sign-in (password + TOTP), KVS WebRTC viewer, foreground microphone service, Android Auto (Car App Library) screen |
| `gateway/` | Python gateway (aiortc): KVS master on both channels, Nova 2 Sonic session, tool routing, Claude Sonnet reasoner, Dockerfile, installer |
| `ccu/` | Runs on Graviton: tool2can-MCP server, v2c-pipeline (WebRTC viewer), CAN bridge, ESP simulator, CAN UI, systemd units |
| `shared/` | `kvs_signaling.py`: SigV4-presigned KVS signaling client used by gateway and CCU |
| `infra/` | AWS CDK (TypeScript), checked with cdk-nag at synth time |
| `scripts/` | Operator scripts: preflight, deploy cleanup, users, app config, self-test, logs, stop/start, CAN UI |
| `docs/` | Architecture, AWS architecture, setup and test guide, Android app, security, demo script, future setup |

## Quick start (AWS CloudShell)

```bash
git pull                      # in ~/race_ai_assist_demo
make setup-deploy             # npm packages for CDK
make preflight                # Bedrock models, KVS, quotas (read-only, see docs)
make deploy                   # ~10 min; first removes the v1 IoT certificate
make selftest                 # gateway: Nova 2 Sonic speaks, reasoner answers, CCU connected
make app-config               # one JSON line for the Android app
```

Then install the APK from the latest CI run (artifact **vdvc-voice-debug-apk**), paste the
configuration, sign in with your existing user (same password and authenticator code as v1),
and press **Talk**. Full procedure, Android Auto and DHU testing: [docs/setup-guide.md](docs/setup-guide.md).

Say, for example: *"Set traction control to six"* · *"A bit more steering response"* · *"Wet track setup"* ·
*"Switch ESP off"* → *"Confirm"* · *"The car pushes wide in slow corners, what should I change?"* (Claude Sonnet).

Done for the day: `make stop` (only the disks are billed while stopped). Next day: `make start`.

## Tests

```bash
make install && make test
```

- `ccu/tests`: tool2can over virtual CAN (the five demo commands, confirmation, speed gate, undo), MCP server, tool tunnel, CAN UI.
- `gateway/tests`: KVS presign vector (cross-checked with botocore), Nova Sonic event shapes and output parsing,
  reasoner fallback, and an **end-to-end loopback over real WebRTC**: phone → gateway → CCU v2c-pipeline →
  tool2can-MCP → CAN → ESP → result and audio back to the phone (KVS and Sonic replaced by in-memory fakes).
- `infra/test`: IAM boundaries (phone = viewer on the voice channel only, gateway = only master), no inbound
  security group rules, IMDSv2, Bedrock permissions; plus cdk-nag on synth.
- `android/`: SigV4 unit tests with the same vectors; CI builds the debug APK.

## Docs

- [Architecture](docs/architecture.md) — components, sequence, latency budget, mapping to the reference setup
- [AWS architecture](docs/aws-architecture.md) — resources, IAM, regions, costs, isolation
- [Setup and test guide](docs/setup-guide.md) — upgrade from v1, deploy, test on phone / DHU / in the car
- [Android app](docs/android-app.md) — structure, build, Android Auto
- [Security](docs/security.md) · [Demo script](docs/demo-script.md) · [Future setup](docs/future-setup.md)
