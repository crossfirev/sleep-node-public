# sleep-node

A rebuildable Raspberry Pi sleep-sound appliance.

`sleep-node` runs on a headless Raspberry Pi Zero WH, connects to a Bluetooth
speaker, plays a local white-noise MP3, and exposes a small LAN-only web control
panel for phones, tablets, and iOS Shortcuts.

## At A Glance

| Area | Details |
| --- | --- |
| Target hardware | Raspberry Pi Zero WH |
| Target OS | Raspberry Pi OS Lite 32-bit |
| Audio output | Bluetooth speaker through PulseAudio |
| Playback file | `audio/white-noise.mp3` |
| Control panel | `http://sleep-node.local:8765/` |
| Boot entry point | `speaker-watchdog.service` |
| Local config | `sleep-node.env`, ignored by Git |
| Runtime config | `/etc/default/sleep-node` |

The repo is the source of truth. The Pi is treated as a rebuildable deployment
target: clone this project, run `install.sh`, pair or trust the speaker, and
keep the MP3 as ignored local data.

## What It Does

- Connects and reconnects a configured Bluetooth speaker.
- Starts a local HTTP control server after the speaker is available.
- Plays, pauses, stops, and restarts `audio/white-noise.mp3`.
- Keeps the web UI live with playback state and elapsed time.
- Supports direct control URLs for iOS Shortcuts or simple `curl` calls.
- Optionally maps Bluetooth media buttons to playback actions.
- Leaves diagnostics available when speaker connection attempts fail.

## Interface Preview

![sleep-node control panel preview](docs/control-panel-preview.svg)

The live page uses the current runtime state, so the status pill, elapsed timer,
process ID, and audio availability update as playback changes.

## Quick Start

On a fresh Pi:

```bash
sudo apt update
sudo apt install -y git
git clone https://github.com/YOUR_GITHUB_USER/YOUR_REPO.git ~/sleep-node
cd ~/sleep-node
./install.sh
```

Optional local configuration:

```bash
cp sleep-node.env.example sleep-node.env
$EDITOR sleep-node.env
./install.sh
```

Pair or trust your Bluetooth speaker once; see [Bluetooth Pairing](#bluetooth-pairing)
for the manual flow.

If the MP3 is on your development machine, copy it to the Pi:

```bash
ssh YOUR_PI_USER@sleep-node.local "mkdir -p ~/sleep-node/audio"
scp /path/to/white-noise.mp3 YOUR_PI_USER@sleep-node.local:~/sleep-node/audio/white-noise.mp3
```

Start the watchdog without waiting for the next boot:

```bash
sudo systemctl start speaker-watchdog.service
```

Open the control panel from a device on the same trusted Wi-Fi:

```text
http://sleep-node.local:8765/
```

## Example Workflow

A normal always-on flow looks like this:

1. Leave the Raspberry Pi and Bluetooth speaker powered on.
2. `speaker-watchdog.service` keeps the speaker connected and starts the control
   server whenever the connection is healthy.
3. Open `http://sleep-node.local:8765/` from a phone on the same trusted Wi-Fi.
4. Tap Play to start `audio/white-noise.mp3`; the elapsed timer updates live.
5. Pause, resume, restart, or stop from the page, iOS Shortcuts, or supported
   Bluetooth speaker buttons.
6. If the speaker drops, the watchdog retries connection automatically. If sound
   does not start, open Diagnostics on the page and check
   `/var/log/sleep-node/playback.log`.

## Hardware And Network

| Setting | Example |
| --- | --- |
| Hostname | `sleep-node` |
| SSH target | `ssh YOUR_PI_USER@sleep-node.local` |
| Web control URL | `http://sleep-node.local:8765/` |
| Speaker name | Configure with `SLEEP_NODE_SPEAKER_NAME` |
| Installer user | Inferred from the user running `./install.sh` |

`SLEEP_NODE_HOST` defaults to `0.0.0.0` so phones and tablets on the same LAN can
reach the control panel. Use `127.0.0.1` only when controls should be reachable
from the Pi itself.

## Repo Layout

```text
sleep-node/
|-- README.md
|-- install.sh
|-- sleep-node.env.example
|-- audio/
|   `-- .gitkeep
|-- scripts/
|   |-- audio-control-server.py
|   |-- boot-connect-speaker.sh
|   |-- bt-pause-listener.py
|   |-- check.sh
|   |-- connect-speaker.sh
|   |-- lib-bluetooth.sh
|   |-- play-white-noise.sh
|   |-- speaker-watchdog.sh
|   `-- watch-media-buttons.py
`-- systemd/
    |-- audio-control.service.in
    |-- bt-pause-listener.service.in
    |-- speaker-connect.service.in
    `-- speaker-watchdog.service.in
```

Audio and video files are intentionally ignored. Keep `audio/.gitkeep` tracked,
but keep `audio/white-noise.mp3` as a local file on the Pi or development
machine.

## Installation Details

`install.sh` reads `sleep-node.env` when present, writes the active runtime
config to `/etc/default/sleep-node`, renders `systemd/*.service.in`, and installs
the generated units into `/etc/systemd/system/`.

The installer installs:

| Package | Purpose |
| --- | --- |
| `bluez` | Bluetooth device management |
| `pulseaudio` | User audio server |
| `pulseaudio-module-bluetooth` | Bluetooth audio sink support |
| `mpg123` | MP3 playback |
| `python3-evdev` | Bluetooth media button input events |
| `evtest` | Input-device diagnostics |

It also enables Bluetooth, enables linger for the configured user, adds that
user to the `input` group when available, creates runtime/log directories, makes
scripts executable, installs systemd units, and enables
`speaker-watchdog.service` for the next boot.

## Runtime Flow

`speaker-watchdog.service` is the boot entry point.

1. The watchdog creates `/run/sleep-node`, then repeatedly runs one connect
   attempt through `scripts/boot-connect-speaker.sh`.
2. The connect attempt runs `scripts/connect-speaker.sh` as the configured user.
3. The connector powers Bluetooth on, finds the configured speaker by cached
   name or scan, trusts/connects it, writes the MAC to
   `/run/sleep-node/speaker.mac`, starts PulseAudio, and sets the Bluetooth sink
   as the default PulseAudio sink.
4. After a successful connection, the connect attempt starts
   `audio-control.service` and `bt-pause-listener.service`.
5. The watchdog checks the cached MAC every `CONNECTION_CHECK_SECONDS`.
6. If the speaker disconnects or a connect/start attempt fails, the watchdog
   stops the button listener, leaves the HTTP control server available for
   diagnostics, strobes the Pi status LED, and retries.

## Configuration

Copy `sleep-node.env.example` to `sleep-node.env`, edit values, then rerun
`./install.sh`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `SLEEP_NODE_USER` | Installer user | Service user |
| `SLEEP_NODE_GROUP` | Same as user | Service group |
| `SLEEP_NODE_HOME` | `/home/$SLEEP_NODE_USER` | Service home |
| `SLEEP_NODE_REPO_DIR` | Current repo path | Installed repo path |
| `SLEEP_NODE_HOST` | `0.0.0.0` | HTTP bind host |
| `SLEEP_NODE_PORT` | `8765` | HTTP control port |
| `SLEEP_NODE_PUBLIC_HOSTNAME` | `sleep-node.local` | URL shown in UI/logs |
| `SLEEP_NODE_SPEAKER_NAME` | `Bluetooth Speaker` | Bluetooth device name |
| `SLEEP_NODE_SPEAKER_MAC_FILE` | `/run/sleep-node/speaker.mac` | Cached speaker MAC |
| `SLEEP_NODE_PLAYBACK_LOG` | `/var/log/sleep-node/playback.log` | Playback log path |
| `SLEEP_NODE_STATUS_LED` | Auto-detected | Optional status LED path/name |
| `SCAN_SECONDS` | `45` | Bluetooth scan duration |
| `LED_STROBE_SECONDS` | `0.25` | Status LED blink interval |
| `LED_STROBE_DURATION_SECONDS` | `5` | Failure strobe duration |
| `CONNECTION_CHECK_SECONDS` | `30` | Watchdog connection check interval |

A generated runtime config usually looks like:

```text
SLEEP_NODE_USER=YOUR_PI_USER
SLEEP_NODE_GROUP=YOUR_PI_USER
SLEEP_NODE_HOME=/home/YOUR_PI_USER
SLEEP_NODE_REPO_DIR=/home/YOUR_PI_USER/sleep-node
SLEEP_NODE_HOST=0.0.0.0
SLEEP_NODE_PORT=8765
SLEEP_NODE_PUBLIC_HOSTNAME=sleep-node.local
SLEEP_NODE_SPEAKER_NAME=Bluetooth Speaker
SLEEP_NODE_SPEAKER_MAC_FILE=/run/sleep-node/speaker.mac
SLEEP_NODE_PLAYBACK_LOG=/var/log/sleep-node/playback.log
SCAN_SECONDS=45
LED_STROBE_SECONDS=0.25
LED_STROBE_DURATION_SECONDS=5
CONNECTION_CHECK_SECONDS=30
```

## Audio File

Playback always uses:

```text
<repo>/audio/white-noise.mp3
```

To extract an MP3 from a video on WSL:

```bash
mkdir -p audio

ffmpeg -i /path/to/video.mp4 \
  -vn -map 0:a:0 \
  -ar 44100 -ac 2 -b:a 192k \
  audio/white-noise.mp3
```

To copy the ignored local file to the Pi:

```bash
ssh YOUR_PI_USER@sleep-node.local "mkdir -p ~/sleep-node/audio"
scp audio/white-noise.mp3 YOUR_PI_USER@sleep-node.local:~/sleep-node/audio/
```

## Bluetooth Pairing

Manual pairing:

```bash
bluetoothctl
```

Inside `bluetoothctl`:

```text
power on
agent on
default-agent
scan on
```

Put the speaker in pairing mode. When it appears, use its MAC address:

```text
scan off
pair AA:BB:CC:DD:EE:FF
trust AA:BB:CC:DD:EE:FF
connect AA:BB:CC:DD:EE:FF
quit
```

After the speaker is paired, reconnect manually:

```bash
./scripts/connect-speaker.sh
```

Use another Bluetooth device name:

```bash
./scripts/connect-speaker.sh "Bluetooth Speaker"
```

Or bypass name lookup and connect by MAC address:

```bash
./scripts/connect-speaker.sh AA:BB:CC:DD:EE:FF
```

The connector scans for `SCAN_SECONDS` when the device is not cached:

```bash
SCAN_SECONDS=30 ./scripts/connect-speaker.sh
```

Check PulseAudio sinks:

```bash
pactl list short sinks
```

## Playback And Services

| Action | Command |
| --- | --- |
| Play once without the HTTP server | `./scripts/play-white-noise.sh` |
| Start the full watchdog now | `sudo systemctl start speaker-watchdog.service` |
| Run one connect/start attempt | `sudo systemctl start speaker-connect.service` |
| Follow watchdog logs | `journalctl -u speaker-watchdog.service -f` |
| Follow control logs | `journalctl -u audio-control.service -f` |
| Follow button-listener logs | `journalctl -u bt-pause-listener.service -f` |

## HTTP Control

The local control server starts after the speaker connects.

```text
http://sleep-node.local:8765/
```

The page is a touch-friendly bedside control panel with Start, Stop, Restart,
and Play/Pause controls. It shows elapsed `H:MM:SS`, playback state, audio
availability, process details, and a diagnostics drawer. Bluetooth speaker
button changes are reflected live through `bt-pause-listener.service`.

Direct endpoints are available for iOS Shortcuts using "Get Contents of URL":

| Endpoint | Action |
| --- | --- |
| `/start` | Start playback, or resume if paused |
| `/pause` | Pause playback |
| `/resume` | Resume playback, or start if stopped |
| `/stop` | Stop playback |
| `/restart` | Stop, then start from the beginning |
| `/toggle` | Play, pause, or resume based on current state |
| `/status` | Return playback/status JSON |
| `/events` | Stream live status events |
| `/diagnostics` | Return setup/runtime diagnostics JSON |

Manual testing:

```bash
sudo systemctl start audio-control.service
journalctl -u audio-control.service -f
```

If `/start` does not play audio, check:

```bash
curl http://sleep-node.local:8765/diagnostics
sudo tail -n 80 /var/log/sleep-node/playback.log
```

## Speaker Button Listener

Some Bluetooth speakers expose play/pause as Linux input events. Test device
visibility with:

```bash
evtest
```

If your current login session does not have input-device access yet, log out and
back in after running `./install.sh`, or use `sudo evtest` for diagnostics.

Use the safer diagnostic watcher:

```bash
./scripts/watch-media-buttons.py --list
./scripts/watch-media-buttons.py
```

If no media-key device is detected, watch all key-capable input devices:

```bash
./scripts/watch-media-buttons.py --all
```

The normal listener is installed as `bt-pause-listener.service` and runs as the
configured user with supplementary `input` group access. For speakers that emit
these media keys, the default mapping is:

```text
KEY_PLAYCD       -> /resume
KEY_PAUSECD      -> /pause
KEY_NEXTSONG     -> /restart
KEY_PREVIOUSSONG -> /stop
```

Override an action without editing the script:

```bash
SLEEP_NODE_BUTTON_NEXT_URL=http://127.0.0.1:8765/status \
  ./scripts/bt-pause-listener.py
```

## Logs And State

| Item | Path or command |
| --- | --- |
| Runtime config | `/etc/default/sleep-node` |
| Cached speaker MAC | `/run/sleep-node/speaker.mac` |
| Playback log | `/var/log/sleep-node/playback.log` |
| Watchdog logs | `journalctl -u speaker-watchdog.service -f` |
| Control logs | `journalctl -u audio-control.service -f` |
| Button logs | `journalctl -u bt-pause-listener.service -f` |

If the Pi status LED appears at a different sysfs path, set this in
`sleep-node.env`:

```bash
SLEEP_NODE_STATUS_LED=/sys/class/leds/ACT
```

## Security Notes

The HTTP control service has no authentication. It defaults to
`SLEEP_NODE_HOST=0.0.0.0` so phones and tablets on the same LAN can reach it.
Only run it on a trusted local network, do not port-forward it, and do not
expose it directly to the internet.

The `/diagnostics` endpoint is useful while setting up the Pi, but it can reveal
local runtime paths, Bluetooth device details, cached speaker MAC data, and
recent service logs. Treat the control port as private LAN-only access. If you
only need local controls from the Pi itself, set `SLEEP_NODE_HOST=127.0.0.1` in
`sleep-node.env` and rerun `./install.sh`.

## Development

Run local checks:

```bash
./scripts/check.sh
```

Develop on WSL:

```bash
cd ~/projects/sleep-node
git add .
git commit -m "Update sleep-node"
git push
```

Deploy on the Pi:

```bash
ssh YOUR_PI_USER@sleep-node.local
cd ~/sleep-node
git pull
./install.sh
sudo systemctl restart speaker-watchdog.service
```
