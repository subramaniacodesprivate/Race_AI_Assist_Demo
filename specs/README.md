# Specs: single source of truth

| File | Used by | Purpose |
|---|---|---|
| `functions.json` | tool2can-MCP (CCU), ESP simulator, gateway | Function catalogue: ids, display names, CAN signal names, VSS paths, defaults, safety thresholds |
| `presets.json` | tool2can-MCP | Named setups (dry_track, wet_track, street) |
| `can/vdvc.dbc` | tool2can-MCP, ESP simulator, CAN UI | CAN frames and signals |
| `vss/vdvc-overlay.vspec` | (future) KUKSA databroker + CAN provider | VSS overlay with `vss2dbc` / `dbc2vss` mapping |
| `llm/tools.json` | gateway → Nova 2 Sonic (`toolConfiguration`), tool2can-MCP | Tool definitions; `target` says who answers (CCU or cloud) |
| `llm/system-prompt.md` | gateway → Nova 2 Sonic | System prompt: persona, function semantics, confirmation rule |
| `llm/reasoner-prompt.md` | gateway → Claude Sonnet | System prompt for `consult_reasoner` |
| `webrtc/README.md` | gateway, CCU v2c-pipeline, Android app | KVS signaling channels and the data-channel message protocol |

`scripts/sync-specs.sh` copies this folder into `gateway/specs` and `ccu/specs` (git-ignored) so each deployable package is self-contained. Tests always read this folder directly.

## Signal matrix

Byte order: Intel (little endian). Unsigned unless stated. All frames are 8 bytes, sent cyclically every 100 ms.

### 0x3A0 VDVC_Request (CCU → ESP)

| Signal | Start bit | Length | Range | Meaning |
|---|---|---|---|---|
| BalanceLvlReq | 0 | 4 | 0–10 | Requested balance level |
| BrkBalLvlReq | 4 | 4 | 0–10 | Requested brake balance level |
| StrRespLvlReq | 8 | 4 | 0–10 | Requested steering response level |
| TrcCtrlLvlReq | 12 | 4 | 0–10 | Requested traction control level |
| EspStabLvlReq | 16 | 4 | 0–10 | Requested ESP stabilization level (0 = off) |
| EspOffConfirmed | 20 | 1 | 0–1 | Driver confirmed a change below the threshold |
| ReqSeqId | 24 | 8 | 0–255 | Command sequence id (0 = initial mirror of ESP status) |
| ReqAliveCtr | 48 | 4 | 0–15 | Alive counter, +1 per frame |
| ReqCRC | 56 | 8 | 0–255 | CRC-8 SAE J1850 over Data ID 0x03A0 + bytes 0–6 |

### 0x3A1 VDVC_Status (ESP → CCU)

| Signal | Start bit | Length | Range | Meaning |
|---|---|---|---|---|
| BalanceLvlSts … EspStabLvlSts | 0 … 16 | 4 each | 0–10 | Applied levels (same layout as the request) |
| AppliedSeqId | 24 | 8 | 0–255 | Last applied ReqSeqId |
| EspState | 32 | 2 | 0–3 | Init, Active, Degraded, Fault |
| RejectReason | 34 | 3 | 0–5 | None, OutOfRange, CrcError, AliveCounterError, NotConfirmed, VehicleStateNotAllowed |
| RejectedSeqId | 40 | 8 | 0–255 | ReqSeqId of the last rejected request |
| StsAliveCtr | 48 | 4 | 0–15 | Alive counter |
| StsCRC | 56 | 8 | 0–255 | CRC-8 SAE J1850 over Data ID 0x03A1 + bytes 0–6 |

### 0x3A2 ESP_VehicleState (ESP → CCU)

| Signal | Start bit | Length | Scale | Range | Meaning |
|---|---|---|---|---|---|
| VehicleSpeed | 0 | 16 | 0.01 km/h | 0–655.35 | Used by the CCU gate (ESP off only below 60 km/h) |
| YawRate | 16 | 16 (signed) | 0.01 °/s | ±327 | Placeholder for future driving-style analysis |
| VehStAliveCtr | 48 | 4 | | 0–15 | Alive counter |
| VehStCRC | 56 | 8 | | 0–255 | CRC-8 over Data ID 0x03A2 + bytes 0–6 |

The E2E protection resembles AUTOSAR profile 1 (CRC-8 SAE J1850, 4-bit alive counter) but is a simplified demo implementation, not a certified one.

## Changing a contract

1. Edit the file here (for example, add a function to `functions.json` plus its signals in the DBC and VSS overlay, and the enum in `llm/tools.json`).
2. Add the function to the enum in `ccu/vdvc_ccu/mcp_server.py` (`FunctionId`) and to the short labels in `android/.../VoiceHub.kt` (`levelsShort`).
3. `make sync test`, then `make deploy`.
