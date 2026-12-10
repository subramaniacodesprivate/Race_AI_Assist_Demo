#!/usr/bin/env bash
# Checks, from the gateway instance and with its own role, that Nova 2 Sonic answers with speech
# and that the reasoner (Claude Sonnet, or the fallback model) answers. Also shows whether the CCU
# is connected to the gateway.
source "$(dirname "$0")/lib.sh"
require_stack
GW=$(output GatewayInstanceId)
echo "Running the gateway self-test on $GW (takes ~20 s) ..."
ssm_run "$GW" "/opt/vdvc-gateway/src/deploy/selftest.sh 2>&1 | grep -v ' INFO '" 120 || { echo "self-test FAILED (see above)"; exit 1; }
echo
echo "Vehicle link (last gateway log lines about the CCU):"
ssm_run "$GW" "journalctl -u vdvc-gateway --no-pager -o cat | grep -E 'vehicle (hello|ccu|.*data channel)|answered' | tail -n 5" 60 || true
