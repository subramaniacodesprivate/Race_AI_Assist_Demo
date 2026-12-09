#!/usr/bin/env bash
# Fetches the CCU's AWS IoT identity from SSM Parameter Store and writes it to disk
# with tight permissions. Run by vdvc-identity.service at boot.
#
# Parameters (created by scripts/provision-ccu-identity.sh from the operator machine):
#   /vdvc/<thing>/certificate-pem   String
#   /vdvc/<thing>/private-key       SecureString (KMS-encrypted)
#   /vdvc/<thing>/iot-endpoint      String
set -euo pipefail
source /etc/vdvc/vdvc.env

TOKEN=$(curl -sS -X PUT "http://169.254.169.254/latest/api/token" -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
REGION=$(curl -sS -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/placement/region)
PREFIX="/vdvc/${VDVC_THING_NAME}"
CERT_DIR=/etc/vdvc/certs

get() { aws ssm get-parameter --region "$REGION" --name "$1" "${@:2}" --query Parameter.Value --output text; }

if ! ENDPOINT=$(get "$PREFIX/iot-endpoint" 2>/dev/null); then
  echo "IoT identity not provisioned yet ($PREFIX/*). Run scripts/provision-ccu-identity.sh." >&2
  exit 1
fi

umask 077
mkdir -p "$CERT_DIR"
get "$PREFIX/certificate-pem" > "$CERT_DIR/device.pem.crt.tmp"
get "$PREFIX/private-key" --with-decryption > "$CERT_DIR/private.pem.key.tmp"
mv "$CERT_DIR/device.pem.crt.tmp" "$CERT_DIR/device.pem.crt"
mv "$CERT_DIR/private.pem.key.tmp" "$CERT_DIR/private.pem.key"
chown -R vdvc:vdvc "$CERT_DIR"
chmod 0700 "$CERT_DIR"
chmod 0600 "$CERT_DIR"/*

printf 'VDVC_IOT_ENDPOINT=%s\n' "$ENDPOINT" > /etc/vdvc/iot.env
chmod 0644 /etc/vdvc/iot.env
echo "IoT identity for ${VDVC_THING_NAME} installed, endpoint ${ENDPOINT}"
