#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# shellcheck source=scripts/lib-bluetooth.sh
source "$REPO_DIR/scripts/lib-bluetooth.sh"

SLEEP_NODE_SPEAKER_NAME="${SLEEP_NODE_SPEAKER_NAME:-Bluetooth Speaker}"
SLEEP_NODE_SPEAKER_MAC_FILE="${SLEEP_NODE_SPEAKER_MAC_FILE:-/run/sleep-node/speaker.mac}"
CONNECT_ATTEMPT_SCRIPT="${CONNECT_ATTEMPT_SCRIPT:-$REPO_DIR/scripts/boot-connect-speaker.sh}"
BUTTON_LISTENER_SERVICE="${SLEEP_NODE_BT_PAUSE_LISTENER_SERVICE:-${BUTTON_LISTENER_SERVICE:-bt-pause-listener.service}}"
LED_STROBE_SECONDS="${LED_STROBE_SECONDS:-0.25}"
LED_STROBE_DURATION_SECONDS="${LED_STROBE_DURATION_SECONDS:-5}"
CONNECTION_CHECK_SECONDS="${CONNECTION_CHECK_SECONDS:-30}"
LED_TRIGGER_FILE=""
LED_ORIGINAL_TRIGGER=""

log() {
  echo "sleep-node speaker watchdog: $*"
}

restore_led() {
  if [[ -n "$LED_ORIGINAL_TRIGGER" && -w "$LED_TRIGGER_FILE" ]]; then
    echo "$LED_ORIGINAL_TRIGGER" >"$LED_TRIGGER_FILE" || true
  fi
}

find_status_led() {
  if [[ -n "${SLEEP_NODE_STATUS_LED:-}" ]]; then
    if [[ -d "$SLEEP_NODE_STATUS_LED" && -e "$SLEEP_NODE_STATUS_LED/brightness" ]]; then
      echo "$SLEEP_NODE_STATUS_LED"
      return 0
    fi

    if [[ -e "/sys/class/leds/$SLEEP_NODE_STATUS_LED/brightness" ]]; then
      echo "/sys/class/leds/$SLEEP_NODE_STATUS_LED"
      return 0
    fi
  fi

  local led_dir
  for led_dir in \
    /sys/class/leds/ACT \
    /sys/class/leds/led0 \
    /sys/class/leds/ACT0 \
    /sys/class/leds/green:act
  do
    if [[ -e "$led_dir/brightness" ]]; then
      echo "$led_dir"
      return 0
    fi
  done

  for led_dir in /sys/class/leds/*; do
    [[ -d "$led_dir" && -e "$led_dir/brightness" ]] || continue

    case "$(basename "$led_dir")" in
      *ACT*|*act*|led0)
        echo "$led_dir"
        return 0
        ;;
    esac
  done

  return 1
}

strobe_status_led() {
  local reason="${1:-speaker connection failed}"
  local duration="${2:-$LED_STROBE_DURATION_SECONDS}"
  local led_dir
  local trigger_file
  local brightness_file
  local max_brightness
  local deadline

  if ! led_dir="$(find_status_led)"; then
    log "$reason; could not find status LED, retrying in ${duration}s"
    sleep "$duration"
    return
  fi

  trigger_file="$led_dir/trigger"
  brightness_file="$led_dir/brightness"
  max_brightness="1"

  if [[ -r "$led_dir/max_brightness" ]]; then
    max_brightness="$(<"$led_dir/max_brightness")"
  fi

  LED_TRIGGER_FILE="$trigger_file"
  LED_ORIGINAL_TRIGGER=""

  if [[ -r "$trigger_file" ]]; then
    LED_ORIGINAL_TRIGGER="$(sed -n 's/.*\[\([^]]*\)\].*/\1/p' "$trigger_file" || true)"
  fi

  trap restore_led EXIT INT TERM

  if [[ -w "$trigger_file" ]]; then
    echo none >"$trigger_file"
  fi

  log "$reason; strobing status LED at $led_dir for ${duration}s"
  deadline=$((SECONDS + duration))

  while (( SECONDS < deadline )); do
    echo "$max_brightness" >"$brightness_file"
    sleep "$LED_STROBE_SECONDS"
    echo 0 >"$brightness_file"
    sleep "$LED_STROBE_SECONDS"
  done

  echo 0 >"$brightness_file"
  restore_led
}

speaker_mac_from_state() {
  local mac

  [[ -r "$SLEEP_NODE_SPEAKER_MAC_FILE" ]] || return 1

  read -r mac <"$SLEEP_NODE_SPEAKER_MAC_FILE" || return 1

  if sleep_node_is_mac "$mac"; then
    echo "${mac^^}"
    return 0
  fi

  return 1
}

cache_speaker_mac() {
  local mac="$1"

  printf '%s\n' "$mac" >"$SLEEP_NODE_SPEAKER_MAC_FILE" || true
}

find_connected_speaker_mac() {
  local speaker="$1"
  local mac

  if sleep_node_is_mac "$speaker"; then
    echo "${speaker^^}"
    return 0
  fi

  mac="$(speaker_mac_from_state || true)"
  if [[ -n "$mac" ]]; then
    echo "$mac"
    return 0
  fi

  mac="$(sleep_node_find_connected_mac_by_name "$speaker" || true)"
  if [[ -n "$mac" ]]; then
    echo "$mac"
    return 0
  fi

  sleep_node_find_mac_by_name "$speaker"
}

speaker_connected() {
  local mac

  mac="$(find_connected_speaker_mac "$SLEEP_NODE_SPEAKER_NAME" || true)"

  if [[ -z "$mac" ]]; then
    return 1
  fi

  if sleep_node_connected_by_mac "$mac"; then
    cache_speaker_mac "$mac"
    return 0
  fi

  return 1
}

stop_button_listener_service() {
  systemctl stop "$BUTTON_LISTENER_SERVICE" || true
}

while true; do
  log "running speaker connect/start attempt"

  if "$CONNECT_ATTEMPT_SCRIPT"; then
    log "connect/start attempt succeeded; checking connection every ${CONNECTION_CHECK_SECONDS}s"
  else
    log "connect/start attempt failed"
    stop_button_listener_service
    strobe_status_led "speaker connect/start attempt failed"
    continue
  fi

  while speaker_connected; do
    sleep "$CONNECTION_CHECK_SECONDS"
  done

  log "$SLEEP_NODE_SPEAKER_NAME connection is no longer valid"
  stop_button_listener_service
  strobe_status_led "speaker connection lost"
done
