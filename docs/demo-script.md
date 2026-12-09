# Demo script: five voice commands

**Setup:** web app (`WebUrl`) on the left, CAN UI (`make can-ui` → http://localhost:8080) on the right. Simulated speed 0 km/h.
**Start levels** (ESP defaults from `specs/functions.json`): Balance 5 · Brake Balance 6 · Steering Response 7 · Traction Control 4 · ESP Stabilization 2.

You can either click the microphone and speak, or click the numbered demo button. The button sends the same sentence and skips Transcribe. For each command, point out in the web app's **"What happened, end to end"** panel: the transcript, the LLM tool call, the MQTT payload, the CCU acknowledgement, the CAN frames, and the ESP confirmation.

CAN bytes below are with alive counter 0. On the bus, byte 6 (alive counter, low nibble) and byte 7 (CRC) change on every frame.

---

### 1. Absolute set: "Set traction control to level six"

| Stage | Content |
|---|---|
| LLM tool call | `adjust_vehicle_dynamics {changes:[{function: traction_control, mode: set, value: 6}]}` |
| Reply | "Setting Traction Control from level 4 to 6." |
| MQTT `vdvc/v1/ccu-sim-01/cmd` | `{"seq":1,"type":"set_levels","levels":{"traction_control":6},"confirmed":false,…}` |
| CAN 0x3A0 VDVC_Request | `65 67 02 01 00 00 00 2A`: byte 1 high nibble `6` = TrcCtrlLvlReq, byte 3 `01` = ReqSeqId |
| CAN 0x3A1 VDVC_Status | `65 67 02 01 01 00 00 C0`: TrcCtrlLvlSts 6, AppliedSeqId 1, EspState Active |
| Ack | `applied`, changed signals `TrcCtrlLvlReq: 4 → 6` |

**Talking point:** "applied" comes from the ESP's status frame, not from sending the request.

### 2. Relative change: "Increase brake balance by two"

| Stage | Content |
|---|---|
| LLM | `adjust_vehicle_dynamics {brake_balance, increase, 2}` |
| Lambda | computes 6 + 2 = **8** (the LLM never does the arithmetic) |
| MQTT | `"levels":{"brake_balance":8}`, seq 2 |
| CAN 0x3A0 | `85 67 02 02 00 00 00 80`: byte 0 high nibble `8` = BrkBalLvlReq |
| CAN 0x3A1 | `85 67 02 02 01 00 00 6A` |

### 3. Natural language: "The car is understeering into corners, give me a sharper steering response"

| Stage | Content |
|---|---|
| LLM | `adjust_vehicle_dynamics {steering_response, increase, 1}` (driver language → function, per the system prompt) |
| MQTT | `"levels":{"steering_response":8}`, seq 3 |
| CAN 0x3A0 | `85 68 02 03 00 00 00 D8`: byte 1 low nibble `8` = StrRespLvlReq |
| CAN 0x3A1 | `85 68 02 03 01 00 00 32` |

**Talking point:** this is where the LLM adds value over keyword matching. Try your own phrasing too, e.g. "the rear feels loose".

### 4. Preset: "Activate the wet track setup"

| Stage | Content |
|---|---|
| LLM | `apply_preset {preset: wet_track}` |
| Lambda | expands `specs/presets.json` → Balance 4, Brake 5, Steering 6, Traction 8, ESP 6 |
| MQTT | `"levels":{"balance":4,"brake_balance":5,"steering_response":6,"traction_control":8,"esp_stabilization":6}`, seq 4 |
| CAN 0x3A0 | `54 86 06 04 00 00 00 59`: **all five signals change in one frame** (see Frame anatomy in the CAN UI) |
| CAN 0x3A1 | `54 86 06 04 01 00 00 B3` |

### 5. Safety-gated: "Switch ESP stabilization off" → "Confirm"

| Stage | Content |
|---|---|
| LLM | `adjust_vehicle_dynamics {esp_stabilization, set, 0}` |
| Lambda | below the confirmation threshold → **not published**; reply: "Switching ESP Stabilization from level 6 to 0 reduces vehicle stability. Say 'confirm' to proceed." |
| Driver | "Confirm" (button 5b) → `confirm_pending_action` |
| MQTT | `"levels":{"esp_stabilization":0},"confirmed":true`, seq 5 |
| CAN 0x3A0 | `54 86 10 05 00 00 00 4B`: byte 2 = `1 0`: EspOffConfirmed=1, EspStabLvlReq=0 |
| CAN 0x3A1 | `54 86 00 05 01 00 00 4F` |

**Optional safety extras:**
- In the CAN UI, set the simulated speed to 120 km/h, switch ESP back up ("set ESP stabilization to five"), then repeat command 5. The CCU gate rejects it: *ESP Stabilization off only allowed below 60 km/h*.
- Click **CANCEL** after any command: the CCU restores the previous levels with a new sequence id, and the earlier command is acked `cancelled`.

---

## Reset between runs

Say or type **"Activate the street setup"**, then **"set traction control to 4"** etc., or simply restart the simulator: `make shell` → `sudo systemctl restart vdvc-esp-sim vdvc-ccu-bridge` (back to the defaults 5 / 6 / 7 / 4 / 2).

## What to show in the AWS console (optional)

- **IoT Core → MQTT test client:** subscribe to `vdvc/v1/ccu-sim-01/#` to watch cmd / ack / state live.
- **DynamoDB → Explore items:** `CMD#…`, `ACK#…`, `STATE#ccu-sim-01`.
- **CloudWatch → X-Ray traces:** API Lambda timing including the Bedrock call.
