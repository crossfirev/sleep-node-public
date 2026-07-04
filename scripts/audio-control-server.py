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
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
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
    audio_state = "found" if status["audio_file_exists"] else "missing"
    position = status["position_text"]
    escaped_audio_file = str(status["audio_file"]).replace("&", "&amp;").replace("<", "&lt;")
    initial_status_json = json.dumps(status, separators=(",", ":")).replace("<", "\\u003c")

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>sleep-node</title>
  <style>
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: #111;
      color: #f7f7f7;
    }}
    main {{
      display: grid;
      min-height: 100vh;
      place-content: center;
      padding: 24px;
      box-sizing: border-box;
      gap: 18px;
    }}
    h1 {{
      margin: 0;
      font-size: 2rem;
      font-weight: 650;
      letter-spacing: 0;
    }}
    p {{
      margin: 0;
      color: #c9c9c9;
      overflow-wrap: anywhere;
    }}
    .controls {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
      width: min(100%, 360px);
    }}
    button {{
      min-height: 56px;
      border: 1px solid #5f6368;
      border-radius: 8px;
      background: #f7f7f7;
      color: #111;
      font: inherit;
      font-weight: 650;
    }}
  </style>
</head>
<body>
  <main>
    <h1>sleep-node</h1>
    <p>Status: <span id="status-text">{state}</span></p>
    <p>Position: <span id="position-text">{position}</span></p>
    <div class="controls">
      <form method="post" action="/start"><button type="submit">Start</button></form>
      <form method="post" action="/stop"><button type="submit">Stop</button></form>
      <form method="post" action="/restart"><button type="submit">Restart</button></form>
      <form method="post" action="/toggle"><button type="submit">Play/Pause</button></form>
    </div>
    <p>Audio: <span id="audio-text">{audio_state}</span></p>
    <p id="audio-file">{escaped_audio_file}</p>
  </main>
  <script>
    const statusText = document.getElementById("status-text");
    const positionText = document.getElementById("position-text");
    const audioText = document.getElementById("audio-text");
    const audioFile = document.getElementById("audio-file");
    let currentStatus = {initial_status_json};

    function titleCase(value) {{
      return value ? value.charAt(0).toUpperCase() + value.slice(1) : "Unknown";
    }}

    function formatPosition(seconds) {{
      const totalSeconds = Math.max(0, Math.floor(seconds || 0));
      const hours = Math.floor(totalSeconds / 3600);
      const minutes = Math.floor((totalSeconds % 3600) / 60);
      const remainingSeconds = totalSeconds % 60;
      return `${{hours}}:${{String(minutes).padStart(2, "0")}}:${{String(remainingSeconds).padStart(2, "0")}}`;
    }}

    function currentPositionSeconds() {{
      if (!currentStatus) {{
        return 0;
      }}

      const basePosition = Number(currentStatus.position_seconds || 0);
      if (currentStatus.state !== "playing") {{
        return basePosition;
      }}

      const updatedAt = Number(currentStatus.position_updated_at || Date.now() / 1000);
      return basePosition + Math.max(0, Date.now() / 1000 - updatedAt);
    }}

    function updatePosition() {{
      positionText.textContent = formatPosition(currentPositionSeconds());
    }}

    function applyStatus(status) {{
      currentStatus = status;
      statusText.textContent = titleCase(status.state || "unknown");
      audioText.textContent = status.audio_file_exists ? "found" : "missing";
      audioFile.textContent = status.audio_file || "";
      updatePosition();
    }}

    async function refreshStatus() {{
      const response = await fetch("/status", {{ cache: "no-store" }});
      if (response.ok) {{
        applyStatus(await response.json());
      }}
    }}

    if ("EventSource" in window) {{
      const events = new EventSource("/events");
      events.addEventListener("status", (event) => {{
        applyStatus(JSON.parse(event.data));
      }});
    }}

    applyStatus(currentStatus);

    setInterval(() => {{
      refreshStatus().catch(() => {{}});
    }}, 15000);

    setInterval(updatePosition, 1000);
  </script>
</body>
</html>
"""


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
