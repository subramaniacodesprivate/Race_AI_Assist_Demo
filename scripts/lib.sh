#!/usr/bin/env bash
# Shared helpers for the operator scripts. Reads region/stack from env or infra/cdk.json.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

ctx() { python3 -c "import json,sys;print(json.load(open('$ROOT/infra/cdk.json'))['context'].get('$1','$2'))"; }

REGION=${AWS_REGION:-${AWS_DEFAULT_REGION:-$(ctx region ap-south-1)}}
STACK=${STACK:-"$(ctx stackPrefix Vdvc)Stack"}
export AWS_REGION=$REGION AWS_DEFAULT_REGION=$REGION

output() {
  aws cloudformation describe-stacks --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" --output text
}
