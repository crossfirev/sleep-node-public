#!/usr/bin/env python3

from __future__ import annotations

import json
import os
import signal
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template
from typing import Any

HOST = os.environ.get("SLEEP_NODE_HOST", "0.0.0.0")
PORT = int(os.environ.get("SLEEP_NODE_PORT", "8765"))
PUBLIC_HOSTNAME = os.environ.get("SLEEP_NODE_PUBLIC_HOSTNAME", "sleep-node.local")
PLAYER = os.environ.get("SLEEP_NODE_PLAYER", "mpg123")

REPO_DIR = Path(__file__).resolve().parents[1]
AUDIO_FILE = REPO_DIR / "audio" / "white-noise.mp3"
PLAYBACK_AUDIO_ARG = "./audio/white-noise.mp3"
PLAYBACK_LOG = Path(os.environ.get(
    "SLEEP_NODE_PLAYBACK_LOG",
    "/var/log/sleep-node/playback.log",
))
BT_PAUSE_LISTENER_SERVICE = os.environ.get(
    "SLEEP_NODE_BT_PAUSE_LISTENER_SERVICE",
    "bt-pause-listener.service",
)
SPEAKER_WATCHDOG_SERVICE = os.environ.get(
    "SLEEP_NODE_SPEAKER_WATCHDOG_SERVICE",
    "speaker-watchdog.service",
)
SPEAKER_NAME = os.environ.get("SLEEP_NODE_SPEAKER_NAME", "Bluetooth Speaker")
SPEAKER_MAC_FILE = Path(os.environ.get(
    "SLEEP_NODE_SPEAKER_MAC_FILE",
    "/run/sleep-node/speaker.mac",
))
BT_PAUSE_LISTENER_SCRIPT = REPO_DIR / "scripts" / "bt-pause-listener.py"
STARTUP_CHECK_SECONDS = 0.5

player_process: subprocess.Popen[Any] | None = None
player_paused = False
player_started_at: float | None = None
player_paused_at: float | None = None
player_paused_seconds = 0.0
player_lock = threading.Lock()
status_condition = threading.Condition()
status_version = 0


def default_audio_file() -> Path:
    return AUDIO_FILE


def playback_command() -> list[str]:
    return [PLAYER, PLAYBACK_AUDIO_ARG]


def playback_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("HOME", str(Path.home()))
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")

    if "XDG_RUNTIME_DIR" not in env:
        runtime_dir = Path("/run/user") / str(os.getuid())
        if runtime_dir.exists():
            env["XDG_RUNTIME_DIR"] = str(runtime_dir)

    if "PULSE_SERVER" not in env and "XDG_RUNTIME_DIR" in env:
        pulse_socket = Path(env["XDG_RUNTIME_DIR"]) / "pulse" / "native"
        if pulse_socket.exists():
            env["PULSE_SERVER"] = f"unix:{pulse_socket}"

    return env


def tail_file(path: Path, max_bytes: int = 4000) -> str:
    if not path.is_file():
        return ""

    with path.open("rb") as file:
        file.seek(0, os.SEEK_END)
        size = file.tell()
        file.seek(max(0, size - max_bytes))
        return file.read().decode("utf-8", errors="replace")


def append_playback_log(message: str) -> None:
    PLAYBACK_LOG.parent.mkdir(parents=True, exist_ok=True)
    with PLAYBACK_LOG.open("a", encoding="utf-8") as log_file:
        log_file.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} {message} ---\n")


def reset_playback_timing() -> None:
    global player_paused_at, player_paused_seconds, player_started_at

    player_started_at = None
    player_paused_at = None
    player_paused_seconds = 0.0


def start_playback_timing() -> None:
    global player_paused_at, player_paused_seconds, player_started_at

    player_started_at = time.monotonic()
    player_paused_at = None
    player_paused_seconds = 0.0


def pause_playback_timing() -> None:
    global player_paused_at

    if player_started_at is not None and player_paused_at is None:
        player_paused_at = time.monotonic()


def resume_playback_timing() -> None:
    global player_paused_at, player_paused_seconds

    if player_paused_at is not None:
        player_paused_seconds += time.monotonic() - player_paused_at
        player_paused_at = None


def playback_position_seconds(now: float | None = None) -> float:
    if player_process is None or player_started_at is None:
        return 0.0

    now = time.monotonic() if now is None else now
    active_until = player_paused_at if player_paused and player_paused_at is not None else now
    return max(0.0, active_until - player_started_at - player_paused_seconds)


def format_position(seconds: float) -> str:
    total_seconds = max(0, int(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}"


def current_status() -> dict[str, Any]:
    global player_paused, player_process

    with player_lock:
        returncode = None

        if player_process is not None and player_process.poll() is not None:
            returncode = player_process.returncode
            player_process = None
            player_paused = False
            reset_playback_timing()

        state = "stopped"
        if player_process is not None:
            state = "paused" if player_paused else "playing"

        position_seconds = playback_position_seconds()

        return {
            "ok": True,
            "playing": player_process is not None,
            "paused": player_paused,
            "state": state,
            "pid": player_process.pid if player_process is not None else None,
            "position_seconds": position_seconds,
            "position_text": format_position(position_seconds),
            "position_updated_at": time.time(),
            "audio_file": str(default_audio_file()),
            "audio_file_exists": default_audio_file().is_file(),
            "play_command": playback_command(),
            "working_directory": str(REPO_DIR),
            "listen_host": HOST,
            "listen_port": PORT,
            "control_url": f"http://{PUBLIC_HOSTNAME}:{PORT}/",
            "playback_log": str(PLAYBACK_LOG),
            "last_returncode": returncode,
        }


def notify_status_changed() -> None:
    global status_version

    with status_condition:
        status_version += 1
        status_condition.notify_all()


def status_event_payload(version: int | None = None) -> dict[str, Any]:
    payload = current_status()
    payload["event_version"] = status_version if version is None else version
    return payload


def command_result(command: list[str]) -> dict[str, Any]:
    try:
        result = subprocess.run(
            command,
            cwd=REPO_DIR,
            env=playback_env(),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except FileNotFoundError:
        return {
            "ok": False,
            "error": f"Command not found: {command[0]}",
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "error": "Command timed out",
            "stdout": exc.stdout,
            "stderr": exc.stderr,
        }

    return {
        "ok": result.returncode == 0,
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }


def parse_systemctl_show(stdout: str) -> dict[str, str]:
    properties = {}

    for line in stdout.splitlines():
        key, separator, value = line.partition("=")
        if separator:
            properties[key] = value

    return properties


def systemctl_show(unit: str) -> dict[str, Any]:
    result = command_result([
        "systemctl",
        "show",
        unit,
        "--property=LoadState",
        "--property=ActiveState",
        "--property=SubState",
        "--property=MainPID",
        "--property=NRestarts",
        "--property=ExecMainStatus",
        "--property=Result",
    ])

    if result.get("stdout"):
        result["properties"] = parse_systemctl_show(result["stdout"])

    return result


def service_diagnostics(unit: str) -> dict[str, Any]:
    return {
        "service": unit,
        "systemctl_is_active": command_result([
            "systemctl",
            "is-active",
            unit,
        ]),
        "systemctl_is_enabled": command_result([
            "systemctl",
            "is-enabled",
            unit,
        ]),
        "systemctl_show": systemctl_show(unit),
        "recent_logs": command_result([
            "journalctl",
            "-u",
            unit,
            "-n",
            "30",
            "--no-pager",
        ]),
    }


def json_command_result(command: list[str]) -> dict[str, Any]:
    result = command_result(command)
    stdout = result.get("stdout") or ""

    if not stdout.strip():
        return result

    try:
        result["json"] = json.loads(stdout)
    except json.JSONDecodeError as exc:
        result["json_error"] = str(exc)

    return result


def normalize_bluetooth_mac(value: str) -> str | None:
    value = value.strip().upper()
    parts = value.split(":")
    is_mac = (
        len(parts) == 6
        and all(len(part) == 2 for part in parts)
        and all(all(character in "0123456789abcdefABCDEF" for character in part) for part in parts)
    )

    return value if is_mac else None


def read_speaker_mac_file() -> str | None:
    if not SPEAKER_MAC_FILE.is_file():
        return None

    try:
        first_line = SPEAKER_MAC_FILE.read_text(encoding="utf-8").splitlines()[0]
    except (IndexError, OSError):
        return None

    return normalize_bluetooth_mac(first_line)


def find_speaker_mac(devices_stdout: str, speaker_name: str) -> str | None:
    speaker_mac = normalize_bluetooth_mac(speaker_name)

    if speaker_mac is not None:
        return speaker_mac

    for line in devices_stdout.splitlines():
        parts = line.split(maxsplit=2)
        if len(parts) == 3 and parts[0] == "Device" and parts[2] == speaker_name:
            return parts[1]

    return None


def parse_bluetooth_info(stdout: str) -> dict[str, str]:
    properties = {}

    for line in stdout.splitlines():
        key, separator, value = line.strip().partition(": ")
        if separator:
            properties[key] = value

    return properties


def speaker_connection_diagnostics() -> dict[str, Any]:
    devices = command_result(["bluetoothctl", "devices"])
    connected_devices = command_result(["bluetoothctl", "devices", "Connected"])
    devices_stdout = devices.get("stdout") or ""
    connected_devices_stdout = connected_devices.get("stdout") or ""
    file_mac = read_speaker_mac_file()
    mac_source = None
    mac = file_mac
    info = None
    properties = {}

    if mac is not None:
        mac_source = "state_file"

    if mac is None:
        mac = find_speaker_mac(connected_devices_stdout, SPEAKER_NAME)
        if mac is not None:
            mac_source = "bluetoothctl_devices_connected"

    if mac is None:
        mac = find_speaker_mac(devices_stdout, SPEAKER_NAME)
        if mac is not None:
            mac_source = "bluetoothctl_devices"

    if mac is not None:
        info = command_result(["bluetoothctl", "info", mac])
        properties = parse_bluetooth_info(info.get("stdout") or "")

    return {
        "name": SPEAKER_NAME,
        "mac": mac,
        "mac_source": mac_source,
        "mac_file": str(SPEAKER_MAC_FILE),
        "mac_file_exists": SPEAKER_MAC_FILE.is_file(),
        "mac_file_value": file_mac,
        "connected": properties.get("Connected") == "yes",
        "bluetoothctl_devices": devices,
        "bluetoothctl_devices_connected": connected_devices,
        "bluetoothctl_info": info,
        "properties": properties,
    }


def bt_pause_listener_diagnostics() -> dict[str, Any]:
    diagnostics_payload = {
        "service": BT_PAUSE_LISTENER_SERVICE,
        "script": str(BT_PAUSE_LISTENER_SCRIPT),
        "script_exists": BT_PAUSE_LISTENER_SCRIPT.is_file(),
        "listener_probe_note": (
            "This probe runs as the audio-control service user; "
            "bt-pause-listener.service should run as the configured user "
            "with input-group access."
        ),
        "listener_probe": json_command_result([
            str(BT_PAUSE_LISTENER_SCRIPT),
            "--diagnostics",
        ]),
    }

    diagnostics_payload.update(service_diagnostics(BT_PAUSE_LISTENER_SERVICE))
    return diagnostics_payload


def diagnostics() -> dict[str, Any]:
    env = playback_env()
    return {
        "ok": True,
        "status": current_status(),
        "environment": {
            "HOME": env.get("HOME"),
            "XDG_RUNTIME_DIR": env.get("XDG_RUNTIME_DIR"),
            "PULSE_SERVER": env.get("PULSE_SERVER"),
        },
        "which_mpg123": shutil.which(PLAYER),
        "pactl_info": command_result(["pactl", "info"]),
        "pactl_sinks": command_result(["pactl", "list", "short", "sinks"]),
        "speaker_connection": speaker_connection_diagnostics(),
        "speaker_watchdog": service_diagnostics(SPEAKER_WATCHDOG_SERVICE),
        "bt_pause_listener": bt_pause_listener_diagnostics(),
        "recent_playback_log": tail_file(PLAYBACK_LOG),
    }


def start_playback() -> tuple[HTTPStatus, dict[str, Any]]:
    global player_paused, player_process

    audio_file = default_audio_file()

    if not audio_file.is_file():
        return HTTPStatus.NOT_FOUND, {
            "ok": False,
            "error": f"Audio file not found: {audio_file}",
            "hint": "Put your user-produced MP3 at audio/white-noise.mp3 under sleep-node",
        }

    with player_lock:
        if player_process is not None and player_process.poll() is None:
            if player_paused:
                os.killpg(player_process.pid, signal.SIGCONT)
                player_paused = False
                resume_playback_timing()
                return HTTPStatus.OK, {
                    "ok": True,
                    "state": "resumed",
                    "pid": player_process.pid,
                    "position_seconds": playback_position_seconds(),
                    "audio_file": str(audio_file),
                }

            return HTTPStatus.OK, {
                "ok": True,
                "state": "already_playing",
                "pid": player_process.pid,
                "position_seconds": playback_position_seconds(),
                "audio_file": str(audio_file),
            }

        env = playback_env()

        try:
            subprocess.run(["pulseaudio", "--start"], env=env, check=False)
        except FileNotFoundError:
            pass

        try:
            append_playback_log(f"starting {' '.join(playback_command())}")
            log_file = PLAYBACK_LOG.open("a", encoding="utf-8")
        except OSError as exc:
            player_process = None
            player_paused = False
            reset_playback_timing()
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "ok": False,
                "error": f"Could not open playback log {PLAYBACK_LOG}: {exc}",
            }

        try:
            player_process = subprocess.Popen(
                playback_command(),
                cwd=REPO_DIR,
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            player_paused = False
            start_playback_timing()
        except FileNotFoundError:
            player_process = None
            player_paused = False
            reset_playback_timing()
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "ok": False,
                "error": f"Player command not found: {PLAYER}",
            }
        except OSError as exc:
            player_process = None
            player_paused = False
            reset_playback_timing()
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "ok": False,
                "error": str(exc),
            }
        finally:
            log_file.close()

        time.sleep(STARTUP_CHECK_SECONDS)

        if player_process.poll() is not None:
            returncode = player_process.returncode
            player_process = None
            player_paused = False
            reset_playback_timing()
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "ok": False,
                "error": "Playback exited immediately",
                "returncode": returncode,
                "audio_file": str(audio_file),
                "play_command": playback_command(),
                "recent_playback_log": tail_file(PLAYBACK_LOG),
            }

        return HTTPStatus.OK, {
            "ok": True,
            "state": "started",
            "pid": player_process.pid,
            "position_seconds": playback_position_seconds(),
            "audio_file": str(audio_file),
            "play_command": playback_command(),
        }


def stop_playback() -> tuple[HTTPStatus, dict[str, Any]]:
    global player_paused, player_process

    with player_lock:
        if player_process is None or player_process.poll() is not None:
            player_process = None
            player_paused = False
            reset_playback_timing()
            return HTTPStatus.OK, {
                "ok": True,
                "state": "already_stopped",
            }

        pid = player_process.pid
        try:
            os.killpg(pid, signal.SIGTERM)
            if player_paused:
                os.killpg(pid, signal.SIGCONT)
        except ProcessLookupError:
            player_process = None
            player_paused = False
            reset_playback_timing()
            return HTTPStatus.OK, {
                "ok": True,
                "state": "already_stopped",
            }

        try:
            player_process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(player_process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            player_process.wait(timeout=5)

        player_process = None
        player_paused = False
        reset_playback_timing()

    return HTTPStatus.OK, {
        "ok": True,
        "state": "stopped",
        "pid": pid,
    }


def pause_playback() -> tuple[HTTPStatus, dict[str, Any]]:
    global player_paused, player_process

    with player_lock:
        if player_process is None or player_process.poll() is not None:
            player_process = None
            player_paused = False
            reset_playback_timing()
            return HTTPStatus.OK, {
                "ok": True,
                "state": "already_stopped",
            }

        if player_paused:
            return HTTPStatus.OK, {
                "ok": True,
                "state": "already_paused",
                "pid": player_process.pid,
            }

        try:
            os.killpg(player_process.pid, signal.SIGSTOP)
        except ProcessLookupError:
            player_process = None
            player_paused = False
            reset_playback_timing()
            return HTTPStatus.OK, {
                "ok": True,
                "state": "already_stopped",
            }

        player_paused = True
        pause_playback_timing()

        return HTTPStatus.OK, {
            "ok": True,
            "state": "paused",
            "pid": player_process.pid,
            "position_seconds": playback_position_seconds(),
        }


def resume_playback() -> tuple[HTTPStatus, dict[str, Any]]:
    global player_paused, player_process

    with player_lock:
        if player_process is None or player_process.poll() is not None:
            player_process = None
            player_paused = False
            reset_playback_timing()
            should_start = True
        elif not player_paused:
            return HTTPStatus.OK, {
                "ok": True,
                "state": "already_playing",
                "pid": player_process.pid,
                "position_seconds": playback_position_seconds(),
            }
        else:
            try:
                os.killpg(player_process.pid, signal.SIGCONT)
            except ProcessLookupError:
                player_process = None
                player_paused = False
                reset_playback_timing()
                should_start = True
            else:
                player_paused = False
                resume_playback_timing()
                return HTTPStatus.OK, {
                    "ok": True,
                    "state": "resumed",
                    "pid": player_process.pid,
                    "position_seconds": playback_position_seconds(),
                }

    if should_start:
        return start_playback()

    raise RuntimeError("unreachable resume state")


def restart_playback() -> tuple[HTTPStatus, dict[str, Any]]:
    stop_playback()
    return start_playback()


def toggle_playback() -> tuple[HTTPStatus, dict[str, Any]]:
    status = current_status()
    if status["paused"]:
        return resume_playback()

    if status["playing"]:
        return pause_playback()

    return start_playback()


class ControlHandler(BaseHTTPRequestHandler):
    server_version = "SleepNodeAudioControl/1.0"

    def do_GET(self) -> None:
        self.handle_request()

    def do_POST(self) -> None:
        self.handle_request()

    def handle_request(self) -> None:
        path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"

        if path == "/":
            self.write_html(HTTPStatus.OK, control_page())
            return

        if path == "/status":
            self.write_json(HTTPStatus.OK, current_status())
            return

        if path == "/events":
            self.write_events()
            return

        if path == "/diagnostics":
            self.write_json(HTTPStatus.OK, diagnostics())
            return

        if path == "/start":
            status, payload = start_playback()
            notify_status_changed()
            self.write_response(status, payload)
            return

        if path == "/pause":
            status, payload = pause_playback()
            notify_status_changed()
            self.write_response(status, payload)
            return

        if path == "/resume":
            status, payload = resume_playback()
            notify_status_changed()
            self.write_response(status, payload)
            return

        if path == "/stop":
            status, payload = stop_playback()
            notify_status_changed()
            self.write_response(status, payload)
            return

        if path == "/restart":
            status, payload = restart_playback()
            notify_status_changed()
            self.write_response(status, payload)
            return

        if path == "/toggle":
            status, payload = toggle_playback()
            notify_status_changed()
            self.write_response(status, payload)
            return

        self.write_json(HTTPStatus.NOT_FOUND, {
            "ok": False,
            "error": "Unknown endpoint",
            "endpoints": [
                "/",
                "/status",
                "/events",
                "/diagnostics",
                "/start",
                "/pause",
                "/resume",
                "/stop",
                "/restart",
                "/toggle",
            ],
        })

    def write_response(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        if "text/html" in self.headers.get("Accept", ""):
            self.redirect_home()
            return

        self.write_json(status, payload)

    def write_events(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = False

        last_version = -1

        while True:
            with status_condition:
                if status_version == last_version:
                    status_condition.wait(timeout=30)
                version = status_version

            if version == last_version:
                message = ": keepalive\n\n"
            else:
                payload = json.dumps(status_event_payload(version), separators=(",", ":"))
                message = f"event: status\ndata: {payload}\n\n"
                last_version = version

            try:
                self.wfile.write(message.encode("utf-8"))
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                return

    def redirect_home(self) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "/")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def write_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def write_html(self, status: HTTPStatus, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def control_page() -> str:
    status = current_status()
    state = status["state"].title()
    state_slug = "".join(
        character if character.isalnum() else "-"
        for character in status["state"].lower()
    ).strip("-") or "unknown"
    audio_state = "Ready" if status["audio_file_exists"] else "Missing"
    position = status["position_text"]
    pid = str(status["pid"]) if status["pid"] is not None else "None"
    play_command = " ".join(status["play_command"])
    initial_status_json = json.dumps(status, separators=(",", ":")).replace("<", "\\u003c")

    page = Template("""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>sleep-node</title>
  <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='12' fill='%23101112'/%3E%3Cpath d='M14 38c8 0 8-12 16-12s8 12 16 12' fill='none' stroke='%235bd3c7' stroke-width='6' stroke-linecap='round'/%3E%3Ccircle cx='48' cy='20' r='5' fill='%23f2b84b'/%3E%3C/svg%3E">
  <style>
    :root {
      color-scheme: dark;
      --bg: #101112;
      --panel: #1c1d1f;
      --panel-strong: #242527;
      --text: #f6f2ea;
      --muted: #b8b1a6;
      --line: #383a3d;
      --teal: #5bd3c7;
      --amber: #f2b84b;
      --red: #e86d5d;
      --green: #7fc96f;
      --shadow: 0 20px 60px rgba(0, 0, 0, 0.35);
    }

    * {
      box-sizing: border-box;
    }

    body {
      margin: 0;
      min-width: 320px;
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background:
        linear-gradient(145deg, rgba(91, 211, 199, 0.08), transparent 34%),
        linear-gradient(315deg, rgba(242, 184, 75, 0.1), transparent 40%),
        var(--bg);
      color: var(--text);
    }

    main {
      display: grid;
      min-height: 100vh;
      place-items: center;
      padding: 18px;
    }

    .surface {
      width: min(100%, 560px);
      display: grid;
      gap: 18px;
      padding: 18px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: rgba(28, 29, 31, 0.94);
      box-shadow: var(--shadow);
    }

    .topbar,
    .status-grid,
    .actions,
    .diagnostics-actions {
      display: grid;
      gap: 12px;
    }

    .topbar {
      grid-template-columns: 1fr auto;
      align-items: center;
    }

    .eyebrow {
      margin: 0 0 4px;
      color: var(--teal);
      font-size: 0.78rem;
      font-weight: 700;
      letter-spacing: 0;
      text-transform: uppercase;
    }

    h1 {
      margin: 0;
      font-size: clamp(2rem, 10vw, 4.8rem);
      line-height: 0.92;
      font-weight: 760;
      letter-spacing: 0;
    }

    p {
      margin: 0;
      color: var(--muted);
      overflow-wrap: anywhere;
    }

    .state-pill {
      min-width: 98px;
      min-height: 40px;
      display: grid;
      place-items: center;
      padding: 0 14px;
      border: 1px solid var(--line);
      border-radius: 999px;
      background: var(--panel-strong);
      color: var(--muted);
      font-weight: 720;
      text-transform: uppercase;
      font-size: 0.78rem;
      letter-spacing: 0;
    }

    .state-pill.is-playing {
      border-color: rgba(127, 201, 111, 0.6);
      color: var(--green);
    }

    .state-pill.is-paused {
      border-color: rgba(242, 184, 75, 0.65);
      color: var(--amber);
    }

    .state-pill.is-stopped {
      border-color: rgba(232, 109, 93, 0.55);
      color: var(--red);
    }

    .now {
      display: grid;
      grid-template-columns: minmax(0, 1fr);
      gap: 12px;
      padding: 16px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel-strong);
    }

    .position {
      display: grid;
      gap: 6px;
      align-content: center;
      min-height: 128px;
      padding: 18px;
      border: 1px solid rgba(91, 211, 199, 0.35);
      border-radius: 8px;
      background:
        linear-gradient(90deg, rgba(91, 211, 199, 0.14), transparent),
        #151718;
    }

    .position-label {
      color: var(--muted);
      font-size: 0.78rem;
      font-weight: 700;
      letter-spacing: 0;
      text-transform: uppercase;
    }

    #position-text {
      font-variant-numeric: tabular-nums;
      font-size: clamp(3rem, 18vw, 5.6rem);
      line-height: 0.95;
      font-weight: 760;
      letter-spacing: 0;
    }

    .status-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }

    .metric {
      min-height: 76px;
      padding: 12px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #18191b;
      overflow: hidden;
    }

    .metric span {
      display: block;
      color: var(--muted);
      font-size: 0.76rem;
      font-weight: 700;
      letter-spacing: 0;
      text-transform: uppercase;
    }

    .metric strong,
    .metric code {
      display: block;
      margin-top: 6px;
      color: var(--text);
      font-size: 0.98rem;
      font-weight: 700;
      overflow-wrap: anywhere;
    }

    .metric code {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.82rem;
      line-height: 1.35;
    }

    .actions {
      grid-template-columns: repeat(4, minmax(0, 1fr));
    }

    form {
      margin: 0;
    }

    button {
      width: 100%;
      min-height: 58px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #efeadf;
      color: #141414;
      font: inherit;
      font-weight: 760;
      cursor: pointer;
      touch-action: manipulation;
    }

    button:hover {
      filter: brightness(1.04);
    }

    button:active {
      transform: translateY(1px);
    }

    button:disabled {
      cursor: wait;
      opacity: 0.68;
    }

    button:focus-visible,
    summary:focus-visible {
      outline: 3px solid rgba(91, 211, 199, 0.7);
      outline-offset: 3px;
    }

    button.primary {
      border-color: rgba(91, 211, 199, 0.7);
      background: var(--teal);
      color: #081211;
    }

    button.danger {
      border-color: rgba(232, 109, 93, 0.65);
      background: #2a1b19;
      color: #ffd8d3;
    }

    button.secondary {
      background: #242527;
      color: var(--text);
    }

    .message {
      display: none;
      min-height: 42px;
      padding: 11px 12px;
      border: 1px solid rgba(242, 184, 75, 0.5);
      border-radius: 8px;
      background: rgba(242, 184, 75, 0.12);
      color: #ffe0a0;
      overflow-wrap: anywhere;
    }

    .message.is-visible {
      display: block;
    }

    details {
      border-top: 1px solid var(--line);
      padding-top: 4px;
    }

    summary {
      min-height: 44px;
      display: flex;
      align-items: center;
      color: var(--muted);
      cursor: pointer;
      font-weight: 720;
    }

    .diagnostics-actions {
      grid-template-columns: 160px 1fr;
      align-items: center;
      margin: 4px 0 12px;
    }

    pre {
      max-height: 320px;
      overflow: auto;
      margin: 0;
      padding: 12px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #111213;
      color: #d9d3ca;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.78rem;
      line-height: 1.45;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }

    @media (max-width: 520px) {
      main {
        align-items: stretch;
        padding: 10px;
      }

      .surface {
        min-height: calc(100vh - 20px);
        align-content: start;
      }

      .topbar {
        grid-template-columns: 1fr;
      }

      .state-pill {
        justify-self: start;
      }

      .status-grid,
      .actions,
      .diagnostics-actions {
        grid-template-columns: 1fr 1fr;
      }

      .actions button {
        min-height: 64px;
      }
    }
  </style>
</head>
<body>
  <main>
    <section class="surface" aria-label="sleep-node audio controls">
      <header class="topbar">
        <div>
          <p class="eyebrow">sleep-node</p>
          <h1>Bedside Sound</h1>
        </div>
        <div id="state-pill" class="state-pill is-$state_slug">
          <span id="status-text">$state</span>
        </div>
      </header>

      <section class="now" aria-live="polite">
        <div class="position">
          <span class="position-label">Elapsed</span>
          <span id="position-text">$position</span>
        </div>

        <div class="status-grid">
          <div class="metric">
            <span>Audio</span>
            <strong id="audio-text">$audio_state</strong>
          </div>
          <div class="metric">
            <span>Process</span>
            <strong id="pid-text">$pid</strong>
          </div>
          <div class="metric">
            <span>Control URL</span>
            <code id="control-url">$control_url</code>
          </div>
          <div class="metric">
            <span>Player</span>
            <code id="command-text">$play_command</code>
          </div>
        </div>
      </section>

      <form class="actions" method="post" action="/toggle">
        <button class="primary" id="toggle-button" type="submit" formaction="/toggle">Play / Pause</button>
        <button class="secondary" type="submit" formaction="/start">Start</button>
        <button class="secondary" type="submit" formaction="/restart">Restart</button>
        <button class="danger" type="submit" formaction="/stop">Stop</button>
      </form>

      <div class="message" id="message" role="status"></div>

      <details>
        <summary>Diagnostics</summary>
        <div class="diagnostics-actions">
          <button class="secondary" id="diagnostics-refresh" type="button">Refresh</button>
          <p id="audio-file">$audio_file</p>
        </div>
        <pre id="diagnostics-output">Open diagnostics to load runtime details.</pre>
      </details>
    </section>
  </main>
  <script>
    const statusText = document.getElementById("status-text");
    const statePill = document.getElementById("state-pill");
    const positionText = document.getElementById("position-text");
    const audioText = document.getElementById("audio-text");
    const pidText = document.getElementById("pid-text");
    const controlUrl = document.getElementById("control-url");
    const commandText = document.getElementById("command-text");
    const audioFile = document.getElementById("audio-file");
    const message = document.getElementById("message");
    const toggleButton = document.getElementById("toggle-button");
    const actions = document.querySelector(".actions");
    const actionButtons = Array.from(actions.querySelectorAll("button"));
    const diagnosticsDetails = document.querySelector("details");
    const diagnosticsOutput = document.getElementById("diagnostics-output");
    const diagnosticsRefresh = document.getElementById("diagnostics-refresh");
    let currentStatus = $initial_status_json;
    let messageTimer = 0;

    function titleCase(value) {
      return value ? value.charAt(0).toUpperCase() + value.slice(1) : "Unknown";
    }

    function stateClass(value) {
      let slug = String(value || "unknown").toLowerCase().replace(/[^a-z0-9]+/g, "-");
      while (slug.startsWith("-")) {
        slug = slug.slice(1);
      }
      while (slug.endsWith("-")) {
        slug = slug.slice(0, -1);
      }
      return "is-" + (slug || "unknown");
    }

    function formatPosition(seconds) {
      const totalSeconds = Math.max(0, Math.floor(seconds || 0));
      const hours = Math.floor(totalSeconds / 3600);
      const minutes = Math.floor((totalSeconds % 3600) / 60);
      const remainingSeconds = totalSeconds % 60;
      return String(hours) + ":" + String(minutes).padStart(2, "0") + ":" + String(remainingSeconds).padStart(2, "0");
    }

    function currentPositionSeconds() {
      if (!currentStatus) {
        return 0;
      }

      const basePosition = Number(currentStatus.position_seconds || 0);
      if (currentStatus.state !== "playing") {
        return basePosition;
      }

      const updatedAt = Number(currentStatus.position_updated_at || Date.now() / 1000);
      return basePosition + Math.max(0, Date.now() / 1000 - updatedAt);
    }

    function updatePosition() {
      positionText.textContent = formatPosition(currentPositionSeconds());
    }

    function showMessage(text, isError) {
      window.clearTimeout(messageTimer);
      message.textContent = text;
      message.classList.add("is-visible");
      message.style.borderColor = isError ? "rgba(232, 109, 93, 0.65)" : "rgba(242, 184, 75, 0.5)";
      message.style.color = isError ? "#ffd8d3" : "#ffe0a0";
      messageTimer = window.setTimeout(() => {
        message.classList.remove("is-visible");
      }, 4500);
    }

    function applyStatus(status) {
      currentStatus = status;
      const state = status.state || "unknown";
      statusText.textContent = titleCase(state);
      statePill.className = "state-pill " + stateClass(state);
      audioText.textContent = status.audio_file_exists ? "Ready" : "Missing";
      pidText.textContent = status.pid || "None";
      controlUrl.textContent = status.control_url || "";
      commandText.textContent = (status.play_command || []).join(" ");
      audioFile.textContent = status.audio_file || "";
      toggleButton.textContent = status.state === "playing" ? "Pause" : "Play";
      updatePosition();
    }

    async function refreshStatus() {
      const response = await fetch("/status", { cache: "no-store" });
      if (response.ok) {
        applyStatus(await response.json());
      }
    }

    async function runAction(action) {
      const previousText = toggleButton.textContent;
      actionButtons.forEach((button) => {
        button.disabled = true;
      });

      try {
        const response = await fetch(action, {
          method: "POST",
          headers: { "Accept": "application/json" },
          cache: "no-store",
        });
        const payload = await response.json();

        if (!response.ok || payload.ok === false) {
          showMessage(payload.error || "Command failed", true);
        } else if (payload.state) {
          showMessage(titleCase(String(payload.state).replace(/_/g, " ")), false);
        }

        await refreshStatus();
      } catch (error) {
        showMessage("Could not reach sleep-node controls.", true);
      } finally {
        actionButtons.forEach((button) => {
          button.disabled = false;
        });
        if (!currentStatus) {
          toggleButton.textContent = previousText;
        }
      }
    }

    async function refreshDiagnostics() {
      diagnosticsOutput.textContent = "Loading diagnostics...";

      try {
        const response = await fetch("/diagnostics", { cache: "no-store" });
        const payload = await response.json();
        diagnosticsOutput.textContent = JSON.stringify(payload, null, 2);
      } catch (error) {
        diagnosticsOutput.textContent = "Could not load diagnostics.";
      }
    }

    actions.addEventListener("submit", (event) => {
      event.preventDefault();
      const submitter = event.submitter;
      const action = submitter ? submitter.getAttribute("formaction") : actions.getAttribute("action");
      runAction(action || "/toggle");
    });

    diagnosticsDetails.addEventListener("toggle", () => {
      if (diagnosticsDetails.open && diagnosticsOutput.textContent.startsWith("Open diagnostics")) {
        refreshDiagnostics();
      }
    });

    diagnosticsRefresh.addEventListener("click", refreshDiagnostics);

    if ("EventSource" in window) {
      const events = new EventSource("/events");
      events.addEventListener("status", (event) => {
        applyStatus(JSON.parse(event.data));
      });
    }

    applyStatus(currentStatus);

    setInterval(() => {
      refreshStatus().catch(() => {});
    }, 15000);

    setInterval(updatePosition, 1000);
  </script>
</body>
</html>
""")

    return page.substitute(
        audio_file=escape(str(status["audio_file"])),
        audio_state=escape(audio_state),
        control_url=escape(str(status["control_url"])),
        initial_status_json=initial_status_json,
        pid=escape(pid),
        play_command=escape(play_command),
        position=escape(position),
        state=escape(state),
        state_slug=escape(state_slug),
    )


def main() -> int:
    server = ThreadingHTTPServer((HOST, PORT), ControlHandler)
    print(f"sleep-node audio control listening on http://{HOST}:{PORT}", flush=True)
    print(f"sleep-node control panel URL: http://{PUBLIC_HOSTNAME}:{PORT}/", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        stop_playback()

    return 0


if __name__ == "__main__":
    sys.exit(main())
