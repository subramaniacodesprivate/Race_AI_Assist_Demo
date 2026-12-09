#!/usr/bin/env bash
# Copies the single source of truth (specs/) into the deployable packages.
# The copies are git-ignored; run this before tests, synth or deploy (make does it for you).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
for target in "$ROOT/backend/api/specs" "$ROOT/ccu/specs"; do
  rm -rf "$target"
  mkdir -p "$target"
  cp -R "$ROOT/specs/." "$target/"
done
echo "specs synced to backend/api/specs and ccu/specs"
