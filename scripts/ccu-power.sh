#!/usr/bin/env bash
# Stops or starts the CCU instance to save cost between demo sessions.
#   bash scripts/ccu-power.sh stop|start|status
# While stopped, only the 16 GB disk is billed; everything else in the stack is pay-per-use.
source "$(dirname "$0")/lib.sh"
require_stack
INSTANCE=$(output CcuInstanceId)
case "${1:-status}" in
  stop)
    aws ec2 stop-instances --instance-ids "$INSTANCE" >/dev/null
    echo "stopping $INSTANCE ..."
    aws ec2 wait instance-stopped --instance-ids "$INSTANCE"
    echo "CCU stopped. Start it again with: make ccu-start"
    ;;
  start)
    aws ec2 start-instances --instance-ids "$INSTANCE" >/dev/null
    echo "starting $INSTANCE ..."
    aws ec2 wait instance-running --instance-ids "$INSTANCE"
    echo "CCU running. Services and the IoT connection come up within ~1-2 minutes."
    echo "Its public address changed: run make can-ui-password for the new CAN UI address."
    ;;
  status)
    aws ec2 describe-instances --instance-ids "$INSTANCE" \
      --query 'Reservations[0].Instances[0].[InstanceId,State.Name,PublicDnsName]' --output text
    ;;
  *) echo "usage: ccu-power.sh stop|start|status" >&2; exit 1 ;;
esac
