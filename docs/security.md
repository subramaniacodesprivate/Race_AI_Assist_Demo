# Security: avoiding findings in AWS

**Profiles.** Everything below describes the **hardened profile** (set `natGateway`, `enableWaf`, `cognitoPlus` to `true` in `infra/cdk.json`). The default **personal-account profile** saves cost and leaves account-wide settings alone. It knowingly accepts three Security Hub findings that do not matter in a personal account: CCU instance with a public IPv4 address (it still has no inbound rules and no SSH), CloudFront without WAF, and Cognito without threat protection. It also skips the account-level settings below, which would affect other workloads in the account. Optional `make can-ui-allow` opens TCP 8080 to a single IP (/24–/32 only, never 0.0.0.0/0) with HTTP basic auth; the page is plain HTTP, so close it with `make can-ui-close` after the demo.

Goal: deploying this demo should not add findings in **AWS Security Hub** (AWS Foundational Security Best Practices standard), **Amazon Inspector** or **AWS IoT Device Defender audit**. Two mechanisms enforce this:

1. **cdk-nag (AwsSolutions pack) runs on every `cdk synth`** and fails the build on any unacknowledged finding. Each acknowledged exception in `infra/lib/vdvc-stack.ts` has a written reason (see the table at the end).
2. **CDK assertion tests** (`infra/test/security.test.ts`) pin the most important properties: no inbound security group rules, IMDSv2, encrypted EBS, no public IP, private S3 with TLS-only policies, no guest access to the identity pool, MFA and threat protection, IoT policy without wildcards, JWT on every API route, DynamoDB PITR.

## Controls by service

| Area | What the stack does | Typical finding it avoids |
|---|---|---|
| S3 | Block Public Access, TLS-only bucket policy, SSE-S3, versioning, object ownership enforced (no ACLs), server access logs | public bucket, no SSL enforcement, ACLs in use, no logging |
| CloudFront | OAC to S3, HTTPS redirect, default root object, WAF web ACL, security headers (CSP, HSTS, X-Frame-Options DENY, nosniff, Referrer-Policy, Permissions-Policy) | no WAF, no OAC, unencrypted viewer traffic |
| Cognito | Plus tier with threat protection **enforced**, TOTP MFA **required**, no self sign-up, 12-char password policy, token revocation, identity pool without guest access | weak password policy, no MFA, no threat protection, unauthenticated identities |
| API Gateway | JWT authorizer on all routes, access logging, throttling, CORS limited to the site | unauthenticated routes, no access logs |
| Lambda | Supported runtime (Python 3.13), arm64, least-privilege role, throttled by the API stage, X-Ray, log retention, no third-party dependencies | unsupported runtime, over-privileged role, vulnerable packages |
| DynamoDB | PITR, encryption at rest, TTL | no backups / PITR |
| EC2 | Private subnet, no public IP, no inbound rules, IMDSv2 required (hop limit 1), encrypted gp3, detailed monitoring, SSM-managed, newest AL2023 kernel, full OS update at first boot (with reboot) | public IP, open ports, IMDSv1, unencrypted EBS, unmanaged instance, outdated packages |
| VPC | Flow logs, default security group without rules, single NAT for egress | no flow logs, permissive default SG |
| IoT Core | One X.509 certificate per device, policy scoped with `${iot:Connection.Thing.ThingName}` (own client id, own 3 topics), IoT logging on | overly permissive policy, shared certificate, logging disabled |
| Secrets | Private key only in SSM Parameter Store SecureString (KMS); written to disk as `0600` owned by the `vdvc` service user; never in git (`.gitignore` blocks `*.pem`/`*.key`) | plaintext secrets |
| CCU services | systemd sandboxing: non-root user, `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `PrivateDevices`, empty capability set, restricted address families. CAN UI bound to 127.0.0.1 with a strict CSP | local privilege escalation, exposed admin UI |

## Account-level settings to turn on (once per account and region)

Security Hub also evaluates account-wide controls that no single stack can fix. If they are off, you get findings whether or not this demo is deployed:

```bash
REGION=ap-south-1
aws ec2 enable-ebs-encryption-by-default --region $REGION            # EBS default encryption
aws s3control put-public-access-block --account-id $(aws sts get-caller-identity --query Account --output text) \
  --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws securityhub enable-security-hub --region $REGION --enable-default-standards
aws inspector2 enable --resource-types EC2 LAMBDA LAMBDA_CODE --region $REGION
aws guardduty create-detector --enable --region $REGION
aws iot update-account-audit-configuration --region $REGION \
  --audit-check-configurations '{"LOGGING_DISABLED_CHECK":{"enabled":true},"IOT_POLICY_OVERLY_PERMISSIVE_CHECK":{"enabled":true},"DEVICE_CERTIFICATE_SHARED_CHECK":{"enabled":true}}' \
  --role-arn <an IoT audit role>   # optional: Device Defender audit
```
Also make sure an organisation or account **CloudTrail** trail exists, IAM Access Analyzer is enabled, and the root user has MFA.

## Keeping Inspector clean over time

- **OS packages:** the instance runs `dnf upgrade --releasever=latest` on first boot and reboots if needed. Every `make deploy` that changes the CCU code or the AL2023 AMI replaces the instance with a fresh, patched one. For long-running demos, also enable **SSM Patch Manager** (Quick Setup → Patch Manager, daily scan + weekly install).
- **Python packages on the instance:** pinned in `ccu/requirements.txt`. Dependabot opens PRs; merge them, then `make deploy`.
- **Lambda:** no third-party packages (boto3 comes with the runtime), so Inspector Lambda scanning has nothing to flag.
- **Web app:** npm packages pinned via `package-lock.json`, with Dependabot. Run `npm audit` before demos.

## Acknowledged cdk-nag findings (and why)

| Rule | Resource | Reason |
|---|---|---|
| S1 | access-log bucket | it is the log destination; logging it to itself would loop |
| CFR1 | distribution | no geo restriction: presented from several countries |
| CFR3 | distribution | CloudFront standard logs need ACL-enabled buckets (an S3 finding of their own); WAF metrics + S3 access logs are used instead |
| CFR4 | distribution | default `*.cloudfront.net` certificate. Add a custom domain + ACM certificate to enforce TLS 1.2 at the viewer |
| IAM4 | Lambda role, CCU role, CDK helper functions | AWS-maintained minimal policies: `AWSLambdaBasicExecutionRole`, `AmazonSSMManagedInstanceCore` |
| IAM5 | Transcribe browser role | Transcribe streaming has no resource-level permissions |
| IAM5 | Lambda role | `iot:DescribeEndpoint` has no resource-level permissions; Bedrock cross-region inference needs foundation models in several regions |
| IAM5 | IoT rule / logging roles, CCU role | log streams created at runtime inside one log group; one CDK asset object; `/vdvc/<thing>/*` parameters |
| L1 | Lambda | Python 3.13 is supported (no Security Hub finding); bump after testing |
| L1/IAM4/IAM5 | CDK custom resources (`Custom::*`) | handlers maintained by AWS CDK |
| EC29 | CCU instance | immutable deploys replace the instance on change; termination protection would block that |

If you switch `cognitoPlus` or `mfaRequired` to `false` in `cdk.json`, the matching acknowledgements (COG2, COG3, COG8) are added automatically. Expect the corresponding Security Hub Cognito findings in that case.

## Known residual items

- **CloudFront viewer TLS policy** stays at the default (TLSv1) until you add a custom domain and certificate. Security Hub may report the CloudFront custom-certificate control; it is low severity for a demo.
- **NAT gateway egress** is open to the internet on 443/8883 (required for package repos and IoT Core). For production, use VPC endpoints (SSM, S3, IoT data) and a package mirror to remove the NAT gateway.
- **Device identity provisioning** creates the key in AWS and moves it through SSM. For production devices, generate the key on the device (CSR) or use IoT fleet provisioning with a hardware secure element.
