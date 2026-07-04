# sleep-node

Headless Raspberry Pi Zero WH white-noise generator with Bluetooth speaker
output, local HTTP controls, and optional Bluetooth media-button control.

The repo is the source of truth. The Raspberry Pi is treated as a rebuildable
deployment target: pull this project, run `install.sh`, pair or trust the
speaker, and keep the MP3 as local ignored data.

## Hardware And Target

- Raspberry Pi Zero WH
- Raspberry Pi OS Lite 32-bit
- Example hostname: `sleep-node`
- Installer user: inferred from the user running `./install.sh`
- Example SSH target: `ssh YOUR_PI_USER@sleep-node.local`
- Speaker name: configure in `sleep-node.env`

## Repo Layout

```text
sleep-node/
├── README.md
├── install.sh
├── sleep-node.env.example
├── scripts/
│   ├── audio-control-server.py
│   ├── boot-connect-speaker.sh
│   ├── bt-pause-listener.py
│   ├── check.sh
│   ├── connect-speaker.sh
│   ├── lib-bluetooth.sh
│   ├── play-white-noise.sh
│   ├── speaker-watchdog.sh
│   └── watch-media-buttons.py
├── systemd/
│   ├── audio-control.service.in
│   ├── bt-pause-listener.service.in
│   ├── speaker-connect.service.in
│   └── speaker-watchdog.service.in
└── audio/
    └── .gitkeep
```

Audio and video files are intentionally ignored. Keep `audio/.gitkeep` tracked,
but keep `audio/white-noise.mp3` as a local file on the Pi or development
machine.

## Install On The Pi

From a fresh Pi:

```bash
sudo apt update
sudo apt install -y git
git clone https://github.com/YOUR_GITHUB_USER/YOUR_REPO.git ~/sleep-node
cd ~/sleep-node
./install.sh
```

Optional local config:

```bash
cp sleep-node.env.example sleep-node.env
$EDITOR sleep-node.env
./install.sh
```

`sleep-node.env` is ignored by Git. `install.sh` reads it when present, writes
the active runtime config to `/etc/default/sleep-node`, renders the systemd
templates from `systemd/*.service.in`, and installs the generated units into
`/etc/systemd/system/`.

The installer installs:

- `bluez`
- `pulseaudio`
- `pulseaudio-module-bluetooth`
- `mpg123`
- `python3-evdev`
- `evtest`

It enables Bluetooth, enables linger for the configured user, adds that user to
the `input` group when available, creates runtime/log directories, makes scripts
executable, installs rendered systemd units, and enables only
`speaker-watchdog.service` for the next boot.

## Runtime Flow

`speaker-watchdog.service` is the boot entry point.

1. The watchdog creates `/run/sleep-node`, then repeatedly runs one connect
   attempt through `scripts/boot-connect-speaker.sh`.
2. The connect attempt runs `scripts/connect-speaker.sh` as the configured user.
3. The connector powers Bluetooth on, finds the configured speaker by cached
   name or scan, trusts/connects it, writes the MAC to
   `/run/sleep-node/speaker.mac`, starts PulseAudio, and sets the matching
   Bluetooth sink as the default PulseAudio sink.
4. After a successful connection, the connect attempt starts
   `audio-control.service` and `bt-pause-listener.service`.
5. The watchdog checks the cached MAC every `CONNECTION_CHECK_SECONDS`.
6. If the speaker disconnects or a connect/start attempt fails, the watchdog
   stops the button listener, leaves the HTTP control server available for
   diagnostics, strobes the Pi status LED, and retries.

A typical generated runtime config looks like:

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

Change these by editing `sleep-node.env` and rerunning `./install.sh`.

## Audio File

Playback always uses:

```text
<repo>/audio/white-noise.mp3
```

To extract the MP3 from a video on WSL:

```bash
mkdir -p audio

ffmpeg -i /path/to/video.mp4 \
  -vn -map 0:a:0 \
  -ar 44100 -ac 2 -b:a 192k \
  audio/white-noise.mp3
```

Copy the ignored local file to the Pi if needed:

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

After the speaker is already paired, reconnect manually with:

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

## Playback

Play the default audio file once without the HTTP server:

```bash
./scripts/play-white-noise.sh
```

Start the full watchdog immediately:

```bash
sudo systemctl start speaker-watchdog.service
```

Run a single connect/start attempt without the watchdog retry loop:

```bash
sudo systemctl start speaker-connect.service
```

## HTTP Control

The local control server starts after the speaker connects. Open this from an
iPhone or another device on the same trusted Wi-Fi:

```text
http://sleep-node.local:8765/
```

That URL is the intended control-panel entry point. `SLEEP_NODE_HOST` should
stay `0.0.0.0` for iPhone access; `127.0.0.1` only works from the Pi itself and
from the local Bluetooth button listener.

The page provides Start, Stop, Restart, and Play/Pause controls.
It shows the current elapsed `H:MM:SS` timestamp for the MP3 while playback is active.
It also keeps the displayed state live while the page is open, including when
Bluetooth speaker buttons change playback through `bt-pause-listener.service`.

Direct endpoints are available for iOS Shortcuts using "Get Contents of URL":

```text
http://sleep-node.local:8765/start
http://sleep-node.local:8765/pause
http://sleep-node.local:8765/resume
http://sleep-node.local:8765/stop
http://sleep-node.local:8765/restart
http://sleep-node.local:8765/toggle
http://sleep-node.local:8765/status
http://sleep-node.local:8765/diagnostics
```

For manual testing:

```bash
sudo systemctl start audio-control.service
journalctl -u audio-control.service -f
```

If `/start` does not play audio, check:

```bash
curl http://sleep-node.local:8765/diagnostics
sudo tail -n 80 /var/log/sleep-node/playback.log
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

## Speaker Button Listener

Some Bluetooth speakers expose play/pause as Linux input events. Test device
visibility with:

```bash
evtest
```

If your current login session does not have input-device access yet, log out
and back in after running `./install.sh`, or use `sudo evtest` for diagnostics.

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

Check service logs:

```bash
journalctl -u bt-pause-listener.service -f
```

## Logs And State

- Runtime config: `/etc/default/sleep-node`
- Cached speaker MAC: `/run/sleep-node/speaker.mac`
- Playback log: `/var/log/sleep-node/playback.log`
- Service logs: `journalctl -u speaker-watchdog.service -f`
- Control logs: `journalctl -u audio-control.service -f`
- Button logs: `journalctl -u bt-pause-listener.service -f`

If the Pi status LED appears at a different sysfs path, set this in
`sleep-node.env`:

```bash
SLEEP_NODE_STATUS_LED=/sys/class/leds/ACT
```

## Development Workflow

Run cheap local checks:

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
