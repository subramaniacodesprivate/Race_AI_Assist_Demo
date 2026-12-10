#!/usr/bin/env bash
# Stops or starts both demo instances (cloud gateway + CCU) to save cost between sessions.
#   bash scripts/power.sh stop|start|status
# While stopped only the two disks (36 GB gp3) are billed; KVS and Bedrock are pay-per-use.
source "$(dirname "$0")/lib.sh"
require_stack
IDS="$(output GatewayInstanceId) $(output CcuInstanceId)"
case "${1:-status}" in
  stop)
    aws ec2 stop-instances --instance-ids $IDS >/dev/null
    echo "stopping $IDS ..."
    aws ec2 wait instance-stopped --instance-ids $IDS
    echo "Stopped. Start again with: make start"
    ;;
  start)
    aws ec2 start-instances --instance-ids $IDS >/dev/null
    echo "starting $IDS ..."
    aws ec2 wait instance-running --instance-ids $IDS
    echo "Running. Gateway and CCU connect to each other within ~1-2 minutes (make status shows it)."
    echo "The CCU's public address changed: make can-ui-password shows the new CAN UI address."
    ;;
  status)
    aws ec2 describe-instances --instance-ids $IDS \
      --query 'Reservations[].Instances[].[Tags[?Key==`aws:cloudformation:logical-id`]|[0].Value,InstanceId,State.Name,PublicDnsName]' --output table
    ;;
  *) echo "usage: power.sh stop|start|status" >&2; exit 1 ;;
esac
