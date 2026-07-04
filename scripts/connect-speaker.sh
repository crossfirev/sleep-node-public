#!/usr/bin/env bash
set -euo pipefail

DEFAULT_DEVICE_NAME="${SLEEP_NODE_SPEAKER_NAME:-Bluetooth Speaker}"
SCAN_SECONDS="${SCAN_SECONDS:-20}"
SLEEP_NODE_SPEAKER_MAC_FILE="${SLEEP_NODE_SPEAKER_MAC_FILE:-/run/sleep-node/speaker.mac}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# shellcheck source=scripts/lib-bluetooth.sh
source "$SCRIPT_DIR/lib-bluetooth.sh"

usage() {
  cat >&2 <<EOF
Usage:
  $0
  $0 "Bluetooth Speaker"
  $0 AA:BB:CC:DD:EE:FF

With no arguments, this searches for "$DEFAULT_DEVICE_NAME".
Set SCAN_SECONDS=30 to change the scan duration.
EOF
}

bluetooth_sink_for_mac() {
  local mac="$1"
  local mac_for_sink="${mac//:/_}"

  pactl list short sinks 2>/dev/null | awk -v prefix="bluez_sink.$mac_for_sink" '
    $2 ~ "^" prefix {
      if ($2 ~ /\.a2dp_sink$/) {
        print $2
        exit
      }

      if (found == "") {
        found = $2
      }
    }

    END {
      if (found != "") {
        print found
      }
    }
  '
}

set_default_bluetooth_sink() {
  local mac="$1"
  local sink=""
  local attempt

  for attempt in {1..10}; do
    sink="$(bluetooth_sink_for_mac "$mac" || true)"
    if [[ -n "$sink" ]]; then
      break
    fi

    sleep 1
  done

  if [[ -z "$sink" ]]; then
    echo "Connected, but no PulseAudio sink appeared for speaker: $mac" >&2
    return 1
  fi

  pactl set-default-sink "$sink"
  echo "Set default PulseAudio sink: $sink"
}

if [[ $# -gt 1 ]]; then
  usage
  exit 1
fi

MAC=""
DEVICE_NAME="$DEFAULT_DEVICE_NAME"

if [[ $# -eq 1 ]]; then
  if sleep_node_is_mac "$1"; then
    MAC="${1^^}"
    DEVICE_NAME=""
  else
    DEVICE_NAME="$1"
  fi
fi

bluetoothctl power on >/dev/null || true
bluetoothctl agent on >/dev/null || true
bluetoothctl default-agent >/dev/null || true

if [[ -z "$MAC" ]]; then
  echo "Looking for cached Bluetooth device named \"$DEVICE_NAME\"..."
  MAC="$(sleep_node_find_mac_by_name "$DEVICE_NAME")"
fi

if [[ -z "$MAC" ]]; then
  sleep_node_scan_for_name "$DEVICE_NAME" "$SCAN_SECONDS"
  MAC="$(sleep_node_find_mac_by_name "$DEVICE_NAME")"
fi

if [[ -z "$MAC" ]]; then
  echo "Could not find Bluetooth device named \"$DEVICE_NAME\"." >&2
  echo "Put the speaker in pairing/connect mode and rerun this script." >&2
  echo "You can also pass the MAC directly: $0 AA:BB:CC:DD:EE:FF" >&2
  exit 1
fi

if [[ -n "$DEVICE_NAME" ]]; then
  echo "Using Bluetooth device \"$DEVICE_NAME\" at $MAC"
else
  echo "Using Bluetooth device at $MAC"
fi

bluetoothctl <<EOF
power on
agent on
default-agent
trust $MAC
connect $MAC
EOF

CONNECTED="$(bluetoothctl info "$MAC" 2>/dev/null | awk -F': ' '/^[[:space:]]*Connected:/ { print $2; exit }' || true)"

if [[ "$CONNECTED" != "yes" ]]; then
  echo "Speaker was found but did not connect: $MAC" >&2
  exit 1
fi

echo "Connected/trusted speaker: $MAC"

if [[ -n "$SLEEP_NODE_SPEAKER_MAC_FILE" ]]; then
  printf '%s\n' "$MAC" >"$SLEEP_NODE_SPEAKER_MAC_FILE" || true
fi

pulseaudio --start || true

echo "Available audio sinks:"
pactl list short sinks || true

set_default_bluetooth_sink "$MAC"
