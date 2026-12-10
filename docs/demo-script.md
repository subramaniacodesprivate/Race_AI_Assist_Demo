# Demo script (10 minutes)

**Setup before the audience arrives:** `make start` (if stopped) → `make selftest` → open the CAN UI
(`make can-ui-password`, or `make can-ui`) on the laptop → phone in the car mount, connected to
Android Auto (or the DHU on the laptop) → VDVC Voice open.

## 1. The story (1 min)

"The driver speaks to the car. The phone streams the voice over the mobile network to AWS with WebRTC.
A speech-to-speech model, Amazon Nova 2 Sonic, understands it and answers with speech. For the vehicle it
does not invent CAN data. It calls a tool. The call travels to the CCU, where a tool-to-CAN MCP server
checks it and writes the CAN frame. Only when the ESP confirms on CAN does Jarvis say it is done.
For harder questions Sonic asks a slower reasoning model, Claude Sonnet."

Show the architecture slide or `README.md` diagram.

## 2. Simple commands (3 min) — watch the CAN UI

| Say | Point out |
|---|---|
| "Set traction control to six." | answer < 1 s; CAN UI: 0x3A0 TrcCtrlLvlReq 4→6, 0x3A1 confirms; car screen levels update |
| "A bit more steering response." | relative change: the model says *increase 1*, the CCU does the arithmetic |
| "Activate the wet track setup." | one tool call, five signals in one frame |
| "What are my settings?" | read-only tool, spoken summary |

## 3. Safety (2 min)

| Say | Point out |
|---|---|
| "Switch ESP off." | the CCU holds it: Jarvis asks for "confirm"; nothing on CAN yet |
| "Confirm." | 0x3A0 with EspOffConfirmed = 1, ESP applies 0 |
| set the speed to 90 km/h in the CAN UI, then "ESP off" → "confirm" | rejected by the CCU gate: the rule lives next to the CAN bus, not in the model |
| "Undo that." | rollback to the previous levels |

## 4. Reasoning (2 min)

"In slow corners the car pushes wide, and the rear gets nervous when I brake late. What should I change?"
→ Jarvis says it is checking with engineering → Claude Sonnet's advice (about 3–5 s) → "Shall I apply it?" → "Yes".

## 5. Natural conversation (1 min)

- Interrupt Jarvis mid-sentence (barge-in).
- Ask in Hindi or German.

## 6. Close (1 min)

Same contracts as the target system: tool schema, MCP on the CCU, DBC. Next steps: wake word, car
microphone through Android Auto, Wi-Fi Direct to the real CCU, CAN FD. See `docs/future-setup.md`.

After the demo: `make can-ui-close` (if opened) and `make stop`.
