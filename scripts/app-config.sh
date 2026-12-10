#!/usr/bin/env bash
# Prints the configuration the Android app needs (not secret: ids and the channel ARN).
source "$(dirname "$0")/lib.sh"
require_stack
CFG=$(output AppConfig)
echo "$CFG"
echo
echo "Send this line to your phone (e.g. e-mail or a chat with yourself), copy it, then in the app:"
echo "  VDVC Voice -> Settings -> Paste configuration."
