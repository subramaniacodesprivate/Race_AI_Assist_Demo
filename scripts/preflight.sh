#!/usr/bin/env bash
# Pre-deployment checks for an AWS account. Read-only, except that the first test call to a
# Bedrock model subscribes the account to it (that is how Bedrock enables models now).
#   make preflight      (or: bash scripts/preflight.sh)
# Prints PASS / WARN / FAIL per check and exits non-zero if any FAIL.
set -uo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

ctx() { python3 -c "import json;v=json.load(open('$ROOT/infra/cdk.json'))['context'].get('$1','$2');print(str(v).lower() if isinstance(v,bool) else v)"; }
REGION=$(ctx region ap-south-1)
export AWS_PAGER=""
CCU_ID=$(ctx ccuId ccu-sim-01)
BR=$(ctx bedrockRegion ap-northeast-1)
SONIC=$(ctx sonicModelId amazon.nova-2-sonic-v1:0)
REASONER=$(ctx reasonerModelId global.anthropic.claude-sonnet-4-6)
FALLBACK=$(ctx reasonerFallbackModelId "")
if [ -z "$FALLBACK" ]; then case "$BR" in ap-*) FALLBACK=apac.amazon.nova-lite-v1:0 ;; eu-*) FALLBACK=eu.amazon.nova-lite-v1:0 ;; *) FALLBACK=us.amazon.nova-lite-v1:0 ;; esac; fi
INSTANCE_TYPE=$(ctx instanceType t4g.small)
GW_TYPE=$(ctx gatewayInstanceType t4g.small)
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
[ -d "$ROOT/infra/node_modules" ] && pass "npm dependencies installed" || fail "run: make setup-deploy"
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

section "CDK bootstrap (own toolkit stack $TOOLKIT, does not touch other CDK apps)"
for r in "$REGION"; do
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
case "$existing" in
  NONE) pass "${PREFIX}Stack not deployed yet" ;;
  *ROLLBACK_FAILED|*_IN_PROGRESS) fail "${PREFIX}Stack is $existing: wait for it to finish, or (ROLLBACK_FAILED) continue the rollback in the CloudFormation console" ;;
  *) warn "${PREFIX}Stack already exists: $existing (deploy will update it)" ;;
esac

section "Compute and network capacity"
for T in $(echo "$INSTANCE_TYPE $GW_TYPE" | tr ' ' '\n' | sort -u); do
  if aws ec2 describe-instance-type-offerings --region "$REGION" --location-type availability-zone \
      --filters "Name=instance-type,Values=$T" "Name=location,Values=${REGION}a,${REGION}b" \
      --query 'length(InstanceTypeOfferings)' --output text 2>/dev/null | grep -q '^2$'; then
    pass "$T offered in ${REGION}a and ${REGION}b"
  else
    fail "$T not offered in both AZs: change instanceType / gatewayInstanceType (e.g. t4g.medium, m7g.medium)"
  fi
done
AZ=$(ctx instanceAz b); case "$AZ" in ?) AZ="${REGION}${AZ}" ;; esac
pass "both instances go to $AZ (instanceAz in infra/cdk.json; switch between a and b if EC2 reports insufficient capacity)"
vpcs=$(aws ec2 describe-vpcs --region "$REGION" --query 'length(Vpcs)' --output text 2>/dev/null || echo 0)
[ "$vpcs" -lt 5 ] && pass "VPCs in region: $vpcs (default quota 5, needs 1 more)" || warn "VPCs in region: $vpcs: the default quota of 5 may be reached"
if [ "$NAT" = "true" ]; then
  eips=$(aws ec2 describe-addresses --region "$REGION" --query 'length(Addresses)' --output text 2>/dev/null || echo 0)
  [ "$eips" -lt 5 ] && pass "Elastic IPs in region: $eips (NAT gateway needs 1)" || warn "Elastic IPs in region: $eips: the default quota of 5 may be reached"
else
  pass "natGateway=false: no NAT gateway or Elastic IP; gateway and CCU get public IPs with no inbound rules"
fi
ebs_default=$(aws ec2 get-ebs-encryption-by-default --region "$REGION" --query EbsEncryptionByDefault --output text 2>/dev/null || echo unknown)
pass "instance disks are encrypted explicitly (account-wide EBS default encryption is $ebs_default and is left unchanged)"

section "Kinesis Video Streams WebRTC ($REGION)"
aws kinesisvideo list-signaling-channels --region "$REGION" --max-results 1 >/dev/null 2>&1 \
  && pass "KVS signaling API available" || fail "cannot call Kinesis Video Streams in $REGION (permissions or SCP)"

section "Amazon Bedrock in $BR (Nova 2 Sonic is in-region only: us-east-1, us-west-2, eu-north-1, ap-northeast-1)"
case "$BR" in us-east-1|us-west-2|eu-north-1|ap-northeast-1) pass "bedrockRegion $BR hosts Nova 2 Sonic" ;; *) fail "bedrockRegion $BR does not host Nova 2 Sonic" ;; esac
if st=$(aws bedrock get-foundation-model --region "$BR" --model-identifier "$SONIC" --query 'modelDetails.modelLifecycle.status' --output text 2>&1); then
  pass "$SONIC: $st"
else
  fail "$SONIC not available in $BR: ${st##*: }"
fi
converse() {  # converse <model> -> prints first words of the answer or the error
  aws bedrock-runtime converse --region "$BR" --model-id "$1" \
    --messages '[{"role":"user","content":[{"text":"Reply with the single word OK."}]}]' \
    --inference-config '{"maxTokens":10}' --query 'output.message.content[0].text' --output text 2>&1
}
echo "  test call to the reasoner $REASONER (first call also subscribes the account to the model) ..."
if out=$(converse "$REASONER"); then
  pass "reasoner $REASONER answers: $(echo "$out" | head -c 40)"
else
  case "$out" in
    *"use case"*|*"use-case"*|*"Model use case details"*) warn "Claude Sonnet needs the one-time Anthropic use-case form: Bedrock console ($BR) > Model catalog > Claude Sonnet > submit, then wait ~15 min. Until then the gateway uses $FALLBACK." ;;
    *AccessDenied*|*"not authorized"*) warn "no access to $REASONER yet ($(echo "$out" | tail -n1 | head -c 160)). The gateway falls back to $FALLBACK." ;;
    *) warn "$REASONER not usable: $(echo "$out" | tail -n1 | head -c 200). The gateway falls back to $FALLBACK." ;;
  esac
fi
if out=$(converse "$FALLBACK"); then pass "fallback reasoner $FALLBACK answers"; else fail "fallback $FALLBACK not usable: $(echo "$out" | tail -n1 | head -c 200)"; fi

section "Cognito and v1 leftovers"
aws cognito-idp list-user-pools --region "$REGION" --max-results 1 >/dev/null 2>&1 \
  && pass "Amazon Cognito available" || fail "cannot call Amazon Cognito in $REGION"
if p=$(aws iot list-thing-principals --region "$REGION" --thing-name "$CCU_ID" --query 'length(principals)' --output text 2>/dev/null); then
  [ "$p" != "0" ] && warn "v1 IoT certificate still attached to $CCU_ID: make deploy removes it first (scripts/cleanup-v1.sh)" || pass "v1 IoT thing $CCU_ID has no certificate (CloudFormation removes the thing)"
else
  pass "no v1 IoT thing"
fi

section "Cost guard"
budgets=$(aws budgets describe-budgets --account-id "$ACCOUNT" --query 'length(Budgets)' --output text 2>/dev/null || echo 0)
if [ "$budgets" != "0" ] && [ "$budgets" != "None" ]; then
  pass "AWS Budgets: $budgets budget(s) configured"
else
  warn "no AWS Budget: create a free alert, e.g. USD 20/month -> Billing console > Budgets > Create budget (monthly cost budget, e-mail at 80%)"
fi
warn "two t4g.small instances run ~USD 0.034/hour together (Mumbai); make stop when you are done"
[ "$NAT" = "true" ] && warn "natGateway=true: NAT gateway costs ~USD 1.4/day"
[ "$(ctx cognitoPlus false)" = "true" ] && warn "cognitoPlus=true: Cognito Plus is billed per active user"

echo
if [ "$FAILS" -eq 0 ]; then
  echo "Preflight OK for account $ACCOUNT. Next: make bootstrap (if warned above), then make deploy."
else
  echo "Preflight found $FAILS blocking issue(s). Fix them, then run make preflight again."
  exit 1
fi
