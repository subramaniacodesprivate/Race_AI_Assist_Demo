#!/usr/bin/env bash
# Shared helpers for the operator scripts. Reads region/stack from env or infra/cdk.json.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

ctx() { python3 -c "import json,sys;print(json.load(open('$ROOT/infra/cdk.json'))['context'].get('$1','$2'))"; }

REGION=${AWS_REGION:-${AWS_DEFAULT_REGION:-$(ctx region ap-south-1)}}
STACK=${STACK:-"$(ctx stackPrefix Vdvc)Stack"}
export AWS_REGION=$REGION AWS_DEFAULT_REGION=$REGION
# No interactive pager (less) for AWS CLI output in scripts
export AWS_PAGER=""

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

# Runs a shell command on an instance via SSM Run Command and prints its output.
#   ssm_run <instance-id> <command> [timeout-seconds]
ssm_run() {
  local instance=$1 cmd=$2 timeout=${3:-120} id status
  id=$(python3 - "$instance" "$cmd" "$timeout" <<'PY'
import json, subprocess, sys
inst, cmd, timeout = sys.argv[1], sys.argv[2], sys.argv[3]
params = json.dumps({"commands": [cmd], "executionTimeout": [timeout]})
out = subprocess.run(["aws", "ssm", "send-command", "--instance-ids", inst, "--document-name", "AWS-RunShellScript",
                      "--comment", "vdvc operator script", "--parameters", params, "--query", "Command.CommandId", "--output", "text"],
                     check=True, capture_output=True, text=True)
print(out.stdout.strip())
PY
  ) || return 1
  for _ in $(seq 1 $((timeout / 2 + 10))); do
    status=$(aws ssm get-command-invocation --command-id "$id" --instance-id "$instance" --query Status --output text 2>/dev/null || echo Pending)
    case "$status" in Pending|InProgress|Delayed) sleep 2 ;; *) break ;; esac
  done
  aws ssm get-command-invocation --command-id "$id" --instance-id "$instance" --query StandardOutputContent --output text
  local err; err=$(aws ssm get-command-invocation --command-id "$id" --instance-id "$instance" --query StandardErrorContent --output text)
  [ -n "$err" ] && [ "$err" != "None" ] && echo "$err" >&2
  [ "$status" = "Success" ]
}
