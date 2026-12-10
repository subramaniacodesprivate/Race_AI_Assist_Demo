#!/usr/bin/env bash
# Runs on the gateway instance (via SSM): checks Nova 2 Sonic and the reasoner with the instance role.
set -euo pipefail
APP=/opt/vdvc-gateway
if [ "$(cat $APP/runtime 2>/dev/null)" = "docker" ]; then
  docker run --rm --network host --env-file /etc/vdvc/gateway.env vdvc-gateway:latest --selftest
else
  set -a; . /etc/vdvc/gateway.env; set +a
  VDVC_SPECS_DIR=$APP/app/specs PYTHONPATH=$APP/app "$APP/venv/bin/python" "$APP/app/gateway_server.py" --selftest
fi
