#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AUDIO_FILE="$REPO_DIR/audio/white-noise.mp3"

if [[ $# -ne 0 ]]; then
  echo "Usage: $0" >&2
  echo "Audio file must be stored at: $AUDIO_FILE" >&2
  exit 1
fi

if [[ ! -f "$AUDIO_FILE" ]]; then
  echo "Audio file not found: $AUDIO_FILE" >&2
  echo "Create or copy your user-produced MP3 to that path." >&2
  exit 1
fi

pulseaudio --start || true

echo "Playing: $AUDIO_FILE"
exec mpg123 "$AUDIO_FILE"
