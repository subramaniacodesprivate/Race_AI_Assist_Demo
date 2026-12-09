#!/usr/bin/env bash
# Creates (or rotates) the X.509 device identity of the simulated CCU in AWS IoT Core
# and hands it to the Graviton instance through SSM Parameter Store.
#
#   ./scripts/provision-ccu-identity.sh
#
# What it does:
#   1. aws iot create-keys-and-certificate (RSA 2048, created by AWS IoT, active)
#   2. attaches the stack's least-privilege IoT policy and the thing
#   3. stores cert (String) + private key (SecureString, KMS) under /vdvc/<thing>/
#   4. deletes the local copy of the key, retires the previous certificate (rotation)
#   5. restarts the identity + bridge services on the instance through SSM Run Command
#
# Run from a machine with admin-level AWS credentials (e.g. AWS CloudShell).
# Production alternative: generate the key on the device and use a CSR or fleet provisioning.
source "$(dirname "$0")/lib.sh"
require_stack

THING=$(output CcuThingName)
POLICY=$(output CcuPolicyName)
INSTANCE=$(output CcuInstanceId)
PREFIX="/vdvc/$THING"
echo "Region $REGION · stack $STACK · thing $THING · policy $POLICY"

OLD_CERT_ARN=$(aws ssm get-parameter --name "$PREFIX/certificate-arn" --query Parameter.Value --output text 2>/dev/null || true)
ENDPOINT=$(aws iot describe-endpoint --endpoint-type iot:Data-ATS --query endpointAddress --output text)

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
chmod 700 "$TMP"

CERT_ARN=$(aws iot create-keys-and-certificate --set-as-active \
  --certificate-pem-outfile "$TMP/cert.pem" --private-key-outfile "$TMP/key.pem" \
  --query certificateArn --output text)
echo "created certificate $CERT_ARN"

aws iot attach-policy --policy-name "$POLICY" --target "$CERT_ARN"
aws iot attach-thing-principal --thing-name "$THING" --principal "$CERT_ARN"

aws ssm put-parameter --name "$PREFIX/certificate-pem" --type String --overwrite --value "file://$TMP/cert.pem" >/dev/null
aws ssm put-parameter --name "$PREFIX/private-key" --type SecureString --overwrite --value "file://$TMP/key.pem" >/dev/null
aws ssm put-parameter --name "$PREFIX/iot-endpoint" --type String --overwrite --value "$ENDPOINT" >/dev/null
aws ssm put-parameter --name "$PREFIX/certificate-arn" --type String --overwrite --value "$CERT_ARN" >/dev/null
echo "stored identity in SSM Parameter Store under $PREFIX/ (private key as SecureString)"

if [[ -n "$OLD_CERT_ARN" && "$OLD_CERT_ARN" != "None" && "$OLD_CERT_ARN" != "$CERT_ARN" ]]; then
  OLD_ID=${OLD_CERT_ARN##*/}
  echo "retiring previous certificate $OLD_ID"
  aws iot detach-thing-principal --thing-name "$THING" --principal "$OLD_CERT_ARN" 2>/dev/null || true
  aws iot detach-policy --policy-name "$POLICY" --target "$OLD_CERT_ARN" 2>/dev/null || true
  aws iot update-certificate --certificate-id "$OLD_ID" --new-status INACTIVE 2>/dev/null || true
  aws iot delete-certificate --certificate-id "$OLD_ID" 2>/dev/null || true
fi

echo "restarting CCU services on $INSTANCE"
CMD_ID=$(aws ssm send-command --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --comment "vdvc: reload IoT identity" \
  --parameters 'commands=["systemctl restart vdvc-identity.service","systemctl restart vdvc-ccu-bridge.service","sleep 3","systemctl --no-pager --lines=5 status vdvc-ccu-bridge.service || true"]' \
  --query Command.CommandId --output text)
aws ssm wait command-executed --command-id "$CMD_ID" --instance-id "$INSTANCE" 2>/dev/null || true
aws ssm get-command-invocation --command-id "$CMD_ID" --instance-id "$INSTANCE" --query StandardOutputContent --output text | tail -8
echo "done. The web app should now show the CCU as online."
