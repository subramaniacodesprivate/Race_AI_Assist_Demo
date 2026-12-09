#!/usr/bin/env bash
# Installs the VDVC CCU simulator on Amazon Linux 2023 (arm64 / Graviton).
# Called by EC2 user data with the unpacked CDK asset as working directory:
#   ./scripts/install.sh <thing-name>
# Safe to re-run (idempotent) to deploy a new version.
set -euo pipefail

THING_NAME=${1:?usage: install.sh <thing-name>}
SRC_DIR=$(cd "$(dirname "$0")/.." && pwd)
APP_DIR=/opt/vdvc/app
VENV=/opt/vdvc/venv

echo "== OS updates (security findings: keep packages current) =="
dnf upgrade -y --releasever=latest
PY=""
for v in 3.12 3.11; do
  if dnf install -y -q "python$v" "python$v-pip" "python$v-devel"; then PY=$(command -v "python$v"); break; fi
done
[ -n "$PY" ] || { echo "no python 3.11+ package available" >&2; exit 1; }
dnf install -y -q gcc iproute
dnf install -y -q can-utils || echo "can-utils not available (candump is optional)"

echo "== service user =="
id vdvc >/dev/null 2>&1 || useradd --system --home-dir /var/lib/vdvc --create-home --shell /sbin/nologin vdvc
install -d -o vdvc -g vdvc -m 0750 /var/lib/vdvc
install -d -m 0755 /etc/vdvc
[ -f /var/lib/vdvc/sim.json ] || echo '{"speed_kph": 0}' > /var/lib/vdvc/sim.json
chown vdvc:vdvc /var/lib/vdvc/sim.json

echo "== application =="
rm -rf "$APP_DIR.new" && mkdir -p "$APP_DIR.new"
cp -r "$SRC_DIR/vdvc_ccu" "$SRC_DIR/specs" "$SRC_DIR/scripts" "$SRC_DIR/requirements.txt" "$APP_DIR.new/"
rm -rf "$APP_DIR" && mv "$APP_DIR.new" "$APP_DIR"
chown -R root:root "$APP_DIR" && chmod -R go-w "$APP_DIR"
[ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q -r "$APP_DIR/requirements.txt"

cat > /etc/vdvc/vdvc.env <<EOF
VDVC_THING_NAME=${THING_NAME}
VDVC_SPECS_DIR=${APP_DIR}/specs
VDVC_SIM_FILE=/var/lib/vdvc/sim.json
PYTHONPATH=${APP_DIR}
LOG_LEVEL=INFO
EOF
chmod 0644 /etc/vdvc/vdvc.env

echo "== systemd units =="
install -m 0644 "$SRC_DIR"/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable vdvc-vcan.service vdvc-identity.service vdvc-esp-sim.service vdvc-ccu-bridge.service vdvc-can-ui.service

needs_reboot() {
  # dnf needs-restarting -r: exit 1 = reboot required, 0 = not required
  local rc=0
  dnf needs-restarting -r >/dev/null 2>&1 || rc=$?
  [ "$rc" -eq 1 ]
}

if ! needs_reboot; then
  systemctl restart vdvc-vcan.service
  systemctl restart vdvc-esp-sim.service vdvc-can-ui.service
  systemctl restart vdvc-identity.service || echo "identity not provisioned yet; bridge will start once it is"
  systemctl restart vdvc-ccu-bridge.service || true
  echo "installed and started"
else
  echo "kernel or core libraries updated; rebooting to apply them (services start on boot)"
  systemctl reboot
fi
