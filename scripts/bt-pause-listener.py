#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    from evdev import InputDevice, ecodes, list_devices
except ModuleNotFoundError as exc:
    InputDevice = Any
    ecodes = None
    list_devices = None
    EVDEV_IMPORT_ERROR = exc
else:
    EVDEV_IMPORT_ERROR = None

ACTION_KEY_NAMES = {
    "KEY_PLAYCD": "play",
    "KEY_PAUSECD": "pause",
    "KEY_NEXTSONG": "next",
    "KEY_PREVIOUSSONG": "previous",
}

ACTION_BY_CODE = {}

if ecodes is not None:
    ACTION_BY_CODE = {
        getattr(ecodes, name): action
        for name, action in ACTION_KEY_NAMES.items()
        if hasattr(ecodes, name)
    }

WATCHED_CODES = set(ACTION_BY_CODE)

PREFERRED_DEVICE_WORDS = (
    "bluetooth",
    "avrcp",
    "speaker",
    "media",
)

AUDIO_CONTROL_BASE_URL = os.environ.get(
    "SLEEP_NODE_AUDIO_CONTROL_URL",
    "http://127.0.0.1:8765",
).rstrip("/")

ACTION_URLS = {
    "play": os.environ.get("SLEEP_NODE_BUTTON_PLAY_URL", f"{AUDIO_CONTROL_BASE_URL}/resume"),
    "pause": os.environ.get("SLEEP_NODE_BUTTON_PAUSE_URL", f"{AUDIO_CONTROL_BASE_URL}/pause"),
    "next": os.environ.get("SLEEP_NODE_BUTTON_NEXT_URL", f"{AUDIO_CONTROL_BASE_URL}/restart"),
    "previous": os.environ.get("SLEEP_NODE_BUTTON_PREVIOUS_URL", f"{AUDIO_CONTROL_BASE_URL}/stop"),
}


def media_keys_for(device: InputDevice) -> Iterable[int]:
    if ecodes is None:
        return []

    return device.capabilities().get(ecodes.EV_KEY, [])


def supports_media_key(device: InputDevice) -> bool:
    return any(code in media_keys_for(device) for code in WATCHED_CODES)


def looks_like_media_device(device: InputDevice) -> bool:
    name = device.name.lower()
    return any(word in name for word in PREFERRED_DEVICE_WORDS)


def open_input_devices() -> tuple[list[InputDevice], list[dict[str, str]]]:
    devices = []
    errors = []

    if EVDEV_IMPORT_ERROR is not None:
        return [], [{
            "error": "python3-evdev is not installed",
            "error_type": type(EVDEV_IMPORT_ERROR).__name__,
        }]

    if list_devices is None:
        return [], [{
            "error": "evdev device listing is unavailable",
            "error_type": "RuntimeError",
        }]

    for path in list_devices():
        try:
            devices.append(InputDevice(path))
        except OSError as exc:
            errors.append({
                "path": path,
                "error": str(exc),
                "error_type": type(exc).__name__,
            })

    return devices, errors


def select_media_device(devices: Iterable[InputDevice]) -> InputDevice | None:
    devices = list(devices)

    for device in devices:
        if supports_media_key(device) and looks_like_media_device(device):
            return device

    for device in devices:
        if supports_media_key(device):
            return device

    return None


def find_media_device() -> InputDevice:
    devices, errors = open_input_devices()
    device = select_media_device(devices)

    if device is not None:
        return device

    if errors:
        raise RuntimeError("No media-button input device found. Try running with sudo.")

    raise RuntimeError("No media-button input device found.")


def key_name(code: int) -> str:
    if ecodes is None:
        return f"KEY_{code}"

    name = ecodes.KEY.get(code, f"KEY_{code}")
    if isinstance(name, (list, tuple)):
        aliases = [str(alias) for alias in name]
        aliases = [alias for alias in aliases if alias != "KEY_MIN_INTERESTING"] or aliases
        return "/".join(aliases)

    return str(name)


def action_for_code(code: int) -> str | None:
    return ACTION_BY_CODE.get(code)


def device_diagnostics(device: InputDevice) -> dict[str, Any]:
    keys = sorted(code for code in media_keys_for(device) if code in WATCHED_CODES)

    return {
        "path": device.path,
        "name": device.name,
        "phys": device.phys,
        "preferred": looks_like_media_device(device),
        "supports_listener": bool(keys),
        "watched_keys": [key_name(code) for code in keys],
    }


def diagnostics() -> dict[str, Any]:
    devices, errors = open_input_devices()
    selected_device = select_media_device(devices)

    return {
        "ok": selected_device is not None,
        "uid": os.getuid(),
        "euid": os.geteuid(),
        "input_access_note": (
            "running as root"
            if os.geteuid() == 0
            else "non-root probes need /dev/input read access, usually via the input group"
        ),
        "action_key_names": ACTION_KEY_NAMES,
        "action_urls": ACTION_URLS,
        "preferred_device_words": PREFERRED_DEVICE_WORDS,
        "devices": [device_diagnostics(device) for device in devices],
        "selected_device": (
            device_diagnostics(selected_device)
            if selected_device is not None
            else None
        ),
        "errors": errors,
    }


def call_action(action: str, code: int) -> None:
    url = ACTION_URLS[action]
    request = Request(url, method="POST")

    try:
        with urlopen(request, timeout=5) as response:
            body = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(
            f"{key_name(code)} -> {action} failed: HTTP {exc.code} {body}",
            flush=True,
        )
        return
    except URLError as exc:
        print(f"{key_name(code)} -> {action} failed: {exc}", flush=True)
        return

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        payload = body

    print(f"{key_name(code)} -> {action}: {payload}", flush=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Listen for Bluetooth media buttons and call sleep-node controls.",
    )
    parser.add_argument(
        "--diagnostics",
        action="store_true",
        help="print JSON diagnostics and exit",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.diagnostics:
        print(json.dumps(diagnostics(), indent=2), flush=True)
        return 0

    if not WATCHED_CODES:
        raise RuntimeError(
            "No supported media key codes are available from evdev. "
            "Run ./install.sh on the Pi to install python3-evdev.",
        )

    device = find_media_device()
    print(f"Listening on {device.path}: {device.name}", flush=True)

    for event in device.read_loop():
        if event.type != ecodes.EV_KEY:
            continue

        if event.value != 1:
            continue

        if event.code not in WATCHED_CODES:
            continue

        action = action_for_code(event.code)
        if action is not None:
            call_action(action, event.code)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
