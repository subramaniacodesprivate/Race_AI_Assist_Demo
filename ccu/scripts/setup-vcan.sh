#!/usr/bin/env bash
# Creates the virtual CAN interface vcan0. Falls back to python-can's UDP multicast
# bus if the vcan kernel module is not available for the running kernel.
# Writes the result to /etc/vdvc/can.env, which the VDVC services read.
set -euo pipefail

ENV_FILE=/etc/vdvc/can.env
mkdir -p /etc/vdvc

load_vcan() {
  modprobe vcan 2>/dev/null && return 0
  local kver; kver=$(uname -r)
  local major; major=$(echo "$kver" | grep -oP '^\d+\.\d+' || true)
  # AL2023 packages extra modules per kernel flavour (kernel-modules-extra or kernel6.x-modules-extra)
  dnf install -y -q "kernel-modules-extra-${kver}" 2>/dev/null \
    || dnf install -y -q "kernel${major}-modules-extra-${kver}" 2>/dev/null \
    || true
  modprobe vcan 2>/dev/null
}

if load_vcan; then
  if ! ip link show vcan0 >/dev/null 2>&1; then
    ip link add dev vcan0 type vcan
  fi
  ip link set up vcan0
  printf 'CAN_INTERFACE=socketcan\nCAN_CHANNEL=vcan0\n' > "$ENV_FILE"
  echo "vcan0 is up (SocketCAN). Use: candump vcan0"
else
  printf 'CAN_INTERFACE=udp_multicast\n' > "$ENV_FILE"
  echo "vcan module unavailable for kernel $(uname -r); using python-can udp_multicast bus" >&2
fi
chmod 0644 "$ENV_FILE"
