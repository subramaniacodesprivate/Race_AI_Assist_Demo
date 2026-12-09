# Future setup: Android app ↔ LLM / AiBox ↔ CCU ↔ ESP (next scope)

This is **not** built yet. This document shows how the current repo is prepared for it, so the migration replaces components without redesigning the contracts.

```mermaid
flowchart LR
  HU[AMG head unit<br/>mic + speaker] <-->|Android Auto| APP[Smartphone app]
  APP -->|online: GSM| AWS[AWS: Transcribe + Bedrock<br/>same Lambda logic]
  APP -->|offline: USB| AIBOX[AiBox<br/>edge ASR + small LLM]
  AWS -->|MQTT vdvc/v1/ccu/cmd| CCU[CCU<br/>V2C pipeline]
  AIBOX -->|Ethernet, same cmd JSON| CCU
  CCU -->|CAN FD| ESP[ESP]
```

## What stays the same

| Contract | Today | Future |
|---|---|---|
| LLM tool schema (`specs/llm/tools.json`) | Bedrock in Lambda | Same schema for Bedrock **and** the AiBox model (constrained decoding to this JSON schema) |
| Planner + validation (`backend/api/vdvc_api/planner.py`) | Lambda | Same module, reused on the AiBox (pure Python, no AWS dependency) |
| Command JSON (`specs/mqtt/schemas/cmd.v1.schema.json`) | MQTT from IoT Core | MQTT from IoT Core (online) and from the AiBox over Ethernet (offline) |
| CCU gate + DBC encoding (`ccu/vdvc_ccu/bridge.py`) | Python on Graviton | Port to the CCU target (C++/Rust, or keep Python on a Linux CCU) |
| CAN signals (`specs/can/vdvc.dbc`) | Classic CAN, 8 bytes | CAN FD (up to 64 bytes): per-corner parameter sets, more parameters |

## Migration steps

1. **Command arbitration on the CCU.** Add a `source` priority (offline, online), keep the `cmd_id` de-duplication across both paths, and add a short "first valid command wins" window. The bridge already de-duplicates and supersedes.
2. **AiBox service.** A local MQTT broker (or a direct socket) on the AiBox, publishing the same `vdvc.cmd.v1` JSON to the CCU. Reuse `rules.py` as an instant fallback and `planner.py` for validation.
3. **Android app.** Car App Library template app (the "AMG Assistent" screen), audio via `CarAudioRecord`, online path to the same API (`/v1/voice-commands`) using Cognito sign-in, offline path via USB to the AiBox.
4. **CAN FD.** Extend the DBC (or move to ARXML), raise payload size, and keep the alive counter/CRC (move to a real E2E profile, e.g. P04/P05/P11 as required).
5. **VSS + KUKSA (optional).** Run a KUKSA databroker on the CCU with the `vss2dbc` / `dbc2vss` mapping from `specs/vss/vdvc-overlay.vspec`. The bridge then writes VSS target values instead of encoding CAN itself.

## Enhancements this cloud demo can host first

| Enhancement | Cloud-side building block |
|---|---|
| AI tuning of more parameters | Extend `functions.json` + DBC; the LLM tool enum and the UI pick them up after `make sync` |
| GNSS corner-specific settings | Add `ESP_VehicleState` GNSS signals; a corner map in DynamoDB; the CCU applies a per-corner profile on geofence entry |
| Driving-style analysis (TPA) | Stream 0x3A2 (speed, yaw) as telemetry via IoT Core → Kinesis/Timestream; compute metrics deterministically; Bedrock explains them |
| Setup recommendations | New tool `recommend_setup`, always confirmed by the driver before it becomes a `set_levels` command |
