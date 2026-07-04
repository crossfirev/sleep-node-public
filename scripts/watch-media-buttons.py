#!/usr/bin/env python3

from __future__ import annotations

import argparse
import select
import sys
from datetime import datetime
from typing import Any, Iterable

try:
    from evdev import InputDevice, ecodes, list_devices
except ModuleNotFoundError as exc:
    InputDevice = Any
    ecodes = None
    list_devices = None
    EVDEV_IMPORT_ERROR = exc
else:
    EVDEV_IMPORT_ERROR = None

MEDIA_KEY_NAMES = (
    "KEY_PLAYPAUSE",
    "KEY_PLAY",
    "KEY_PAUSE",
    "KEY_PLAYCD",
    "KEY_PAUSECD",
    "KEY_STOP",
    "KEY_STOPCD",
    "KEY_NEXTSONG",
    "KEY_PREVIOUSSONG",
    "KEY_VOLUMEUP",
    "KEY_VOLUMEDOWN",
    "KEY_MUTE",
    "KEY_FASTFORWARD",
    "KEY_REWIND",
    "KEY_MEDIA",
)

PREFERRED_DEVICE_WORDS = (
    "bluetooth",
    "avrcp",
    "speaker",
    "media",
)

EVENT_VALUES = {
    0: "release",
    1: "press",
    2: "hold",
}

MEDIA_KEY_CODES = set()

if ecodes is not None:
    MEDIA_KEY_CODES = {
        getattr(ecodes, name)
        for name in MEDIA_KEY_NAMES
        if hasattr(ecodes, name)
    }


def require_evdev() -> None:
    if EVDEV_IMPORT_ERROR is None:
        return

    print("python3-evdev is not installed.", file=sys.stderr)
    print("Run ./install.sh on the Pi, or install python3-evdev manually.", file=sys.stderr)
    raise SystemExit(1)


def key_name(code: int) -> str:
    if ecodes is None:
        return f"KEY_{code}"

    name = ecodes.KEY.get(code, f"KEY_{code}")
    if isinstance(name, (list, tuple)):
        aliases = [str(alias) for alias in name]
        aliases = [alias for alias in aliases if alias != "KEY_MIN_INTERESTING"] or aliases
        return "/".join(aliases)

    return str(name)


def media_keys_for(device: InputDevice) -> list[int]:
    keys = device.capabilities().get(ecodes.EV_KEY, [])
    return sorted(code for code in keys if code in MEDIA_KEY_CODES)


def has_any_key(device: InputDevice) -> bool:
    return bool(device.capabilities().get(ecodes.EV_KEY, []))


def looks_preferred(device: InputDevice) -> bool:
    name = device.name.lower()
    return any(word in name for word in PREFERRED_DEVICE_WORDS)


def open_devices() -> list[InputDevice]:
    require_evdev()

    devices: list[InputDevice] = []

    for path in list_devices():
        try:
            devices.append(InputDevice(path))
        except PermissionError as exc:
            print(f"Permission denied opening {path}: {exc}", file=sys.stderr)

    return devices


def candidate_devices(devices: Iterable[InputDevice], watch_all: bool) -> list[InputDevice]:
    if watch_all:
        return [device for device in devices if has_any_key(device)]

    media_devices = [device for device in devices if media_keys_for(device)]
    preferred = [device for device in media_devices if looks_preferred(device)]

    return preferred or media_devices


def print_device_summary(device: InputDevice) -> None:
    media_keys = media_keys_for(device)
    media_key_text = ", ".join(key_name(code) for code in media_keys) or "none"

    print(f"{device.path}")
    print(f"  name: {device.name}")
    print(f"  phys: {device.phys or 'unknown'}")
    print(f"  media keys: {media_key_text}")


def list_input_devices() -> int:
    devices = open_devices()

    if not devices:
        print("No input devices found. Try running with sudo.")
        return 1

    for device in devices:
        print_device_summary(device)

    return 0


def watch_events(watch_all: bool, device_path: str | None) -> int:
    if device_path:
        require_evdev()
        devices = [InputDevice(device_path)]
    else:
        devices = candidate_devices(open_devices(), watch_all)

    if not devices:
        print("No media-key input devices found.")
        print("Try: sudo ./scripts/watch-media-buttons.py --all")
        return 1

    print("Watching input devices. Press buttons on the speaker. Ctrl-C exits.")
    for device in devices:
        print_device_summary(device)

    while True:
        readable, _, _ = select.select(devices, [], [])

        for device in readable:
            for event in device.read():
                if event.type != ecodes.EV_KEY:
                    continue

                timestamp = datetime.now().strftime("%H:%M:%S")
                value = EVENT_VALUES.get(event.value, str(event.value))

                print(
                    f"{timestamp} {device.path} {device.name}: "
                    f"{key_name(event.code)} {value}",
                    flush=True,
                )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="List and watch Linux input events from Bluetooth media buttons.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="list input devices and exit",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="watch all key-capable input devices instead of only media-key devices",
    )
    parser.add_argument(
        "--device",
        metavar="/dev/input/eventN",
        help="watch one specific input device path",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.list:
        return list_input_devices()

    return watch_events(args.all, args.device)


if __name__ == "__main__":
    raise SystemExit(main())
