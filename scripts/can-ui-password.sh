#!/usr/bin/env bash
# Prints the direct CAN UI address and its password (read from the instance via SSM Run Command).
source "$(dirname "$0")/lib.sh"
require_stack
URL=$(output CanUiUrl)
if [[ -z "$URL" || "$URL" == "None" ]]; then
  echo "Direct CAN UI access is off. Enable it with: make can-ui-allow IP=<your laptop's public IP>" >&2
  exit 1
fi
INSTANCE=$(output CcuInstanceId)
# The public address changes on every stop/start, so read it live instead of the deploy-time output.
DNS=$(aws ec2 describe-instances --instance-ids "$INSTANCE" --query 'Reservations[0].Instances[0].PublicDnsName' --output text)
if [[ -z "$DNS" || "$DNS" == "None" ]]; then
  echo "The CCU instance has no public address right now (stopped?). Run: make ccu-start" >&2
  exit 1
fi
URL="http://$DNS:8080"
CMD_ID=$(aws ssm send-command --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --comment "vdvc: read CAN UI password" \
  --parameters 'commands=["sed -n s/^CAN_UI_PASSWORD=//p /etc/vdvc/can-ui.env"]' \
  --query Command.CommandId --output text)
aws ssm wait command-executed --command-id "$CMD_ID" --instance-id "$INSTANCE" 2>/dev/null || true
PW=$(aws ssm get-command-invocation --command-id "$CMD_ID" --instance-id "$INSTANCE" --query StandardOutputContent --output text | tr -d '[:space:]')
if [[ -z "$PW" ]]; then
  echo "No password on the instance yet: it is probably still installing. Try again in a minute." >&2
  exit 1
fi
echo "CAN UI:   $URL"
echo "User:     vdvc"
echo "Password: $PW"
echo "(only reachable from the IP you allowed; the EC2 console shows the same address as 'Public IPv4 DNS')"
