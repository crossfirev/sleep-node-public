#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCAL_CONFIG_FILE="${SLEEP_NODE_CONFIG_FILE:-$REPO_DIR/sleep-node.env}"

if [[ -f "$LOCAL_CONFIG_FILE" ]]; then
  # shellcheck source=/dev/null
  source "$LOCAL_CONFIG_FILE"
fi

DEFAULT_SLEEP_NODE_USER="${SUDO_USER:-$(id -un)}"
SLEEP_NODE_USER="${SLEEP_NODE_USER:-$DEFAULT_SLEEP_NODE_USER}"
SLEEP_NODE_GROUP="${SLEEP_NODE_GROUP:-$SLEEP_NODE_USER}"
SLEEP_NODE_HOME="${SLEEP_NODE_HOME:-/home/$SLEEP_NODE_USER}"
SLEEP_NODE_REPO_DIR="${SLEEP_NODE_REPO_DIR:-$REPO_DIR}"
SLEEP_NODE_UID="${SLEEP_NODE_UID:-$(id -u "$SLEEP_NODE_USER")}"
SLEEP_NODE_HOST="${SLEEP_NODE_HOST:-0.0.0.0}"
SLEEP_NODE_PORT="${SLEEP_NODE_PORT:-8765}"
SLEEP_NODE_PUBLIC_HOSTNAME="${SLEEP_NODE_PUBLIC_HOSTNAME:-sleep-node.local}"
SLEEP_NODE_SPEAKER_NAME="${SLEEP_NODE_SPEAKER_NAME:-Bluetooth Speaker}"
SLEEP_NODE_SPEAKER_MAC_FILE="${SLEEP_NODE_SPEAKER_MAC_FILE:-/run/sleep-node/speaker.mac}"
SLEEP_NODE_PLAYBACK_LOG="${SLEEP_NODE_PLAYBACK_LOG:-/var/log/sleep-node/playback.log}"
SLEEP_NODE_STATUS_LED="${SLEEP_NODE_STATUS_LED:-}"
SLEEP_NODE_AUDIO_CONTROL_SERVICE="${SLEEP_NODE_AUDIO_CONTROL_SERVICE:-audio-control.service}"
SLEEP_NODE_BT_PAUSE_LISTENER_SERVICE="${SLEEP_NODE_BT_PAUSE_LISTENER_SERVICE:-bt-pause-listener.service}"
SLEEP_NODE_SPEAKER_WATCHDOG_SERVICE="${SLEEP_NODE_SPEAKER_WATCHDOG_SERVICE:-speaker-watchdog.service}"
SCAN_SECONDS="${SCAN_SECONDS:-45}"
LED_STROBE_SECONDS="${LED_STROBE_SECONDS:-0.25}"
LED_STROBE_DURATION_SECONDS="${LED_STROBE_DURATION_SECONDS:-5}"
CONNECTION_CHECK_SECONDS="${CONNECTION_CHECK_SECONDS:-30}"

quote_env_value() {
  local value="$1"
  value="${value//\\/\\\\}"
  value="${value//\"/\\\"}"
  printf '"%s"' "$value"
}

escape_sed_replacement() {
  local value="$1"
  value="${value//\\/\\\\}"
  value="${value//&/\\&}"
  value="${value//|/\\|}"
  printf '%s' "$value"
}

install_runtime_config() {
  local tmpfile
  tmpfile="$(mktemp)"

  {
    printf 'SLEEP_NODE_USER=%s\n' "$(quote_env_value "$SLEEP_NODE_USER")"
    printf 'SLEEP_NODE_GROUP=%s\n' "$(quote_env_value "$SLEEP_NODE_GROUP")"
    printf 'SLEEP_NODE_HOME=%s\n' "$(quote_env_value "$SLEEP_NODE_HOME")"
    printf 'SLEEP_NODE_REPO_DIR=%s\n' "$(quote_env_value "$SLEEP_NODE_REPO_DIR")"
    printf 'SLEEP_NODE_HOST=%s\n' "$(quote_env_value "$SLEEP_NODE_HOST")"
    printf 'SLEEP_NODE_PORT=%s\n' "$(quote_env_value "$SLEEP_NODE_PORT")"
    printf 'SLEEP_NODE_PUBLIC_HOSTNAME=%s\n' "$(quote_env_value "$SLEEP_NODE_PUBLIC_HOSTNAME")"
    printf 'SLEEP_NODE_SPEAKER_NAME=%s\n' "$(quote_env_value "$SLEEP_NODE_SPEAKER_NAME")"
    printf 'SLEEP_NODE_SPEAKER_MAC_FILE=%s\n' "$(quote_env_value "$SLEEP_NODE_SPEAKER_MAC_FILE")"
    printf 'SLEEP_NODE_PLAYBACK_LOG=%s\n' "$(quote_env_value "$SLEEP_NODE_PLAYBACK_LOG")"
    printf 'SLEEP_NODE_STATUS_LED=%s\n' "$(quote_env_value "$SLEEP_NODE_STATUS_LED")"
    printf 'SLEEP_NODE_AUDIO_CONTROL_SERVICE=%s\n' "$(quote_env_value "$SLEEP_NODE_AUDIO_CONTROL_SERVICE")"
    printf 'SLEEP_NODE_BT_PAUSE_LISTENER_SERVICE=%s\n' "$(quote_env_value "$SLEEP_NODE_BT_PAUSE_LISTENER_SERVICE")"
    printf 'SLEEP_NODE_SPEAKER_WATCHDOG_SERVICE=%s\n' "$(quote_env_value "$SLEEP_NODE_SPEAKER_WATCHDOG_SERVICE")"
    printf 'SCAN_SECONDS=%s\n' "$(quote_env_value "$SCAN_SECONDS")"
    printf 'LED_STROBE_SECONDS=%s\n' "$(quote_env_value "$LED_STROBE_SECONDS")"
    printf 'LED_STROBE_DURATION_SECONDS=%s\n' "$(quote_env_value "$LED_STROBE_DURATION_SECONDS")"
    printf 'CONNECTION_CHECK_SECONDS=%s\n' "$(quote_env_value "$CONNECTION_CHECK_SECONDS")"
  } >"$tmpfile"

  sudo install -m 0644 "$tmpfile" /etc/default/sleep-node
  rm -f "$tmpfile"
}

render_service() {
  local template="$1"
  local output_name="$2"
  local tmpfile
  local user group home repo_dir uid port
  tmpfile="$(mktemp)"

  user="$(escape_sed_replacement "$SLEEP_NODE_USER")"
  group="$(escape_sed_replacement "$SLEEP_NODE_GROUP")"
  home="$(escape_sed_replacement "$SLEEP_NODE_HOME")"
  repo_dir="$(escape_sed_replacement "$SLEEP_NODE_REPO_DIR")"
  uid="$(escape_sed_replacement "$SLEEP_NODE_UID")"
  port="$(escape_sed_replacement "$SLEEP_NODE_PORT")"

  sed \
    -e "s|@SLEEP_NODE_USER@|$user|g" \
    -e "s|@SLEEP_NODE_GROUP@|$group|g" \
    -e "s|@SLEEP_NODE_HOME@|$home|g" \
    -e "s|@SLEEP_NODE_REPO_DIR@|$repo_dir|g" \
    -e "s|@SLEEP_NODE_UID@|$uid|g" \
    -e "s|@SLEEP_NODE_PORT@|$port|g" \
    "$template" >"$tmpfile"

  sudo install -m 0644 "$tmpfile" "/etc/systemd/system/$output_name"
  rm -f "$tmpfile"
}

sudo apt update
sudo apt install -y \
  bluez \
  pulseaudio \
  pulseaudio-module-bluetooth \
  mpg123 \
  python3-evdev \
  evtest

sudo systemctl enable --now bluetooth.service
sudo loginctl enable-linger "$SLEEP_NODE_USER" || true
if getent group input >/dev/null; then
  sudo usermod -a -G input "$SLEEP_NODE_USER"
fi

mkdir -p "$REPO_DIR/audio"
sudo install -d -m 0755 /etc/default
sudo install -d -m 0775 -o "$SLEEP_NODE_USER" -g "$SLEEP_NODE_GROUP" "$(dirname "$SLEEP_NODE_SPEAKER_MAC_FILE")"
sudo install -d -m 0755 -o "$SLEEP_NODE_USER" -g "$SLEEP_NODE_GROUP" "$(dirname "$SLEEP_NODE_PLAYBACK_LOG")"

chmod +x \
  "$REPO_DIR/scripts/audio-control-server.py" \
  "$REPO_DIR/scripts/boot-connect-speaker.sh" \
  "$REPO_DIR/scripts/check.sh" \
  "$REPO_DIR/scripts/speaker-watchdog.sh" \
  "$REPO_DIR/scripts/play-white-noise.sh" \
  "$REPO_DIR/scripts/connect-speaker.sh" \
  "$REPO_DIR/scripts/watch-media-buttons.py" \
  "$REPO_DIR/scripts/bt-pause-listener.py"

install_runtime_config
render_service "$REPO_DIR/systemd/audio-control.service.in" audio-control.service
render_service "$REPO_DIR/systemd/bt-pause-listener.service.in" bt-pause-listener.service
render_service "$REPO_DIR/systemd/speaker-connect.service.in" speaker-connect.service
render_service "$REPO_DIR/systemd/speaker-watchdog.service.in" speaker-watchdog.service
sudo systemctl daemon-reload
sudo systemctl disable audio-control.service || true
sudo systemctl disable bt-pause-listener.service || true
sudo systemctl disable speaker-connect.service || true
sudo systemctl enable speaker-watchdog.service

cat <<EOF
sleep-node install complete.

Audio file path:
  $SLEEP_NODE_REPO_DIR/audio/white-noise.mp3

The MP3 is ignored by Git. Store your user-produced audio file at that path.

Runtime config:
  /etc/default/sleep-node

Control panel:
  http://$SLEEP_NODE_PUBLIC_HOSTNAME:$SLEEP_NODE_PORT/

audio-control.service, bt-pause-listener.service, and speaker-connect.service are installed but not enabled directly.
speaker-watchdog.service retries speaker connection and starts them after successfully connecting the speaker.

speaker-watchdog.service is enabled for the next boot. To run the full watchdog now:
  sudo systemctl start speaker-watchdog.service
EOF
