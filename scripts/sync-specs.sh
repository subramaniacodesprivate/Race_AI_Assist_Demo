#!/usr/bin/env bash
# Copies the single source of truth (specs/) and the shared KVS signaling module into the
# deployable packages. The copies are git-ignored; run this before tests, synth or deploy
# (make does it for you).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
for target in "$ROOT/gateway/specs" "$ROOT/ccu/specs"; do
  rm -rf "$target"
  mkdir -p "$target"
  cp -R "$ROOT/specs/." "$target/"
done
for pkg in "$ROOT/gateway/vdvc_gateway" "$ROOT/ccu/vdvc_ccu"; do
  cp "$ROOT/shared/kvs_signaling.py" "$pkg/kvs_signaling.py"
done
echo "specs synced to gateway/specs and ccu/specs; kvs_signaling.py copied"
