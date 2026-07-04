#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cleanup() {
  rm -rf "$REPO_DIR/scripts/__pycache__"
}

trap cleanup EXIT

bash -n \
  "$REPO_DIR/install.sh" \
  "$REPO_DIR/scripts/boot-connect-speaker.sh" \
  "$REPO_DIR/scripts/check.sh" \
  "$REPO_DIR/scripts/connect-speaker.sh" \
  "$REPO_DIR/scripts/lib-bluetooth.sh" \
  "$REPO_DIR/scripts/play-white-noise.sh" \
  "$REPO_DIR/scripts/speaker-watchdog.sh"

python3 -m py_compile \
  "$REPO_DIR/scripts/audio-control-server.py" \
  "$REPO_DIR/scripts/bt-pause-listener.py" \
  "$REPO_DIR/scripts/watch-media-buttons.py"

if command -v shellcheck >/dev/null; then
  shellcheck \
    "$REPO_DIR/install.sh" \
    "$REPO_DIR/scripts/boot-connect-speaker.sh" \
    "$REPO_DIR/scripts/check.sh" \
    "$REPO_DIR/scripts/connect-speaker.sh" \
    "$REPO_DIR/scripts/lib-bluetooth.sh" \
    "$REPO_DIR/scripts/play-white-noise.sh" \
    "$REPO_DIR/scripts/speaker-watchdog.sh"
else
  echo "shellcheck not found; skipping shellcheck"
fi

echo "sleep-node checks passed"
