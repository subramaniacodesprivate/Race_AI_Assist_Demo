#!/usr/bin/env bash
# Creates a web app user (self sign-up is disabled). Cognito e-mails a temporary
# password; the first sign-in asks for a new one.
#   ./scripts/create-demo-user.sh someone@example.com
source "$(dirname "$0")/lib.sh"
require_stack
EMAIL=${1:?usage: create-demo-user.sh <email>}
POOL=$(output UserPoolId)
aws cognito-idp admin-create-user --user-pool-id "$POOL" --username "$EMAIL" \
  --user-attributes Name=email,Value="$EMAIL" Name=email_verified,Value=true \
  --desired-delivery-mediums EMAIL >/dev/null
echo "User $EMAIL created. A temporary password was e-mailed by Amazon Cognito."
echo "Web app: $(output WebUrl)"
