#!/usr/bin/env bash
# Recent service logs from both instances via SSM Run Command (no session plugin needed).
#   bash scripts/logs.sh [lines]
source "$(dirname "$0")/lib.sh"
require_stack
N=${1:-60}
echo "===== gateway (vdvc-gateway) ====="
ssm_run "$(output GatewayInstanceId)" "journalctl -u vdvc-gateway -n $N --no-pager -o cat || tail -n $N /var/log/cloud-init-output.log" 60 || true
echo
echo "===== CCU (v2c-pipeline, tool2can-MCP, ESP simulator) ====="
ssm_run "$(output CcuInstanceId)" "journalctl -u vdvc-v2c-pipeline -u vdvc-tool2can-mcp -u vdvc-esp-sim -n $N --no-pager -o short-iso || tail -n $N /var/log/cloud-init-output.log" 60 || true
