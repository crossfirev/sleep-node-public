#!/usr/bin/env bash

sleep_node_is_mac() {
  [[ "${1:-}" =~ ^([[:xdigit:]]{2}:){5}[[:xdigit:]]{2}$ ]]
}

sleep_node_mac_from_devices_output() {
  local target="$1"

  awk -v target="$target" '
    $1 == "Device" {
      mac = $2
      $1 = ""
      $2 = ""
      sub(/^[[:space:]]+/, "")

      if ($0 == target && found == "") {
        found = mac
      }
    }

    END {
      if (found != "") {
        print found
      }
    }
  '
}

sleep_node_find_mac_by_name() {
  local device_name="$1"

  bluetoothctl devices 2>/dev/null | sleep_node_mac_from_devices_output "$device_name"
}

sleep_node_find_connected_mac_by_name() {
  local device_name="$1"

  bluetoothctl devices Connected 2>/dev/null | sleep_node_mac_from_devices_output "$device_name"
}

sleep_node_connected_by_mac() {
  local mac="$1"
  local connected

  connected="$(bluetoothctl info "$mac" 2>/dev/null | awk -F': ' '/^[[:space:]]*Connected:/ { print $2; exit }' || true)"
  [[ "$connected" == "yes" ]]
}

sleep_node_scan_for_name() {
  local device_name="$1"
  local seconds="$2"

  echo "Scanning for Bluetooth device named \"$device_name\" for ${seconds}s..."

  {
    printf 'power on\n'
    printf 'agent on\n'
    printf 'default-agent\n'
    printf 'scan on\n'
    sleep "$seconds"
    printf 'scan off\n'
    printf 'quit\n'
  } | bluetoothctl >/dev/null || true
}
