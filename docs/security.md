# Security: avoiding findings in AWS (v2)

**Profiles.** The default **personal-account profile** (`natGateway=false`, `cognitoPlus=false`) saves cost
and leaves account-wide settings alone. It knowingly accepts two low-impact findings: the instances have
public IPv4 addresses (still no inbound rules, no SSH), and Cognito runs without threat protection. The
**hardened profile** (`natGateway=true`, `cognitoPlus=true`) puts both instances in private subnets behind
one NAT gateway and enforces Cognito threat protection.

Two mechanisms keep the stack clean:

1. **cdk-nag (AwsSolutions pack) runs on every `cdk synth`** and fails the build on any unacknowledged
   finding. Every acknowledgement in `infra/lib/vdvc-stack.ts` carries a reason.
2. **CDK assertion tests** (`infra/test/security.test.ts`) pin the important properties. No inbound
   security group rules and no allow-all egress. IMDSv2 with hop limit 1. Encrypted EBS. MFA required
   and no guest identities. The phone role can only be a viewer on the voice channel. The gateway is
   the only KVS master. Bedrock permissions are scoped to the configured models.

## Controls

| Area | What the stack does |
|---|---|
| EC2 (gateway, CCU) | no inbound rules (optional CAN UI: one /24–/32, basic auth), outbound 443 + UDP high ports only, IMDSv2 hop 1, encrypted gp3, SSM only (no SSH key), newest AL2023 kernel, full `dnf upgrade` at first boot with reboot, detailed monitoring, immutable replacement on code change |
| Gateway container | non-root user, `--read-only`, `--cap-drop ALL`, `no-new-privileges`, memory and PID limits; host networking only for WebRTC UDP and IMDS |
| CCU services | systemd sandboxing: dedicated user, `NoNewPrivileges`, `ProtectSystem=strict`, empty capability set, restricted address families; tool2can-MCP listens on 127.0.0.1 only |
| KVS WebRTC | separate channels for phone and vehicle; SigV4-presigned signaling; media encrypted end to end between peers (DTLS-SRTP / DTLS-SCTP); TURN credentials short-lived and per client |
| Cognito | MFA (TOTP) required, no self sign-up, 12-character password policy, token revocation, identity pool without guest access; app client without secret; refresh token 30 days, stored encrypted with the Android Keystore |
| IAM | three roles, each scoped to its own channel(s) and models; no `*` actions; Bedrock limited to `InvokeModel` / `InvokeModelWithBidirectionalStream` on the configured model ids |
| Vehicle safety | deterministic gate on the CCU (not in the cloud, not in the model): confirmation below thresholds, ESP off only ≤ 60 km/h, CRC + alive counter on CAN, timeouts revert to what the ESP applies |
| Prompt injection | the model can only choose from six tools with strict schemas; tool2can validates again; a tool result never contains instructions from untrusted sources |
| VPC | flow logs, default security group without rules |

## Acknowledged cdk-nag findings

| Rule | Resource | Reason |
|---|---|---|
| IAM4 | instance roles | `AmazonSSMManagedInstanceCore` is the AWS-maintained minimum for Session Manager |
| IAM5 | gateway role | cross-region/global inference profiles route to the same model in several regions, so the foundation-model ARN region and version suffix are wildcards; asset read limited to one CDK asset object |
| IAM5 | CCU role | asset read limited to one CDK asset object |
| EC29 | instances | immutable deploys replace instances; termination protection would block that |
| L1/IAM4/IAM5 | `Custom::VpcRestrictDefaultSG` | CDK-managed handler |
| COG2/COG3/COG8 | user pool | only when `mfaRequired=false` / `cognitoPlus=false` |

## Account-level settings (optional, affect the whole account)

Not changed by the stack, because the account also hosts VirtuVerse. Turn them on yourself if you want
the account-wide Security Hub controls green: EBS default encryption, S3 account public access block,
Security Hub, Inspector, GuardDuty, a CloudTrail trail, IAM Access Analyzer, and MFA on the root user.

## Keeping Inspector clean

- Instances patch themselves at first boot; `make deploy` with new code replaces them with fresh ones.
- Python packages are pinned (`ccu/requirements.txt`, `gateway/requirements.txt`). The gateway base image
  is `python:3.12-slim-bookworm` from the ECR Public mirror. Dependabot covers pip, Docker, npm, Gradle and
  GitHub Actions; merge its PRs, then `make deploy`.

## Residual items

- The CAN UI in direct mode is plain HTTP with basic auth. Close it after a demo (`make can-ui-close`).
- `USER_PASSWORD_AUTH` sends the password to Cognito, over TLS only. SRP would avoid even that; the
  trade-off is a smaller app without a crypto library.
- The debug APK accepts any Android Auto host. That is fine for sideloading; a release build must
  restrict hosts.
