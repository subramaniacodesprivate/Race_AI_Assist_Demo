# VDVC cloud demo — Vehicle Dynamics Voice Control

A cloud demonstrator of the Vehicle Dynamics Voice Control chain:

**voice → text → LLM intent → MQTT → CCU → CAN → ESP → confirmation back to the driver**

Everything runs in one AWS account. A web app captures the driver's voice. Amazon Transcribe turns it into text, and an LLM on Amazon Bedrock picks a validated tool call. The backend publishes an MQTT command on AWS IoT Core. A simulated CCU on an AWS Graviton (arm64) instance turns that command into CAN frames on a virtual CAN bus (`vcan0`). A simulated ESP ECU applies the change and reports it back. The web app then tells the driver the setting was applied, and a CAN UI on the same Graviton instance shows which CAN IDs were sent and what the ESP applied.

```mermaid
flowchart LR
  subgraph Browser
    UI[Web app<br/>React]
  end
  subgraph AWS["AWS account (e.g. ap-south-1)"]
    CF[CloudFront + WAF] --> S3[(S3 site)]
    COG[Cognito<br/>user + identity pool]
    TR[Amazon Transcribe<br/>streaming]
    API[API Gateway HTTP API<br/>JWT auth] --> L[Lambda arm64<br/>intent + safety plan]
    L --> BR[Amazon Bedrock<br/>LLM tool use]
    L --> DDB[(DynamoDB)]
    L -->|MQTT publish QoS1<br/>vdvc/v1/ccu/cmd| IOT[AWS IoT Core]
    IOT -->|rules: ack + state| DDB
    subgraph VPC["VPC · private subnet · no inbound"]
      subgraph EC2["EC2 t4g.small · Graviton · AL2023"]
        BRG[CCU bridge<br/>MQTT ↔ CAN] <-->|vcan0<br/>0x3A0 / 0x3A1 / 0x3A2| ESP[ESP ECU<br/>simulator]
        CANUI[CAN UI :8080<br/>localhost only]
      end
    end
    IOT <-->|MQTT/TLS 8883<br/>X.509| BRG
  end
  UI -->|HTTPS| CF
  UI -->|SRP sign-in| COG
  UI -->|WebSocket PCM 16 kHz| TR
  UI -->|REST + JWT| API
  YOU[Presenter laptop] -.->|SSM port forward| CANUI
```

| Web app (driver view) | CAN UI on Graviton (engineer view) |
|---|---|
| ![Web app after "set traction control to level six"](docs/images/web-app.png) | ![CAN UI after the five demo commands](docs/images/can-ui.png) |

## What's in the repo

| Path | What it is |
|---|---|
| `specs/` | **Single source of truth.** Function catalogue, CAN DBC, VSS overlay, MQTT AsyncAPI + JSON Schemas, LLM tool schema and prompt, presets |
| `frontend/` | React + Vite web app: voice capture, Amazon Transcribe streaming, demo buttons, end-to-end trace |
| `backend/api/` | Python Lambda: Bedrock tool use (with a rules fallback), validation, safety plan, MQTT publish |
| `ccu/` | Runs on Graviton: MQTT→CAN bridge, ESP ECU simulator, CAN trace UI, hardened systemd units, installer |
| `infra/` | AWS CDK (TypeScript) for the whole system, checked with cdk-nag at synth time |
| `scripts/` | Operator scripts: certificate provisioning, users, CAN UI tunnel, teardown |
| `docs/` | Architecture, AWS architecture, setup guide, security, demo script, future setup |

## Quick start

Prerequisites: AWS CLI v2 with admin credentials, the [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html), Node.js 22, Python 3.11+.

```bash
make install                 # Python venv + npm packages
make test                    # all tests + security-checked synth
make bootstrap               # once per account: CDK bootstrap (main region + us-east-1 for WAF)
make deploy                  # ~15 min: everything, including the Graviton CCU
make provision               # IoT certificate for the CCU → SSM → instance
make user EMAIL=you@example.com
# open the WebUrl output, sign in, run the five demo commands
make can-ui                  # CAN UI on http://localhost:8080
```

The step-by-step version, with Bedrock model access and checks after each step, is in [docs/setup-guide.md](docs/setup-guide.md).

## The demo in five commands

| # | Driver says | LLM tool call | MQTT `levels` | CAN 0x3A0 change |
|---|---|---|---|---|
| 1 | "Set traction control to level six" | `adjust_vehicle_dynamics` set 6 | `traction_control: 6` | `TrcCtrlLvlReq 4→6` |
| 2 | "Increase brake balance by two" | increase 2 | `brake_balance: 8` | `BrkBalLvlReq 6→8` |
| 3 | "The car is understeering into corners, give me a sharper steering response" | increase 1 | `steering_response: 8` | `StrRespLvlReq 7→8` |
| 4 | "Activate the wet track setup" | `apply_preset wet_track` | 5 functions | 5 signals in one frame |
| 5 | "Switch ESP stabilization off" → "Confirm" | set 0 → `confirm_pending_action` | `esp_stabilization: 0`, `confirmed: true` | `EspStabLvlReq 6→0`, `EspOffConfirmed=1` |

Exact payloads and CAN bytes: [docs/demo-script.md](docs/demo-script.md).

## Documentation

- [docs/architecture.md](docs/architecture.md): components, end-to-end sequence, safety design, latency
- [docs/aws-architecture.md](docs/aws-architecture.md): AWS services, IAM, network, data flows, cost
- [docs/setup-guide.md](docs/setup-guide.md): step by step in your account, plus troubleshooting
- [docs/security.md](docs/security.md): how the setup avoids Security Hub / Inspector / IoT Device Defender findings
- [docs/demo-script.md](docs/demo-script.md): the five commands with MQTT and CAN detail
- [docs/future-setup.md](docs/future-setup.md): path to Android app ↔ LLM / AiBox ↔ CCU ↔ ESP
- [specs/README.md](specs/README.md): signal matrix and how the specs are used

## Cost and teardown

`infra/cdk.json` defaults to the **personal-account profile**: no NAT gateway, no WAF, Cognito Essentials, Amazon Nova Lite as the LLM, account-wide IoT logging untouched and a separate CDK bootstrap (`CDKToolkit-vdvc`). Running cost is then mostly the t4g.small instance, its public IPv4 address and disk: very roughly **USD 0.5–0.7 per day**, plus cents per demo for Transcribe and Bedrock. The hardened profile (NAT gateway, WAF, Cognito Plus) adds roughly USD 50–60 per month. Set an AWS Budgets alert, and run `make destroy` when you are not demoing.
