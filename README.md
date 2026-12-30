# openxlr-midi-bridge

Bridges a Behringer X-Touch Mini (Relative1 encoders) to the OpenXLR daemon and an Elgato Ring Light. Tested on Fedora 45

## Controls

| Control | Function |
|---------|----------|
| **Knob 1** | Mic gain (−30 to +30 dB) |
| **Knobs 2–7** | Channel volume: browser, game, music, youtube, voicechat, system |
| **Knob 8** | Light color temperature (2900–7000 K) |
| **Fader** | Light brightness (3–100%) |
| **Knob press 2–7** | Cycle mix destination (headphones ↔ speakers) for that channel |
| **Top row 1–6** | Mute channel in primary monitor mix (LED = muted) |
| **Top row 1** | Mic mute via `pactl` (LED = muted) |
| **Top row 8** | Light on/off (LED = on) |
| **Bottom row 1–6** | Cycle mix routing (LED = routed to speakers) |
| **Bottom row 8** | Profile toggle (LED = Speakers active) |

> **X-Touch Mini Setup:** In X-Touch Editor, set all 8 encoders to **Relative1** mode (Encoders → Min Value → Dump to device) and all buttons to Toggle mode.

## Requirements

- Python 3.10+
- `pip install python-rtmidi websockets`
- OpenXLR daemon running (`$XDG_RUNTIME_DIR/openxlr/control.sock`)
- X-Touch Mini connected via USB
- `pactl` available (PipeWire/PulseAudio)
- Elgato Ring Light on LAN (configure IP in config)
- Shure MV7 (or any USB mic) for mic mute via `pactl`

## Install

```bash
# Quick (from package root)
./scripts/install.sh
```

The installer handles Python deps, script, config, and user systemd service.

### Manual

```bash
# Dependencies
pip install --user python-rtmidi websockets

# Script
mkdir -p ~/.local/bin
cp bin/openxlr-midi-bridge.py ~/.local/bin/
chmod +x ~/.local/bin/openxlr-midi-bridge.py

# Config (only if missing)
mkdir -p ~/.config/openxlr-midi-bridge
cp config/config.json ~/.config/openxlr-midi-bridge/config.json

# User service
mkdir -p ~/.config/systemd/user
cp systemd/openxlr-midi-bridge.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now openxlr-midi-bridge
```

## Configuration

Config file: `~/.config/openxlr-midi-bridge/config.json`  
Created automatically on first run with defaults. Edit and restart the bridge to apply changes.

### Full example

```json
{
  "midi_channel": 10,
  "knob_sensitivity": 3,
  "knob_flush_ms": 30,
  "knob_idle_secs": 2.0,
  "fader_cc": 9,
  "fader_channel": 10,
  "suppress_secs": 1.0,
  "elgato": { "ip": "192.168.1.180", "port": 9123 },
  "profiles": ["Speakers", "Headphones"],
  "knobs": {
    "1": { "kind": "gain", "target": "xlr1", "min": -30, "max": 30 },
    "2": { "kind": "vol", "target": "browser", "min": 0, "max": 1 },
    "3": { "kind": "vol", "target": "game", "min": 0, "max": 1 },
    "4": { "kind": "vol", "target": "music", "min": 0, "max": 1 },
    "5": { "kind": "vol", "target": "youtube", "min": 0, "max": 1 },
    "6": { "kind": "vol", "target": "voicechat", "min": 0, "max": 1 },
    "7": { "kind": "vol", "target": "system", "min": 0, "max": 1 },
    "8": { "kind": "light_temp", "target": null, "min": 2900, "max": 7000 }
  },
  "buttons": {
    "8":  { "kind": "mic_mute", "target": null },
    "9":  { "kind": "send", "target": "browser" },
    "10": { "kind": "send", "target": "game" },
    "11": { "kind": "send", "target": "music" },
    "12": { "kind": "send", "target": "youtube" },
    "13": { "kind": "send", "target": "voicechat" },
    "14": { "kind": "send", "target": "system" },
    "15": { "kind": "light_toggle", "target": null },
    "16": { "kind": "cycle", "target": "browser" },
    "17": { "kind": "cycle", "target": "game" },
    "18": { "kind": "cycle", "target": "music" },
    "19": { "kind": "cycle", "target": "youtube" },
    "20": { "kind": "cycle", "target": "voicechat" },
    "21": { "kind": "cycle", "target": "system" },
    "22": { "kind": "reserved", "target": null },
    "23": { "kind": "profile_toggle", "target": null }
  },
  "mix_cycle": {
    "browser":   ["headphones", "speakers"],
    "game":      ["headphones", "speakers"],
    "music":     ["headphones", "speakers"],
    "youtube":   ["headphones", "speakers"],
    "voicechat": ["headphones", "speakers"],
    "system":    ["headphones", "speakers"]
  },
  "knob_press_notes": { "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7 }
}
```

### Key options

| Key | Description |
|-----|-------------|
| `midi_channel` | MIDI channel for CC messages (1–16, default 10) |
| `knob_sensitivity` | Delta multiplier. `3` ≈ 1 revolution for full range. Increase for faster. |
| `knob_flush_ms` | Coalescer interval. Lower = more responsive, more daemon load. |
| `knob_idle_secs` | How long WS state won't overwrite the knob LED after you turn it. |
| `suppress_secs` | How long to ignore WS state after a local change (mute/cycle). |
| `fader_cc` / `fader_channel` | Fader CC and channel for Elgato brightness. |
| `elgato.ip` / `elgato.port` | Ring Light LAN address and port (default 9123). |
| `profiles` | Ordered list for the profile toggle button. |
| `knobs[].kind` | `gain`, `vol`, or `light_temp`. |
| `buttons[].kind` | `mic_mute`, `send`, `cycle`, `light_toggle`, `profile_toggle`, `reserved`. |

### Knob kinds

- **`gain`** — sends `set` command to OpenXLR daemon (hardware gain, requires Wave XLR)
- **`vol`** — sends `setChannelVolume` for the named channel
- **`light_temp`** — controls Elgato color temperature

### Button kinds

- **`mic_mute`** — toggles USB mic mute via `pactl` (auto-detects Shure MV7 source)
- **`send`** — mutes/unmutes the channel on the active profile's primary mix
- **`cycle`** — cycles the channel between mixes listed in `mix_cycle`
- **`light_toggle`** — toggles Elgato on/off
- **`profile_toggle`** — cycles through `profiles` list (volumes preserved)
- **`reserved`** — no-op placeholder

### mix_cycle

Defines the ordered mix destinations for each channel when using `cycle` buttons. The first entry is the default on profile load.

## Service Management

```bash
# Status
systemctl --user status openxlr-midi-bridge

# Logs (follow)
journalctl --user -u openxlr-midi-bridge -f

# Logs (last 50 lines)
journalctl --user -u openxlr-midi-bridge -n 50

# Restart
systemctl --user restart openxlr-midi-bridge

# Stop / disable
systemctl --user disable --now openxlr-midi-bridge
```

The service:
- Requires `openxlr-daemon.service`
- Waits for `$XDG_RUNTIME_DIR/openxlr/control.sock` (up to 30 s)
- Restarts on failure (5 s delay)

## Running Manually

```bash
~/.local/bin/openxlr-midi-bridge.py
```

Logs startup state, resolved mic source, and any daemon command errors to stdout. Press `Ctrl+C` to stop.

## Troubleshooting

| Symptom | Check |
|---------|-------|
| Bridge won't start | `systemctl --user status openxlr-daemon`; verify socket: `ls -l $XDG_RUNTIME_DIR/openxlr/control.sock` |
| No MIDI input | `ls /dev/snd/midi*`; run manually to see port detection |
| Elgato not responding | Ping the IP from config; check port 9123; verify same network segment |
| Knobs not syncing | Ensure encoders are Relative1 mode (X-Touch Editor); adjust `knob_sensitivity` (try 1–5) |
| Mic mute not working | `pactl list sources short` — verify Shure/MV7 source appears |
| Profile toggle does nothing | OpenXLR profiles must match `profiles` list exactly (case-sensitive) |

## Uninstall

```bash
# Via script
./scripts/uninstall.sh
```

Or manually:

```bash
systemctl --user disable --now openxlr-midi-bridge
rm ~/.config/systemd/user/openxlr-midi-bridge.service
rm ~/.local/bin/openxlr-midi-bridge.py
rm -rf ~/.config/openxlr-midi-bridge
systemctl --user daemon-reload
pip uninstall -y python-rtmidi websockets
```

## License

MIT — free to use, modify, distribute.
