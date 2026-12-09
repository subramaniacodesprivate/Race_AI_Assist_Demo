#!/usr/bin/env bash
# Opens the CAN UI that runs on the Graviton instance (127.0.0.1:8080 there) on
# http://localhost:8080 here, through an SSM Session Manager port forward.
# No inbound port, public IP or SSH key is involved.
# Needs the AWS CLI Session Manager plugin:
#   https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html
source "$(dirname "$0")/lib.sh"
require_stack
LOCAL_PORT=${1:-8080}
INSTANCE=$(output CcuInstanceId)
echo "CAN UI → http://localhost:$LOCAL_PORT  (Ctrl+C to close)"
aws ssm start-session --target "$INSTANCE" \
  --document-name AWS-StartPortForwardingSession \
  --parameters "{\"portNumber\":[\"8080\"],\"localPortNumber\":[\"$LOCAL_PORT\"]}"
