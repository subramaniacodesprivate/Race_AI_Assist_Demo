# Setup guide: deploying into your AWS account

Allow about 45 minutes the first time. Every step ends with a check.

## 0. Prerequisites

| Tool | Check |
|---|---|
| AWS CLI v2, admin credentials for the target account | `aws sts get-caller-identity` |
| Session Manager plugin for the AWS CLI | `session-manager-plugin --version` |
| Node.js 22 + npm | `node --version` |
| Python 3.11 or newer | `python3 --version` |
| Git | `git --version` |

AWS CloudShell has everything except the Session Manager plugin. You only need the plugin on the laptop that opens the CAN UI.

### Deploying from AWS CloudShell (recommended for sandbox accounts)

CloudShell already has your sandbox credentials, the AWS CLI, git, Node.js and make, and it avoids corporate proxies.

```bash
# 1. In the AWS console, switch to your target region (e.g. Mumbai), open CloudShell.
# 2. Clone the private repo. When git asks for a password, paste a GitHub fine-grained
#    personal access token with read-only "Contents" access to this repository.
git clone https://github.com/subramaniacodesprivate/Race_AI_Assist_Demo.git
cd Race_AI_Assist_Demo
make setup-deploy     # npm packages only (~470 MB, fits the 1 GB CloudShell home)
make preflight        # read-only checks of the account; fix every FAIL before deploying
```
CloudShell sessions end after about 20–30 minutes without input; `make deploy` keeps printing, so it stays alive. The home folder persists, so later you only need `git pull` and `make deploy`. If `make` is missing: `sudo dnf install -y make`.

Open the CAN UI (`make can-ui`) from your **laptop**, not CloudShell, because your browser cannot reach CloudShell's localhost. The laptop needs the AWS CLI with sandbox credentials (for example via `aws configure sso`, or temporary keys copied from your sandbox portal) and the Session Manager plugin.

## 1. Get the code into your GitHub

```bash
unzip vdvc-cloud-demo.zip && cd vdvc-cloud-demo
git init -b main && git add . && git commit -m "VDVC cloud demo: initial version"
gh repo create <org-or-user>/vdvc-cloud-demo --private --source . --push
# or: git remote add origin git@github.com:<org-or-user>/vdvc-cloud-demo.git && git push -u origin main
```
Check: the **ci** workflow in GitHub Actions turns green. It runs the Python tests, the frontend build, the CDK assertions and the cdk-nag synth.

## 2. Configure

`infra/cdk.json` ships with the **personal-account profile**: lowest cost, and nothing that changes account-wide settings used by other projects in the same account.

| Key | Personal profile (default) | Hardened profile | Meaning |
|---|---|---|---|
| `region` | `ap-south-1` | | Main region. It must offer IoT Core, Transcribe streaming and Bedrock |
| `ccuThingName` | `ccu-sim-01` | | IoT thing / MQTT client id of the simulated CCU |
| `interpreter` | `bedrock` | | `bedrock` or `rules` |
| `bedrockModelId` | `apac.amazon.nova-lite-v1:0` (Amazon Nova Lite via the APAC cross-region profile) | | `""` = rules interpreter, no Bedrock. See step 3 |
| `languageCode` | `en-US` | | Transcribe language, e.g. `de-DE` |
| `instanceType` | `t4g.small` | | Any Graviton type |
| `natGateway` | `false`: CCU in a public subnet with a public IP, **no inbound rules**, no SSH | `true`: private subnet behind a NAT gateway (~USD 1.4/day) | |
| `enableWaf` | `false` | `true` (~USD 9/month, deploys a us-east-1 stack) | WAF in front of CloudFront |
| `cognitoPlus` | `false` (Essentials, free tier) | `true` (threat protection, per-user cost) | |
| `mfaRequired` | `true` | `true` | TOTP MFA for every web user (free) |
| `enableIotLogging` | `false`: leaves the **account-wide** IoT logging setting alone | `true` | Turn on only in an account where nothing else uses IoT Core |
| `allowLocalhostCors` | `false` | | `true` lets `npm run dev` on localhost:5173 call the API |
| `retainData` | `false` | | `true` keeps the table, user pool and log bucket on destroy |

CDK bootstrap is isolated too: `toolkitStackName` is `CDKToolkit-vdvc` and the bootstrap qualifier is `vdvc`, so `make bootstrap` never modifies the default `CDKToolkit` stack another CDK app may use.

Switch to the hardened profile for a shared or official account by setting `natGateway`, `enableWaf`, `cognitoPlus` (and `enableIotLogging` if appropriate) to `true`. [security.md](security.md) explains which findings each choice avoids.

## 3. LLM on Amazon Bedrock

Default: **Amazon Nova Lite** through the APAC cross-region inference profile `apac.amazon.nova-lite-v1:0` (Mumbai has no in-region Nova; requests are served from APAC regions). It is one of the cheapest models with tool use: a demo command costs a small fraction of a US cent. `make preflight` sends the real tool definitions and the five demo commands to the model (`scripts/llm-check.py`) and shows what it answered. For an even cheaper text-only model use `apac.amazon.nova-micro-v1:0`.

To use a different model:

1. In the Bedrock console of your region, open **Model catalog** and choose a model that supports **tool use with the Converse API**. A small, fast model is enough, for example a Claude Haiku-class or Amazon Nova Lite/Micro-class model.
2. Make sure your account has access. Some providers ask for a one-time use-case form.
3. Many models are invoked through a **cross-region inference profile**. List the IDs:
   ```bash
   aws bedrock list-inference-profiles --region ap-south-1 \
     --query "inferenceProfileSummaries[].inferenceProfileId" --output table
   ```
   In ap-south-1 the IDs usually start with `apac.`; in eu-central-1 with `eu.`.
4. Put the ID in `bedrockModelId`.

Check: `aws bedrock-runtime converse --region <region> --model-id <id> --messages '[{"role":"user","content":[{"text":"hi"}]}]'` returns a message.

If the model call ever fails, the Lambda falls back to rules and the web app shows `rules (bedrock fallback)` in step 2 of the trace.

## 4. Install, check, bootstrap

```bash
make setup-deploy  # npm dependencies for deploying (CI already runs the full test suite)
make preflight     # read-only account checks: region, AZs, quotas, IoT logging, Bedrock model, bootstrap
make bootstrap     # own CDK bootstrap (CDKToolkit-vdvc); adds us-east-1 only if enableWaf=true
make preflight     # run again: everything PASS (WARN lines are informational)
```
For local development, `make install && make test` also runs the Python tests (needs Python 3.11+).

## 5. Deploy

```bash
make deploy        # syncs specs, builds the frontend, deploys VdvcWaf then VdvcStack
```
CDK shows the IAM and security-group changes and asks for approval. It takes 10–20 minutes; CloudFront is the slowest part.

Check, using the outputs printed at the end:
- `WebUrl` opens the sign-in page.
- In the EC2 console, `CcuInstance` is running and its security group has **no inbound rules** (with `natGateway: true` it also has no public IP). On first boot it installs packages and may reboot once for a kernel update, so give it about 5 minutes.
- Systems Manager → Fleet Manager shows the instance as managed.

## 6. Give the CCU its IoT identity

```bash
make provision
```
This creates an X.509 certificate in IoT Core, attaches the least-privilege policy and the thing, stores the cert and key in SSM Parameter Store (key as SecureString), and restarts the CCU services through SSM Run Command.

Check: the script output ends with `Active: active (running)` for `vdvc-ccu-bridge`. In the IoT console → **MQTT test client**, subscribe to `vdvc/v1/ccu-sim-01/state`: a message arrives every second.

## 7. Create a user and sign in

```bash
make user EMAIL=you@example.com
```
Cognito e-mails a temporary password. Open `WebUrl`, sign in and set a new password.

Check: the header pill shows `ccu-sim-01 online · ESP Active · 0 km/h`, and the bars show 5 / 6 / 7 / 4 / 2.

## 8. Open the CAN UI

The CAN UI runs on the CCU instance. Two ways to open it:

**A. Direct in the browser (personal profile, simplest).** Opens port 8080 to **your IP only**, with a password generated on the instance:
```bash
# 1. on your laptop, open https://checkip.amazonaws.com and note the address
make can-ui-allow IP=<that address>    # redeploys; the CCU instance is replaced (~5 min, identity is kept)
make can-ui-password                    # prints the URL, user "vdvc" and the password
```
Open the printed `http://ec2-….compute.amazonaws.com:8080` (the same address the EC2 console shows as *Public IPv4 DNS*) and log in. If your IP changes (another network), run `make can-ui-allow` again. `make can-ui-close` returns to tunnel-only. The page is plain HTTP, so use it on trusted networks.

**B. Session Manager tunnel (no open port, works with both profiles).** From a laptop with the AWS CLI and the Session Manager plugin:
```bash
make can-ui        # keep it running; open http://localhost:8080
```

Check: the message table shows 0x3A0, 0x3A1 and 0x3A2 at about 100 ms cycle, and "E2E" shows CRC ok.

## 9. Run the demo

Follow [demo-script.md](demo-script.md). Put the web app and the CAN UI side by side.

## Pausing between sessions (cheapest without redeploying)

```bash
make ccu-stop      # evening: only the CCU's 16 GB disk is billed while stopped
make ccu-start     # next day: ~2 min until the CCU is online again
make can-ui-password   # the instance gets a new public address after every start
```
The web app, your Cognito login and MFA stay as they are. If your laptop's IP changed, run `make can-ui-allow IP=<new ip>`.

## 10. Tear down

```bash
make destroy       # removes the certificate + SSM parameters, then both stacks
```
Check: no `Vdvc*` stacks remain in CloudFormation (main region and us-east-1).

---

## Troubleshooting

| Symptom | Where to look | Fix |
|---|---|---|
| CCU shows "offline" | `make shell`, then `sudo journalctl -u vdvc-ccu-bridge -n 50` | `identity not provisioned` → run `make provision`. TLS/connect errors → check that the cert is attached to the thing and the policy |
| `vdvc-ccu-bridge` keeps restarting | `sudo systemctl status vdvc-identity` | SSM parameters missing, or the instance role cannot read them |
| CAN UI empty | `cat /etc/vdvc/can.env` | `udp_multicast` means the vcan module was unavailable. The demo still works, but `candump` won't show frames |
| Microphone does nothing | Browser console | Allow microphone access. The page must be on the CloudFront HTTPS URL (or localhost) |
| "no AWS credentials from Cognito Identity Pool" | Browser console | Sign out and in again; check `identityPoolId` in `/config.json` |
| Every command says `rules` | Lambda logs (`/aws/lambda/...ApiFunction...`) | Model ID wrong or no access: see step 3 |
| Ack `expired` | Clock of the CCU | `chronyc tracking` on the instance (AL2023 uses Amazon Time Sync) |
| Ack `rejected: ... km/h` | CAN UI speed field | Set the speed to 0 to allow ESP off |
| Deploy fails on `AWS::IoT::Logging` | CloudFormation events | IoT logging already exists in this region: set `enableIotLogging` to `false` |
| `cdk destroy` fails on the thing | CloudFormation events | Run `./scripts/deprovision-ccu-identity.sh` first (`make destroy` does this) |

### Updating the CCU code
Change files in `ccu/`, then run `make deploy`. The instance is **replaced** (immutable deploy, `userDataCausesReplacement`). The new instance fetches the same identity from SSM, so you don't need to provision again.

### Local development of the web app
Set `allowLocalhostCors: true`, deploy, then copy the deployed `/config.json` (from `WebUrl/config.json`) to `frontend/public/config.json` and run `make local-dev`.
