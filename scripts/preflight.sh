#!/usr/bin/env bash
# Pre-deployment checks for an AWS (sandbox) account. Read-only: it changes nothing.
#   make preflight      (or: bash scripts/preflight.sh)
# Prints PASS / WARN / FAIL per check and exits non-zero if any FAIL.
set -uo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

ctx() { python3 -c "import json;v=json.load(open('$ROOT/infra/cdk.json'))['context'].get('$1','$2');print(str(v).lower() if isinstance(v,bool) else v)"; }
REGION=$(ctx region ap-south-1)
THING=$(ctx ccuThingName ccu-sim-01)
MODEL=$(ctx bedrockModelId "")
ENABLE_WAF=$(ctx enableWaf true)
ENABLE_IOT_LOGGING=$(ctx enableIotLogging true)
INSTANCE_TYPE=$(ctx instanceType t4g.small)
PREFIX=$(ctx stackPrefix Vdvc)
NAT=$(ctx natGateway true)
TOOLKIT=$(python3 -c "import json;print(json.load(open('$ROOT/infra/cdk.json')).get('toolkitStackName','CDKToolkit'))")

FAILS=0
pass() { printf '  \033[32mPASS\033[0m %s\n' "$*"; }
warn() { printf '  \033[33mWARN\033[0m %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$*"; FAILS=$((FAILS + 1)); }
section() { printf '\n%s\n' "$*"; }

section "Tools"
command -v aws >/dev/null && pass "aws $(aws --version 2>&1 | cut -d' ' -f1)" || fail "AWS CLI v2 missing"
if command -v node >/dev/null; then
  major=$(node -p 'process.versions.node.split(".")[0]')
  [ "$major" -ge 20 ] && pass "node $(node --version)" || fail "node $(node --version): need 20 or newer"
else fail "node missing"; fi
command -v npm >/dev/null && pass "npm $(npm --version)" || fail "npm missing"
command -v python3 >/dev/null && pass "python3 $(python3 --version | cut -d' ' -f2) (only used by helper scripts here)" || fail "python3 missing"
[ -d "$ROOT/infra/node_modules" ] && [ -d "$ROOT/frontend/node_modules" ] && pass "npm dependencies installed" || fail "run: make setup-deploy"
command -v session-manager-plugin >/dev/null && pass "Session Manager plugin (needed for make can-ui)" \
  || warn "Session Manager plugin not found: install it on the machine where you open the CAN UI"

section "Identity and region ($REGION)"
if ID=$(aws sts get-caller-identity --output text --query '[Account,Arn]' 2>/dev/null); then
  pass "credentials: $ID"
else
  fail "no AWS credentials (aws sts get-caller-identity failed)"; echo; exit 1
fi
ACCOUNT=$(echo "$ID" | cut -f1)
case "$ID" in *":root") warn "signed in as the account root user: works, but an IAM admin user or IAM Identity Center is safer for day-to-day use" ;; esac
[ "${AWS_REGION:-${AWS_DEFAULT_REGION:-$REGION}}" = "$REGION" ] || warn "shell region ${AWS_REGION:-$AWS_DEFAULT_REGION} differs from cdk.json region $REGION (the Makefile uses cdk.json)"
AZS=$(aws ec2 describe-availability-zones --region "$REGION" --query 'AvailabilityZones[?State==`available`].ZoneName' --output text 2>/dev/null) \
  || { fail "cannot use region $REGION (not enabled, or blocked by an SCP)"; AZS=""; }
for az in "${REGION}a" "${REGION}b"; do
  echo "$AZS" | grep -qw "$az" && pass "AZ $az available" || fail "AZ $az not available (the VPC uses ${REGION}a and ${REGION}b)"
done
if [ "$ENABLE_WAF" = "true" ]; then
  aws ec2 describe-availability-zones --region us-east-1 --output text >/dev/null 2>&1 \
    && pass "us-east-1 reachable (WAF stack)" || fail "us-east-1 blocked: set enableWaf=false in infra/cdk.json"
fi

section "CDK bootstrap (own toolkit stack $TOOLKIT, does not touch other CDK apps)"
for r in "$REGION" $([ "$ENABLE_WAF" = "true" ] && echo us-east-1); do
  st=$(aws cloudformation describe-stacks --region "$r" --stack-name "$TOOLKIT" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NONE)
  case "$st" in
    *COMPLETE) pass "$TOOLKIT in $r: $st" ;;
    NONE) warn "$TOOLKIT not in $r yet: run make bootstrap" ;;
    *) fail "$TOOLKIT in $r is $st" ;;
  esac
done
other=$(aws cloudformation describe-stacks --region "$REGION" --stack-name CDKToolkit --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NONE)
[ "$other" = "NONE" ] || pass "default CDKToolkit (other CDK apps) found and will be left untouched"
existing=$(aws cloudformation describe-stacks --region "$REGION" --stack-name "${PREFIX}Stack" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NONE)
[ "$existing" = "NONE" ] && pass "${PREFIX}Stack not deployed yet" || warn "${PREFIX}Stack already exists: $existing (deploy will update it)"

section "Compute and network capacity"
if aws ec2 describe-instance-type-offerings --region "$REGION" --location-type availability-zone \
    --filters "Name=instance-type,Values=$INSTANCE_TYPE" "Name=location,Values=${REGION}a,${REGION}b" \
    --query 'length(InstanceTypeOfferings)' --output text 2>/dev/null | grep -q '^2$'; then
  pass "$INSTANCE_TYPE offered in ${REGION}a and ${REGION}b"
else
  fail "$INSTANCE_TYPE not offered in both AZs: change instanceType (e.g. t4g.medium, m7g.medium)"
fi
vpcs=$(aws ec2 describe-vpcs --region "$REGION" --query 'length(Vpcs)' --output text 2>/dev/null || echo 0)
[ "$vpcs" -lt 5 ] && pass "VPCs in region: $vpcs (default quota 5, needs 1 more)" || warn "VPCs in region: $vpcs: the default quota of 5 may be reached"
if [ "$NAT" = "true" ]; then
  eips=$(aws ec2 describe-addresses --region "$REGION" --query 'length(Addresses)' --output text 2>/dev/null || echo 0)
  [ "$eips" -lt 5 ] && pass "Elastic IPs in region: $eips (NAT gateway needs 1)" || warn "Elastic IPs in region: $eips: the default quota of 5 may be reached"
else
  pass "natGateway=false: no NAT gateway or Elastic IP; the CCU gets a public IP with no inbound rules"
fi
ebs_default=$(aws ec2 get-ebs-encryption-by-default --region "$REGION" --query EbsEncryptionByDefault --output text 2>/dev/null || echo unknown)
pass "CCU disk is encrypted explicitly (account-wide EBS default encryption is $ebs_default and is left unchanged)"

section "IoT Core"
ep=$(aws iot describe-endpoint --region "$REGION" --endpoint-type iot:Data-ATS --query endpointAddress --output text 2>/dev/null) \
  && pass "IoT data endpoint $ep" || fail "cannot reach AWS IoT Core in $REGION (permissions or SCP)"
if aws iot get-v2-logging-options --region "$REGION" >/dev/null 2>&1; then
  if [ "$ENABLE_IOT_LOGGING" = "true" ]; then
    fail "IoT logging is already configured in this account/region: set enableIotLogging=false in infra/cdk.json"
  else pass "IoT logging already configured (enableIotLogging=false, OK)"; fi
else
  if [ "$ENABLE_IOT_LOGGING" = "true" ]; then pass "IoT logging not configured yet (the stack will enable it account-wide)"
  else pass "IoT logging left untouched (enableIotLogging=false)"; fi
fi
aws iot describe-thing --region "$REGION" --thing-name "$THING" >/dev/null 2>&1 \
  && { [ "$existing" = "NONE" ] && fail "thing $THING already exists outside this stack: change ccuThingName" || pass "thing $THING belongs to the existing stack"; } \
  || pass "thing name $THING is free"

section "Amazon Bedrock"
if [ -z "$MODEL" ]; then
  warn "bedrockModelId is empty: the demo runs with the rules interpreter (fine for the five demo commands)"
else
  if out=$(aws bedrock-runtime converse --region "$REGION" --model-id "$MODEL" \
      --messages '[{"role":"user","content":[{"text":"Reply with OK"}]}]' \
      --inference-config '{"maxTokens":5}' --query 'output.message.content[0].text' --output text 2>&1); then
    pass "model $MODEL answers ($out)"
  else
    fail "model $MODEL not usable: ${out:0:160}"
  fi
fi

section "Transcribe and Cognito"
aws transcribe list-vocabularies --region "$REGION" --max-results 1 >/dev/null 2>&1 \
  && pass "Amazon Transcribe available" || warn "cannot call Amazon Transcribe in $REGION (permissions?); voice input would not work"
aws cognito-idp list-user-pools --region "$REGION" --max-results 1 >/dev/null 2>&1 \
  && pass "Amazon Cognito available" || fail "cannot call Amazon Cognito in $REGION"

section "Cost guard"
budgets=$(aws budgets describe-budgets --account-id "$ACCOUNT" --query 'length(Budgets)' --output text 2>/dev/null || echo 0)
if [ "$budgets" != "0" ] && [ "$budgets" != "None" ]; then
  pass "AWS Budgets: $budgets budget(s) configured"
else
  warn "no AWS Budget: create a free alert, e.g. USD 20/month -> Billing console > Budgets > Create budget (monthly cost budget, e-mail at 80%)"
fi
[ "$ENABLE_WAF" = "true" ] && warn "enableWaf=true: WAF web ACL costs ~USD 9/month"
[ "$NAT" = "true" ] && warn "natGateway=true: NAT gateway costs ~USD 1.4/day"
[ "$(ctx cognitoPlus false)" = "true" ] && warn "cognitoPlus=true: Cognito Plus is billed per active user"

echo
if [ "$FAILS" -eq 0 ]; then
  echo "Preflight OK for account $ACCOUNT. Next: make bootstrap (if warned above), then make deploy."
else
  echo "Preflight found $FAILS blocking issue(s). Fix them, then run make preflight again."
  exit 1
fi
