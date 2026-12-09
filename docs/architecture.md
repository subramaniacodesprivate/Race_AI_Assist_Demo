# System architecture

## 1. Purpose and scope

The demo shows the current Vehicle Dynamics Voice Control chain fully in the cloud, with the vehicle side simulated:

| Real setup | Cloud demo |
|---|---|
| USB speakerphone on the CCU | Browser microphone (web app) |
| CCU streams audio to AWS | Browser streams audio to Amazon Transcribe |
| LLM on AWS | Amazon Bedrock (tool use) in a Lambda |
| AWS IoT Core MQTT to the CCU | Same, AWS IoT Core with an X.509 device identity |
| CCU (V2C pipeline) | Python bridge on EC2 Graviton (arm64), Amazon Linux 2023 |
| CAN bus to the ESP | Linux virtual CAN `vcan0` (SocketCAN) |
| ESP ECU | Python ESP simulator on the same instance |
| Frontend on the LAN | Web app (sliders, status, cancel) |

Out of scope for now: the offline path, the Android app, the AiBox (see [future-setup.md](future-setup.md)).

## 2. Components

```mermaid
flowchart TB
  subgraph Driver side
    MIC[Microphone] --> WEB[Web app]
    WEB --> SPK[Speech synthesis<br/>confirmation]
  end
  subgraph Cloud
    TR[Transcribe streaming]
    API[HTTP API + Lambda<br/>intent, plan, publish]
    LLM[Bedrock LLM<br/>tool use]
    IOT[IoT Core broker<br/>+ rules]
    DB[(DynamoDB<br/>commands, acks, state)]
  end
  subgraph "Vehicle (simulated on Graviton)"
    BR[CCU bridge<br/>gate + DBC encoder]
    BUS{{vcan0}}
    ESP[ESP simulator]
    CUI[CAN UI]
  end
  WEB -- PCM 16 kHz --> TR -- text --> WEB
  WEB -- transcript --> API --> LLM
  API -- cmd QoS1 --> IOT -- cmd --> BR
  BR -- ack/state --> IOT -- rules --> DB
  WEB -- poll ack/state --> API --> DB
  BR -- 0x3A0 VDVC_Request --> BUS --> ESP
  ESP -- 0x3A1 VDVC_Status, 0x3A2 ESP_VehicleState --> BUS --> BR
  BUS --> CUI
```

| Component | Runs on | Responsibility | Code |
|---|---|---|---|
| Web app | Browser, served by CloudFront | Sign-in, microphone, Transcribe stream, demo buttons, level bars, end-to-end trace, cancel, spoken confirmation | `frontend/` |
| API Lambda | Lambda (arm64) | Validate input; ask the LLM for one tool call; **validate** it; turn it into absolute levels; hold safety-relevant changes until confirmed; publish MQTT; serve command/ack/state | `backend/api/` |
| LLM | Amazon Bedrock | Interpret free speech into one of six tools. Never produces CAN data or arithmetic | `specs/llm/` |
| Rules interpreter | Same Lambda | Deterministic fallback with the same tool calls, so the demo works without model access | `backend/api/vdvc_api/rules.py` |
| IoT Core | AWS | MQTT broker, device auth (X.509), IoT rules that store acks and state | `infra/` |
| CCU bridge | EC2 Graviton | MQTT client; schema, duplicate and expiry checks; **deterministic safety gate**; DBC encoding with alive counter + CRC; cyclic send; matches ESP status to commands; acks | `ccu/vdvc_ccu/bridge.py` |
| ESP simulator | EC2 Graviton | Checks CRC/alive counter, enforces confirmation and speed rules, applies after 150 ms, reports status every 100 ms | `ccu/vdvc_ccu/esp_sim.py` |
| CAN UI | EC2 Graviton (127.0.0.1:8080) | Live trace: frame table, change events, byte-level frame anatomy, ESP panel, simulated speed control | `ccu/vdvc_ccu/can_ui.py` |

## 3. End-to-end sequence

```mermaid
sequenceDiagram
  autonumber
  participant D as Driver (web app)
  participant T as Transcribe
  participant A as API Lambda
  participant B as Bedrock
  participant I as IoT Core
  participant C as CCU bridge
  participant E as ESP sim
  D->>T: PCM 16 kHz stream (WebSocket, Cognito credentials)
  T-->>D: "set traction control to level six"
  D->>A: POST /v1/voice-commands (JWT)
  A->>B: Converse(tools, current levels, transcript)
  B-->>A: toolUse adjust_vehicle_dynamics{traction_control set 6}
  A->>A: validate tool call, plan absolute levels, safety check
  A->>I: publish vdvc/v1/ccu-sim-01/cmd (QoS1, seq, expires_at)
  A-->>D: cmdId, reply "Setting Traction Control from level 4 to 6."
  I->>C: cmd
  C->>C: schema, duplicate, expiry, ESP reachable, safety gate
  C->>I: ack received
  loop every 100 ms
    C->>E: 0x3A0 VDVC_Request (levels, ReqSeqId, counter, CRC)
    E->>C: 0x3A1 VDVC_Status (applied levels, AppliedSeqId)
  end
  E->>E: apply after 150 ms
  C->>I: ack applied (+ CAN ids, bytes, changed signals, latency)
  I->>A: IoT rule writes ACK# to DynamoDB
  D->>A: GET /v1/commands/{id} (polling)
  A-->>D: applied → bars update, "Applied. Traction Control is now 6."
```

## 4. Safety design (defence in depth)

The LLM is treated as untrusted input. Five layers stand between speech and the bus:

1. **Tool schema.** The LLM can only call six tools with enumerated functions and integer values 0–10. It never sees CAN IDs.
2. **Lambda validation.** `planner.validate_tool_call` rejects unknown tools, unknown functions, out-of-range or non-integer values. Relative changes are computed and clamped by code, not by the LLM.
3. **Confirmation hold.** A change below the confirmation threshold (ESP stabilization or traction control below 1) is not published. It waits up to 20 s for "confirm" from the same user.
4. **CCU gate (deterministic, on the vehicle side).** Schema, duplicate `cmd_id`, `expires_at_ms`, ESP reachable, confirmation flag, and a speed limit for switching ESP off (60 km/h, set from the CAN UI).
5. **ESP checks.** CRC and alive counter, range, confirmation bit, speed. Rejections are reported in `VDVC_Status.RejectReason`.

The driver is only told "applied" when the **ESP status frame** shows the new levels with the matching sequence id, not when the request was sent.

## 5. Message contracts

| Contract | File |
|---|---|
| Functions, ranges, signal names, safety thresholds | `specs/functions.json` |
| CAN frames and signals | `specs/can/vdvc.dbc`, matrix in `specs/README.md` |
| VSS mapping (future KUKSA databroker) | `specs/vss/vdvc-overlay.vspec` |
| MQTT topics and payloads | `specs/mqtt/asyncapi.yaml`, `specs/mqtt/schemas/*.json` |
| LLM tools and prompt | `specs/llm/tools.json`, `specs/llm/system-prompt.md` |
| Presets | `specs/presets.json` |

Change a contract in `specs/`, run `make sync test`, and every component picks it up.

## 6. Latency budget (typical, to be measured)

| Step | Typical |
|---|---|
| End of speech → final transcript (Transcribe streaming) | 0.3–0.8 s |
| API + Bedrock tool call | 0.5–2 s (rules mode: < 50 ms) |
| Lambda → IoT Core → CCU | 50–200 ms |
| CAN request → ESP applied (simulated 150 ms + 100 ms cycle) | 150–300 ms |
| Ack → DynamoDB → web app poll (300 ms) | 100–400 ms |

The web app's trace panel and the `latency_ms` fields in each ack show the measured values.

## 7. Failure handling

| Situation | Behaviour |
|---|---|
| CCU offline when a command is sent | Not queued (clean session). The web app times out after 12 s; the state pill shows "offline" |
| Late MQTT delivery after reconnect | CCU drops it (`expires_at_ms`, 10 s) and acks `expired` |
| QoS 1 duplicate | CCU ignores the repeated `cmd_id` |
| ESP silent > 500 ms | CCU rejects new commands ("ESP not reachable") |
| ESP rejects | Ack `rejected` with the reason; CCU goes back to requesting the applied levels |
| No ESP status within 1.5 s | Ack `timeout`; request reverts to the applied levels |
| Newer command while one is pending | Older one acked `cancelled` (superseded) |
| Cancel | New command restoring the levels before the target command; target acked `cancelled` |
| Bedrock unavailable / no access | Lambda falls back to the rules interpreter and labels it in the trace |
