#!/usr/bin/env bash
# Installs the VDVC cloud gateway on Amazon Linux 2023 (arm64 / Graviton).
# Called by EC2 user data with the unpacked CDK asset as working directory and
# /etc/vdvc/gateway.env already written (channel ARNs, Bedrock region and model ids).
#
#   ./deploy/install.sh            # docker (default, like the reference: container with host networking)
#   GATEWAY_RUNTIME=venv ./deploy/install.sh   # plain Python venv + systemd
#
# If the docker build fails (e.g. a registry is unreachable) it falls back to the venv runtime.
# Safe to re-run.
set -euo pipefail
SRC_DIR=$(cd "$(dirname "$0")/.." && pwd)
RUNTIME=${GATEWAY_RUNTIME:-docker}
APP=/opt/vdvc-gateway
test -r /etc/vdvc/gateway.env || { echo "/etc/vdvc/gateway.env missing" >&2; exit 1; }
chmod 0640 /etc/vdvc/gateway.env

echo "== OS updates =="
dnf upgrade -y --releasever=latest

id vdvcgw >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin vdvcgw
chgrp vdvcgw /etc/vdvc/gateway.env

rm -rf "$APP/app.new" && mkdir -p "$APP/app.new"
cp -r "$SRC_DIR/vdvc_gateway" "$SRC_DIR/specs" "$SRC_DIR/gateway_server.py" "$SRC_DIR/requirements.txt" "$SRC_DIR/Dockerfile" "$SRC_DIR/.dockerignore" "$APP/app.new/"
rm -rf "$APP/app" && mv "$APP/app.new" "$APP/app"
chown -R root:root "$APP/app" && chmod -R go-w "$APP/app"

install_docker() {
  # errexit does not apply inside a function called from `if`, so check each step
  dnf install -y -q docker || return 1
  systemctl enable --now docker || return 1
  docker build --pull -t vdvc-gateway:latest "$APP/app" || return 1
  cat > /etc/systemd/system/vdvc-gateway.service <<'UNIT'
[Unit]
Description=VDVC cloud gateway (docker, host network): KVS WebRTC master, Nova 2 Sonic, tool tunnel
After=docker.service network-online.target
Requires=docker.service
Wants=network-online.target

[Service]
ExecStartPre=-/usr/bin/docker rm -f vdvc-gateway
ExecStart=/usr/bin/docker run --rm --name vdvc-gateway --network host --env-file /etc/vdvc/gateway.env \
  --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --memory 1200m --pids-limit 256 \
  vdvc-gateway:latest --kvs
ExecStop=/usr/bin/docker stop -t 10 vdvc-gateway
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
  echo docker > "$APP/runtime"
}

install_venv() {
  local PY=""
  for v in 3.12 3.11; do
    if dnf install -y -q "python$v" "python$v-pip"; then PY=$(command -v "python$v"); break; fi
  done
  [ -n "$PY" ] || { echo "no python 3.11+ available" >&2; exit 1; }
  [ -x "$APP/venv/bin/python" ] || "$PY" -m venv "$APP/venv"
  "$APP/venv/bin/pip" install -q --upgrade pip
  "$APP/venv/bin/pip" install -q -r "$APP/app/requirements.txt"
  cat > /etc/systemd/system/vdvc-gateway.service <<'UNIT'
[Unit]
Description=VDVC cloud gateway (venv): KVS WebRTC master, Nova 2 Sonic, tool tunnel
After=network-online.target
Wants=network-online.target

[Service]
User=vdvcgw
Group=vdvcgw
EnvironmentFile=/etc/vdvc/gateway.env
Environment=VDVC_SPECS_DIR=/opt/vdvc-gateway/app/specs PYTHONPATH=/opt/vdvc-gateway/app
ExecStart=/opt/vdvc-gateway/venv/bin/python /opt/vdvc-gateway/app/gateway_server.py --kvs
Restart=always
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictNamespaces=yes
RestrictSUIDSGID=yes
LockPersonality=yes
CapabilityBoundingSet=
UMask=0077

[Install]
WantedBy=multi-user.target
UNIT
  echo venv > "$APP/runtime"
}

if [ "$RUNTIME" = "docker" ]; then
  if ! install_docker; then
    echo "docker install/build failed; falling back to the venv runtime" >&2
    install_venv
  fi
else
  install_venv
fi

systemctl daemon-reload
systemctl enable vdvc-gateway.service

rc=0; dnf needs-restarting -r >/dev/null 2>&1 || rc=$?
if [ "$rc" -eq 1 ]; then
  echo "kernel or core libraries updated; rebooting (the gateway starts on boot)"
  systemctl reboot
else
  systemctl restart vdvc-gateway.service
  echo "gateway installed ($(cat $APP/runtime)) and started"
fi
