#!/usr/bin/env bash
# Shell on an instance through Session Manager (no SSH).
#   bash scripts/shell.sh ccu       sudo journalctl -u vdvc-v2c-pipeline -u vdvc-tool2can-mcp -f ; candump -c -a vcan0
#   bash scripts/shell.sh gateway   sudo journalctl -u vdvc-gateway -f
source "$(dirname "$0")/lib.sh"
require_stack
case "${1:-ccu}" in
  ccu) aws ssm start-session --target "$(output CcuInstanceId)" ;;
  gateway|gw) aws ssm start-session --target "$(output GatewayInstanceId)" ;;
  *) echo "usage: shell.sh ccu|gateway" >&2; exit 1 ;;
esac
