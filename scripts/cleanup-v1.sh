#!/usr/bin/env bash
# Removes what v1 created outside CloudFormation: the CCU's AWS IoT certificate and its SSM
# parameters. CloudFormation cannot delete the v1 IoT thing/policy while a certificate is still
# attached, so `make deploy` runs this first. Idempotent; does nothing when there is nothing to do.
source "$(dirname "$0")/lib.sh"
THING=$(ctx ccuId ccu-sim-01)
PREFIX="/vdvc/$THING"
PRINCIPALS=$(aws iot list-thing-principals --thing-name "$THING" --query 'principals' --output text 2>/dev/null || true)
for CERT_ARN in $PRINCIPALS; do
  [ "$CERT_ARN" = "None" ] && continue
  ID=${CERT_ARN##*/}
  echo "v1 cleanup: removing IoT certificate $ID from $THING"
  aws iot detach-thing-principal --thing-name "$THING" --principal "$CERT_ARN"
  for P in $(aws iot list-attached-policies --target "$CERT_ARN" --query 'policies[].policyName' --output text); do
    aws iot detach-policy --policy-name "$P" --target "$CERT_ARN"
  done
  aws iot update-certificate --certificate-id "$ID" --new-status INACTIVE
  aws iot delete-certificate --certificate-id "$ID"
done
for NAME in certificate-pem private-key iot-endpoint certificate-arn; do
  aws ssm delete-parameter --name "$PREFIX/$NAME" 2>/dev/null && echo "v1 cleanup: deleted SSM parameter $PREFIX/$NAME" || true
done
exit 0
