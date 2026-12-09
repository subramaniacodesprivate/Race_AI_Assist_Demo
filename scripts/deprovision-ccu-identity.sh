#!/usr/bin/env bash
# Removes the CCU certificate and the SSM parameters. Run this before `cdk destroy`
# (CloudFormation cannot delete a thing that still has a certificate attached).
source "$(dirname "$0")/lib.sh"

THING=$(output CcuThingName 2>/dev/null || ctx ccuThingName ccu-sim-01)
POLICY=$(output CcuPolicyName 2>/dev/null || true)
PREFIX="/vdvc/$THING"

for CERT_ARN in $(aws iot list-thing-principals --thing-name "$THING" --query 'principals' --output text 2>/dev/null); do
  ID=${CERT_ARN##*/}
  echo "removing certificate $ID"
  aws iot detach-thing-principal --thing-name "$THING" --principal "$CERT_ARN"
  for P in $(aws iot list-attached-policies --target "$CERT_ARN" --query 'policies[].policyName' --output text); do
    aws iot detach-policy --policy-name "$P" --target "$CERT_ARN"
  done
  aws iot update-certificate --certificate-id "$ID" --new-status INACTIVE
  aws iot delete-certificate --certificate-id "$ID"
done

for NAME in certificate-pem private-key iot-endpoint certificate-arn; do
  aws ssm delete-parameter --name "$PREFIX/$NAME" 2>/dev/null && echo "deleted $PREFIX/$NAME" || true
done
echo "CCU identity removed${POLICY:+ (policy $POLICY is deleted with the stack)}"
