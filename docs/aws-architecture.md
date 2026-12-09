# AWS cloud architecture

Two CloudFormation stacks, both defined in `infra/` (AWS CDK, TypeScript). The diagram shows the **hardened profile**. With the default **personal-account profile** (`natGateway`, `enableWaf`, `cognitoPlus`, `enableIotLogging` all `false`), there is no NAT gateway (the CCU sits in a public subnet with a public IP and no inbound rules), no WAF stack, Cognito runs on the Essentials tier, and IoT logging is not configured. See [setup-guide.md](setup-guide.md#2-configure).

| Stack | Region | Contents |
|---|---|---|
| `VdvcWaf` | us-east-1 (required for CloudFront) | AWS WAF web ACL: IP reputation, common rule set, known bad inputs, 1000 req / 5 min per IP |
| `VdvcStack` | your region (default `ap-south-1`, set in `infra/cdk.json`) | everything else |

```mermaid
flowchart TB
  user((Presenter<br/>browser))
  laptop((Presenter<br/>laptop))

  subgraph us-east-1
    waf[AWS WAF web ACL]
  end

  subgraph region["Main region"]
    cf[CloudFront<br/>OAC, security headers, CSP]
    s3site[(S3 site bucket<br/>private, versioned)]
    s3logs[(S3 access-log bucket)]
    up[Cognito user pool<br/>admin-created users]
    ip[Cognito identity pool<br/>authenticated only]
    trole[IAM role: Transcribe streaming only]
    tr[Amazon Transcribe<br/>streaming]
    apigw[API Gateway HTTP API<br/>JWT authorizer, throttling, access logs]
    fn[Lambda python3.13 arm64<br/>X-Ray, API throttled 10 rps]
    br[Amazon Bedrock<br/>Converse + tool use]
    ddb[(DynamoDB on-demand<br/>PITR, TTL)]
    iot[AWS IoT Core<br/>thing, policy, 2 rules, logging]
    cw[CloudWatch Logs<br/>API, Lambda, IoT rule errors, VPC flow logs]
    ssm[SSM Parameter Store<br/>cert + SecureString key]

    subgraph vpc["VPC 2 AZs · flow logs · default SG locked"]
      subgraph pub[Public subnets]
        nat[NAT gateway]
      end
      subgraph priv[Private subnets]
        ec2[EC2 t4g.small Graviton<br/>AL2023 arm64 · IMDSv2 · encrypted gp3<br/>SG: egress 443 + 8883 only]
      end
    end
  end

  user --> cf
  waf -.protects.-> cf
  cf --> s3site
  s3site -.access logs.-> s3logs
  user -->|SRP| up
  user -->|GetCredentials| ip --> trole
  user -->|WebSocket :8443| tr
  user -->|HTTPS + JWT| apigw --> fn
  fn --> br
  fn --> ddb
  fn -->|iot:Publish cmd topic| iot
  iot -->|rule: ack/state → PutItem| ddb
  ec2 -->|MQTT/TLS 8883 X.509| iot
  ec2 -->|443 via NAT| ssm
  laptop -.->|SSM Session Manager<br/>port forward 8080| ec2
  fn --> cw
  apigw --> cw
```

## What is shared with other workloads in the account

Everything in `VdvcStack` / `VdvcWaf` is created for this system only, tagged `project=vdvc-demo` and deleted by `make destroy`. The only account-wide touch points:

| Item | Personal profile | Hardened profile |
|---|---|---|
| CDK bootstrap | own `CDKToolkit-vdvc` stack, qualifier `vdvc` (never touches `CDKToolkit`) | same |
| IoT Core logging (one setting per account and region) | not touched | set to ERROR level by the stack, removed on destroy |
| Bedrock model access | only if you set a model | same |
| Quotas (VPCs, Lambda concurrency) | 1 VPC, no Elastic IP | 1 VPC, 1 Elastic IP |

## Resources and why each exists

| Service | Resource | Notes |
|---|---|---|
| CloudFront | Distribution, OAC, response headers policy | HTTPS only; HSTS; CSP limited to this region's API, Cognito and Transcribe endpoints; `Permissions-Policy: microphone=(self)` |
| S3 | Site bucket, access-log bucket | Block Public Access, TLS-only policy, SSE-S3, versioning, object ownership enforced (no ACLs) |
| WAF | Web ACL (us-east-1) | Attached to CloudFront; disable with `-c enableWaf=false` |
| Cognito | User pool + client, identity pool | Self sign-up off, 12-char password policy, optional TOTP MFA, token revocation, 1 h tokens. Identity pool has no guest access |
| IAM | `BrowserTranscribeRole` | Only `transcribe:StartStreamTranscription*`; assumable only by authenticated identities of this pool |
| API Gateway | HTTP API, `$default` stage | JWT authorizer on every route; CORS limited to the CloudFront domain; 10 rps / 20 burst; JSON access logs |
| Lambda | `ApiFunction` | arm64 (Graviton), Python 3.13, X-Ray, 1-month log retention; load is capped by the API stage throttle (10 rps) |
| Bedrock | model from `bedrockModelId` | `bedrock:InvokeModel` only; empty `bedrockModelId` = rules mode, no Bedrock permission |
| DynamoDB | single table (`pk`) | on-demand, PITR, TTL on `ttl`, AWS-owned encryption |
| IoT Core | thing `ccu-sim-01`, policy, `AckRule`, `StateRule`, logging | Policy uses `${iot:Connection.Thing.ThingName}`: a certificate can only connect as its own thing and use its own three topics |
| EC2 | `CcuInstance` t4g.small, AL2023 arm64 (newest kernel) | Private subnet, no public IP, no inbound rules, IMDSv2 with hop limit 1, encrypted gp3, detailed monitoring, Session Manager only (no SSH key) |
| VPC | 2 AZs, 1 NAT gateway, flow logs | Default security group restricted to no rules |
| SSM Parameter Store | `/vdvc/<thing>/*` | Created by `scripts/provision-ccu-identity.sh`; private key as SecureString |

## IAM, least privilege per component

| Principal | Allowed | Scope |
|---|---|---|
| Browser (identity pool role) | Transcribe streaming | `*` (the action has no resource-level permissions) |
| API Lambda | DynamoDB read/write | the table |
| | `iot:Publish` | `topic/vdvc/v1/<thing>/cmd` only |
| | `iot:DescribeEndpoint` | `*` (no resource-level permissions) |
| | `bedrock:InvokeModel` | configured inference profile + foundation models |
| IoT rules role | `dynamodb:PutItem` | the table |
| | CloudWatch Logs | rule-error log group |
| CCU instance role | `AmazonSSMManagedInstanceCore` | Session Manager / Run Command |
| | `ssm:GetParameter` | `/vdvc/<thing>/*` |
| | `s3:GetObject` | the CCU code asset |
| CCU device certificate (IoT policy) | Connect / Subscribe / Receive / Publish | client id = thing name; `vdvc/v1/<thing>/{cmd,ack,state}` |

## MQTT topics

| Topic | Direction | QoS | Stored by |
|---|---|---|---|
| `vdvc/v1/<thing>/cmd` | cloud → CCU | 1 | Lambda writes `CMD#<id>` before publishing |
| `vdvc/v1/<thing>/ack` | CCU → cloud | 1 | `AckRule` → `ACK#<cmd_id>` |
| `vdvc/v1/<thing>/state` | CCU → cloud | 0 | `StateRule` → `STATE#<thing>` |

## Data model (DynamoDB single table)

| `pk` | Written by | Content | TTL |
|---|---|---|---|
| `CMD#<cmd_id>` | Lambda | owner (Cognito `sub`), payload, interpreter, tool call | 24 h |
| `ACK#<cmd_id>` | IoT rule | latest ack incl. CAN ids/bytes and latency | 24 h |
| `STATE#<thing>` | IoT rule | ESP-reported levels, ESP state, speed, `received_ms` | 24 h |
| `SEQ#<thing>` | Lambda | atomic counter → CAN `ReqSeqId` 1..255 | none |
| `PENDING#<sub>` | Lambda | change waiting for "confirm" | 20 s |
| `LAST#<sub>#<thing>` | Lambda | last command, for voice "cancel" | 1 h |

## Network flows

| From | To | Port | Purpose |
|---|---|---|---|
| Browser | CloudFront | 443 | web app |
| Browser | Cognito, API Gateway | 443 | sign-in, API |
| Browser | Transcribe streaming | 8443 (WSS) | audio |
| CCU instance | IoT Core ATS endpoint | 8883 | MQTT over mutual TLS |
| CCU instance | SSM, S3, AL2023 repos, PyPI | 443 via NAT | management, code, packages |
| Presenter laptop | CCU instance | none inbound | Session Manager tunnel to 127.0.0.1:8080 |

## Cost drivers (rough, check the AWS Pricing Calculator)

NAT gateway (hourly + data), t4g.small, WAF web ACL + 4 rules, CloudWatch Logs. Transcribe streaming is billed per second of audio, Bedrock per token, and API Gateway, Lambda, DynamoDB and IoT Core cost cents at demo volumes. `make destroy` removes everything except CDK bootstrap resources.
