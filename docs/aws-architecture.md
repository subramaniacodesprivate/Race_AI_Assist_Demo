# AWS architecture (v2)

One CloudFormation stack (`VdvcStack`) in the stack region (default **ap-south-1**, Mumbai), plus
Bedrock calls to **`bedrockRegion`** (default **ap-northeast-1**, Tokyo). Nova 2 Sonic is offered
in-region only, in us-east-1, us-west-2, eu-north-1 and ap-northeast-1, and not in Mumbai.
Tokyo is the closest of these to India. Set `bedrockRegion` to `eu-north-1` to match the
counterparts' setup in Stockholm.

## Resources

| Service | Resources | Notes |
|---|---|---|
| Kinesis Video Streams | 2 signaling channels `vdvc-voice-VdvcStack`, `vdvc-vehicle-VdvcStack` (SINGLE_MASTER) | signaling + TURN only, no video streams stored |
| EC2 | `GatewayInstance` t4g.small (Docker, gateway container), `CcuInstance` t4g.small (CCU simulator) | AL2023 arm64, IMDSv2 hop 1, encrypted gp3, SSM only, no SSH key |
| VPC | 2 public subnets (personal profile) or public + private with 1 NAT (hardened), flow logs | security groups: **no inbound rules** (except the optional CAN UI /32) |
| Cognito | user pool `Users` (same as v1, so existing users and TOTP stay), app client `AndroidClient`, identity pool | MFA required, no self sign-up |
| IAM | `GatewayInstanceRole`, `CcuInstanceRole`, `AppViewerRole` | see below |
| Bedrock (in `bedrockRegion`) | Nova 2 Sonic `amazon.nova-2-sonic-v1:0`; Claude Sonnet `global.anthropic.claude-sonnet-4-6`; fallback `apac.amazon.nova-lite-v1:0` | pay per use, nothing provisioned |
| S3 | CDK asset bucket of the `vdvc` bootstrap only | code for both instances |

Removed with v2: CloudFront, S3 site and access-log buckets, API Gateway, Lambda, DynamoDB, IoT thing/policy/rules,
Transcribe permissions. `make deploy` first deletes the v1 IoT certificate (`scripts/cleanup-v1.sh`) so
CloudFormation can remove the thing and policy.

## IAM boundaries

| Principal | Allowed | On |
|---|---|---|
| Android app (Cognito identity pool, authenticated) | `kinesisvideo:ConnectAsViewer`, `GetSignalingChannelEndpoint`, `GetIceServerConfig`, `DescribeSignalingChannel` | `vdvc-voice` channel only |
| CCU instance | the same viewer actions | `vdvc-vehicle` channel only |
| Gateway instance | `kinesisvideo:ConnectAsMaster` + endpoint/TURN actions | both channels |
| Gateway instance | `bedrock:InvokeModelWithBidirectionalStream`, `bedrock:InvokeModel` | Nova 2 Sonic in `bedrockRegion` |
| Gateway instance | `bedrock:InvokeModel` | the reasoner and fallback inference profiles + their foundation models |
| Both instances | `AmazonSSMManagedInstanceCore`, read of their own CDK asset | |

## Isolation from other workloads (VirtuVerse) in the same account

- Own CDK bootstrap (`CDKToolkit-vdvc`, qualifier `vdvc`), own stack, own VPC, every resource tagged `project=vdvc-demo`.
- No account-wide settings are changed (no IoT logging, no Security Hub/Inspector toggles, no default EBS encryption change).
- KVS channel names, roles and instances are all prefixed/derived from this stack; nothing is shared.
- The first test call to Claude Sonnet (in `make preflight`) subscribes the *account* to that model. It is
  a model subscription, not a resource. It does not affect other workloads.

## Network paths

| From → to | Protocol | Port |
|---|---|---|
| App, gateway, CCU → KVS signaling | WSS (SigV4 presigned) | TCP 443 |
| App, gateway, CCU → KVS TURN/STUN | UDP/TCP/TLS | 443 |
| App ⇄ gateway, CCU ⇄ gateway | DTLS-SRTP (audio), DTLS-SCTP (data channel) | UDP ephemeral, direct or relayed via TURN |
| Gateway → Bedrock (`bedrockRegion`) | HTTP/2 bidirectional event stream (Sonic), HTTPS (Converse) | TCP 443 |

Security groups allow outbound only (443 TCP/UDP and UDP 1024–65535). Because security groups are
stateful, the answers to outbound flows come back without any inbound rule. ICE therefore works
peer-to-peer when both sides send checks, and through KVS TURN otherwise. A phone on GSM usually ends up on TURN.

## Costs (approximate, Mumbai prices, December 2026)

| Item | While running | While stopped (`make stop`) |
|---|---|---|
| 2 × t4g.small | ~USD 0.034/h | 0 |
| 2 public IPv4 addresses | ~USD 0.010/h | 0 (released on stop) |
| EBS gp3 16 GB + 20 GB | ~USD 0.11/day | same |
| KVS signaling channels | ~USD 0.03 per channel-month when used, messages USD 2.25 per million | ~0 |
| KVS TURN | ~USD 0.12 per 1,000 minutes relayed | 0 |
| Nova 2 Sonic | a few cents per minute of conversation (speech tokens in and out) | 0 |
| Claude Sonnet consults | about 1–2 US cents each (≈1.5k tokens) | 0 |

A two-hour demo day costs well under USD 1 plus the disks. Set a budget alert (preflight reminds you).
