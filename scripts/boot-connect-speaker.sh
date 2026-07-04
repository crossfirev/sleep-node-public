#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEFAULT_SLEEP_NODE_USER="${SUDO_USER:-$(id -un)}"
SLEEP_NODE_USER="${SLEEP_NODE_USER:-$DEFAULT_SLEEP_NODE_USER}"
SLEEP_NODE_GROUP="${SLEEP_NODE_GROUP:-$SLEEP_NODE_USER}"
SLEEP_NODE_HOME="${SLEEP_NODE_HOME:-/home/$SLEEP_NODE_USER}"
SLEEP_NODE_UID="${SLEEP_NODE_UID:-$(id -u "$SLEEP_NODE_USER")}"
SLEEP_NODE_RUNTIME_DIR="${SLEEP_NODE_RUNTIME_DIR:-/run/user/$SLEEP_NODE_UID}"
SLEEP_NODE_PULSE_SERVER="${SLEEP_NODE_PULSE_SERVER:-unix:$SLEEP_NODE_RUNTIME_DIR/pulse/native}"
SLEEP_NODE_SPEAKER_NAME="${SLEEP_NODE_SPEAKER_NAME:-Bluetooth Speaker}"
SLEEP_NODE_SPEAKER_MAC_FILE="${SLEEP_NODE_SPEAKER_MAC_FILE:-/run/sleep-node/speaker.mac}"
AUDIO_CONTROL_SERVICE="${SLEEP_NODE_AUDIO_CONTROL_SERVICE:-${AUDIO_CONTROL_SERVICE:-audio-control.service}}"
BUTTON_LISTENER_SERVICE="${SLEEP_NODE_BT_PAUSE_LISTENER_SERVICE:-${BUTTON_LISTENER_SERVICE:-bt-pause-listener.service}}"
SCAN_SECONDS="${SCAN_SECONDS:-45}"

log() {
  echo "sleep-node boot connect: $*"
}

prepare_runtime_dirs() {
  if [[ "$(id -u)" -ne 0 || -z "$SLEEP_NODE_SPEAKER_MAC_FILE" ]]; then
    return
  fi

  install -d \
    -m 0775 \
    -o "$SLEEP_NODE_USER" \
    -g "$SLEEP_NODE_GROUP" \
    "$(dirname "$SLEEP_NODE_SPEAKER_MAC_FILE")"
}

run_connect_as_user() {
  if [[ "$(id -u)" -eq 0 ]]; then
    runuser -u "$SLEEP_NODE_USER" -- env \
      HOME="$SLEEP_NODE_HOME" \
      XDG_RUNTIME_DIR="$SLEEP_NODE_RUNTIME_DIR" \
      PULSE_SERVER="$SLEEP_NODE_PULSE_SERVER" \
      SLEEP_NODE_SPEAKER_MAC_FILE="$SLEEP_NODE_SPEAKER_MAC_FILE" \
      SCAN_SECONDS="$SCAN_SECONDS" \
      "$REPO_DIR/scripts/connect-speaker.sh" "$SLEEP_NODE_SPEAKER_NAME"
  else
    XDG_RUNTIME_DIR="$SLEEP_NODE_RUNTIME_DIR" \
      PULSE_SERVER="$SLEEP_NODE_PULSE_SERVER" \
      SLEEP_NODE_SPEAKER_MAC_FILE="$SLEEP_NODE_SPEAKER_MAC_FILE" \
      SCAN_SECONDS="$SCAN_SECONDS" \
      "$REPO_DIR/scripts/connect-speaker.sh" "$SLEEP_NODE_SPEAKER_NAME"
  fi
}

start_audio_control_service() {
  if [[ "$(id -u)" -eq 0 ]]; then
    systemctl start "$AUDIO_CONTROL_SERVICE"
  else
    sudo systemctl start "$AUDIO_CONTROL_SERVICE"
  fi
}

start_button_listener_service() {
  if [[ "$(id -u)" -eq 0 ]]; then
    systemctl start "$BUTTON_LISTENER_SERVICE"
  else
    sudo systemctl start "$BUTTON_LISTENER_SERVICE"
  fi
}

prepare_runtime_dirs

if ! run_connect_as_user; then
  log "failed to connect to $SLEEP_NODE_SPEAKER_NAME"
  exit 1
fi

log "connected to $SLEEP_NODE_SPEAKER_NAME"
log "starting $AUDIO_CONTROL_SERVICE"

if ! start_audio_control_service; then
  log "failed to start $AUDIO_CONTROL_SERVICE"
  exit 1
fi

log "started $AUDIO_CONTROL_SERVICE"
log "starting $BUTTON_LISTENER_SERVICE"

if start_button_listener_service; then
  log "started $BUTTON_LISTENER_SERVICE"
else
  log "failed to start $BUTTON_LISTENER_SERVICE"
fi
