# WebRTC sessions and data-channel protocol (v2)

Two Kinesis Video Streams **signaling channels** (`SINGLE_MASTER`). The cloud gateway is the
MASTER on both; everyone else is a VIEWER. KVS only brokers SDP offers/answers and ICE
candidates (and hands out TURN credentials); audio and data then flow peer-to-peer over
DTLS/SRTP, relayed through KVS TURN when NAT requires it (it usually does on GSM).

| Channel | Viewer | Media | Data channel `vdvc` |
|---|---|---|---|
| `vdvc-voice` | Android app (phone / Android Auto) | Opus audio both ways (mic up, assistant voice down) | session events, transcripts, vehicle state |
| `vdvc-vehicle` | CCU v2c-pipeline (`clientId` = CCU id, e.g. `ccu-sim-01`) | none | tool calls and results, vehicle state |

Separate channels keep the IAM boundary simple: the phone's Cognito role can only connect as a
viewer to `vdvc-voice`, the CCU instance role only to `vdvc-vehicle`. A phone can therefore never
pretend to be the vehicle.

## Message envelope

Every data-channel message is one UTF-8 JSON object with a `type` field (≤ 16 KiB).

### Gateway ⇄ CCU (`vdvc-vehicle`)

```jsonc
// CCU -> gateway, once after the channel opens
{"type": "hello", "role": "ccu", "ccu_id": "ccu-sim-01", "tools": ["adjust_vehicle_dynamics", "..."], "version": "2.0.0"}
// gateway -> CCU: a tool call from Nova 2 Sonic, forwarded unchanged
{"type": "tool_call", "id": "<toolUseId>", "name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": "traction_control", "mode": "increase", "value": 2}]}, "issued_at_ms": 1765350000000}
// CCU -> gateway: result of the tool2can-MCP call (see "Tool results")
{"type": "tool_result", "id": "<toolUseId>", "result": {"status": "applied", "...": "..."}}
// CCU -> gateway: vehicle state, every 1 s and on change
{"type": "state", "state": {"levels": {"balance": 5, "...": 0}, "esp_state": "Active", "vehicle_speed_kph": 0.0, "can_ok": true, "pending_confirmation": null}}
// both directions, every 5 s
{"type": "ping", "ts_ms": 1765350000000}
{"type": "pong", "ts_ms": 1765350000000}
```

### Gateway ⇄ phone (`vdvc-voice`)

```jsonc
// phone -> gateway after the channel opens
{"type": "hello", "role": "phone", "app_version": "2.0.0", "locale": "en-IN"}
// gateway -> phone
{"type": "session", "status": "ready" | "listening" | "ended" | "error", "detail": "..."}
{"type": "transcript", "role": "USER" | "ASSISTANT", "text": "...", "final": true}
{"type": "tool", "name": "adjust_vehicle_dynamics", "input": {}, "result": {}, "latency_ms": 840}
{"type": "state", "state": {"...": "same as above"}, "vehicle_online": true}
// phone -> gateway: typed text instead of speech (testing without a microphone)
{"type": "text", "text": "set traction control to six"}
// phone -> gateway: end the conversation (the app also just closes the peer connection)
{"type": "end"}
```

## Tool results

Returned by tool2can-MCP on the CCU and passed to Nova 2 Sonic as the `toolResult` content.

| `status` | Meaning |
|---|---|
| `applied` | the ESP reported the new levels in `VDVC_Status` (0x3A1) with the matching `AppliedSeqId` |
| `needs_confirmation` | nothing sent; the change lowers stability; ask the driver to say "confirm" |
| `rejected` | refused by the CCU safety gate or by the ESP (`reason` says why) |
| `timeout` | no matching `VDVC_Status` within 1.5 s |
| `no_change` | already at the requested levels |
| `ok` | query answered (`get_current_settings`) |
| `error` | invalid input or the vehicle is offline |

```json
{"status": "applied", "message": "Traction control from level 4 to 6.", "levels": {"traction_control": 6, "...": 5},
 "changed": {"traction_control": [4, 6]}, "can": {"request_id": "0x3A0", "request_data": "...", "status_id": "0x3A1", "status_data": "..."},
 "latency_ms": {"can_round_trip": 120}}
```
