#!/usr/bin/env bash
# Opens a shell on the CCU instance through Session Manager (no SSH).
# Useful commands once inside:
#   sudo journalctl -u vdvc-ccu-bridge -f        # MQTT <-> CAN bridge log
#   sudo journalctl -u vdvc-esp-sim -f           # simulated ESP log
#   candump -c -a vcan0                          # raw CAN traffic (if vcan is used)
#   cat /etc/vdvc/can.env                        # socketcan or udp_multicast fallback
source "$(dirname "$0")/lib.sh"
require_stack
aws ssm start-session --target "$(output CcuInstanceId)"
