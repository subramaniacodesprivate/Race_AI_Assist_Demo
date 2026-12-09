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

# Stops with a clear message when the stack is not (successfully) deployed yet.
require_stack() {
  local st
  st=$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NOT_DEPLOYED)
  case "$st" in
    CREATE_COMPLETE|UPDATE_COMPLETE|UPDATE_ROLLBACK_COMPLETE) ;;
    *) echo "Stack $STACK in $REGION is $st. Run 'make bootstrap' and 'make deploy' first (or wait until the deploy finishes)." >&2; exit 1 ;;
  esac
}
