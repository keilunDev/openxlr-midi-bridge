#!/usr/bin/env python3
"""
openxlr-midi-bridge.py
X-Touch Mini (Relative1 encoders) ↔ OpenXLR daemon + Elgato Ring Light.

Config: ~/.config/openxlr-midi-bridge/config.json
(auto-created with defaults on first run)

Encoder config: Relative1 (set in X-Touch Editor → Encoders → Min Value)
"""
import json
import os
import socket
import subprocess
import threading
import time
import urllib.request

from rtmidi import MidiIn, MidiOut  # pip install python-rtmidi

# Debug mode - set to True for verbose logging
DEBUG = os.environ.get("OPENXLR_DEBUG", "0") == "1"

# ─── CONFIG FILE ──────────────────────────────────────────────────────────────

CONFIG_DIR = os.path.expanduser("~/.config/openxlr-midi-bridge")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

DEFAULTS = {
    "midi_channel": 10,
    "knob_sensitivity": 3,
    "knob_flush_ms": 30,
    "knob_idle_secs": 2.0,
    "fader_cc": 9,
    "fader_channel": 10,
    "suppress_secs": 2.0,
    "elgato": {
        "ip": "192.168.1.180",
        "port": 9123,
    },
    "profiles": ["Speakers", "Headphones"],
    "default_profile": "Speakers",
    "knobs": {
        "1": {"kind": "gain", "target": "xlr1", "min": -30, "max": 30},
        "2": {"kind": "vol", "target": "browser", "min": 0, "max": 1},
        "3": {"kind": "vol", "target": "game", "min": 0, "max": 1},
        "4": {"kind": "vol", "target": "music", "min": 0, "max": 1},
        "5": {"kind": "vol", "target": "youtube", "min": 0, "max": 1},
        "6": {"kind": "vol", "target": "voicechat", "min": 0, "max": 1},
        "7": {"kind": "vol", "target": "system", "min": 0, "max": 1},
        "8": {"kind": "light_temp", "target": None, "min": 2900, "max": 7000},
    },
    "buttons": {
        "8":  {"kind": "mic_mute", "target": None},
        "9":  {"kind": "send", "target": "browser"},
        "10": {"kind": "send", "target": "game"},
        "11": {"kind": "send", "target": "music"},
        "12": {"kind": "send", "target": "youtube"},
        "13": {"kind": "send", "target": "voicechat"},
        "14": {"kind": "send", "target": "system"},
        "15": {"kind": "light_toggle", "target": None},
        "16": {"kind": "cycle", "target": "browser"},
        "17": {"kind": "cycle", "target": "game"},
        "18": {"kind": "cycle", "target": "music"},
        "19": {"kind": "cycle", "target": "youtube"},
        "20": {"kind": "cycle", "target": "voicechat"},
        "21": {"kind": "cycle", "target": "system"},
        "22": {"kind": "reserved", "target": None},
        "23": {"kind": "profile_toggle", "target": None},
    },
    "mix_cycle": {
        "browser":   ["headphones", "speakers"],
        "game":      ["headphones", "speakers"],
        "music":     ["headphones", "speakers"],
        "youtube":   ["headphones", "speakers"],
        "voicechat": ["headphones", "speakers"],
        "system":    ["headphones", "speakers"],
    },
    "knob_press_notes": {
        "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7
    },
}

def load_config() -> dict:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w") as f:
            json.dump(DEFAULTS, f, indent=2)
        print(f"  Config created: {CONFIG_PATH}")
        return json.loads(json.dumps(DEFAULTS))
    with open(CONFIG_PATH) as f:
        cfg = json.load(f)
    merged = json.loads(json.dumps(DEFAULTS))
    _deep_merge(merged, cfg)
    return merged

def _deep_merge(base: dict, override: dict):
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v

CFG = load_config()

# ─── CONFIG (from file) ───────────────────────────────────────────────────────

SOCK = os.path.expandvars("$XDG_RUNTIME_DIR/openxlr/control.sock")
MIDI_CHANNEL = CFG["midi_channel"]
GLOBAL_CHANNEL = 0
KNOB_SENSITIVITY = CFG["knob_sensitivity"]
KNOB_FLUSH_MS = CFG["knob_flush_ms"]
KNOB_IDLE_SECS = CFG["knob_idle_secs"]
FADER_CC = CFG["fader_cc"]
FADER_CHANNEL = CFG["fader_channel"]
SUPPRESS_SECS = CFG["suppress_secs"]

ELGATO_IP = CFG["elgato"]["ip"]
ELGATO_PORT = CFG["elgato"]["port"]

PROFILES = CFG["profiles"]
DEFAULT_PROFILE = CFG.get("default_profile", PROFILES[0])
active_profile: str = DEFAULT_PROFILE
_profile_toggle_time: float = 0.0

KNOBS: dict[int, tuple] = {}
for k, v in CFG["knobs"].items():
    KNOBS[int(k)] = (v["kind"], v["target"], v["min"], v["max"])

BUTTONS: dict[int, tuple] = {}
for k, v in CFG["buttons"].items():
    BUTTONS[int(k)] = (v["kind"], v["target"])

MIX_CYCLE: dict[str, list] = CFG["mix_cycle"]
KNOB_PRESS_NOTES: dict[int, int] = {int(k): int(v) for k, v in CFG["knob_press_notes"].items()}

# ─── USB MIC MUTE (Shure MV7 via USB) ─────────────────────────────────────────

_mic_source: str | None = None

def _resolve_mic_source() -> str | None:
    global _mic_source
    if _mic_source:
        return _mic_source
    try:
        r = subprocess.run(
            ["pactl", "list", "sources", "short"],
            capture_output=True, text=True, timeout=2,
        )
        for line in r.stdout.splitlines():
            if "Shure" in line or "MV7" in line:
                _mic_source = line.split("\t")[1]
                print(f"  MIC_SOURCE resolved: {_mic_source!r}")
                return _mic_source
    except Exception as e:
        print(f"  _resolve_mic_source error: {e}")
    return None

def usb_mic_mute(mute: bool) -> bool:
    src = _resolve_mic_source()
    if not src:
        print("  WARNING: no mic source found, cannot mute")
        return False
    result = subprocess.run(
        ["pactl", "set-source-mute", src, "1" if mute else "0"],
        capture_output=True,
    )
    return result.returncode == 0

def usb_mic_is_muted() -> bool | None:
    src = _resolve_mic_source()
    if not src:
        return None
    try:
        r = subprocess.run(
            ["pactl", "get-source-mute", src],
            capture_output=True, text=True, timeout=2,
        )
        if r.returncode != 0:
            print(f"  pactl error (rc={r.returncode}): {r.stderr.strip()}")
            return None
        return "yes" in r.stdout
    except Exception as e:
        print(f"  usb_mic_is_muted error: {e}")
        return None

def usb_mic_is_muted_retry(retries: int = 5, delay: float = 0.5) -> bool | None:
    for _ in range(retries):
        result = usb_mic_is_muted()
        if result is not None:
            return result
        time.sleep(delay)
    return None

def mic_mute_poller():
    global mic_muted
    last = usb_mic_is_muted_retry()
    while True:
        time.sleep(1.0)
        cur = usb_mic_is_muted()
        if cur is not None and cur != last:
            if time.monotonic() - _mic_mute_suppress < SUPPRESS_SECS:
                continue  # Keep comparing against pre-tap value; PulseAudio lag
            last = cur
            mic_muted = cur
            set_button_led(8, mic_muted)

# ─── ELGATO LIGHT ─────────────────────────────────────────────────────────────

light_state = {"on": 0, "brightness": 50, "temperature": 250}

def elgato_sync() -> bool:
    """Sync light state from device. Returns True if successful."""
    try:
        req = urllib.request.Request(
            f"http://{ELGATO_IP}:{ELGATO_PORT}/elgato/lights",
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            data = json.loads(resp.read())
        if data.get("numberOfLights", 0) > 0:
            l = data["lights"][0]
            light_state["on"] = l.get("on", 0)
            light_state["brightness"] = max(0, min(100, l.get("brightness", 50)))
            light_state["temperature"] = max(143, min(344, l.get("temperature", 250)))
            return True
    except Exception:
        pass
    return False

def elgato_kelvin() -> int:
    t = max(143, min(344, light_state["temperature"]))
    return int(2900 + (344 - t) / (344 - 143) * (7000 - 2900))

def elgato_set_kelvin(kelvin: int):
    clamped = max(2900, min(7000, kelvin))
    elgato_val = int(344 - (clamped - 2900) / (7000 - 2900) * (344 - 143))
    elgato_set(temperature=max(143, min(344, elgato_val)))

def elgato_set(**kwargs):
    body = json.dumps({
        "numberOfLights": 1,
        "lights": [{
            "on": kwargs.get("on", light_state["on"]),
            "brightness": kwargs.get("brightness", light_state["brightness"]),
            "temperature": kwargs.get("temperature", light_state["temperature"]),
        }]
    }).encode()
    req = urllib.request.Request(
        f"http://{ELGATO_IP}:{ELGATO_PORT}/elgato/lights",
        data=body,
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            if resp.status == 200:
                light_state.update(kwargs)
                return True
            else:
                print(f"  [ELGATO] HTTP {resp.status}")
                return False
    except Exception as e:
        print(f"  [ELGATO] {e}")
        return False

def elgato_toggle():
    elgato_set(on=1 - light_state["on"])

def elgato_brightness(pct: int):
    elgato_set(brightness=max(0, min(100, pct)))

def elgato_restore():
    try:
        req = urllib.request.Request(
            f"http://{ELGATO_IP}:{ELGATO_PORT}/elgato/lights",
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            data = json.loads(resp.read())
        if data.get("numberOfLights", 0) > 0:
            l = data["lights"][0]
            light_state["on"] = l.get("on", 0)
            light_state["brightness"] = max(0, min(100, l.get("brightness", 50)))
            light_state["temperature"] = max(143, min(344, l.get("temperature", 250)))
    except Exception:
        pass

# ─── FADER COALESCER ──────────────────────────────────────────────────────────

_fader_value = None
_fader_lock = threading.Lock()

def fader_worker():
    global _fader_value
    while True:
        time.sleep(0.02)
        with _fader_lock:
            val = _fader_value
            _fader_value = None
        if val is not None:
            elgato_brightness(val)

# ─── KNOB ENGINE (Relative1 mode) ─────────────────────────────────────────────

_knob_pos: dict[int, int] = {}
_knob_delta: dict[int, int] = {}
_knob_lock = threading.Lock()
_knob_active_until: dict[int, float] = {}

def _rel1_delta(cc_val: int) -> int:
    if cc_val == 64:
        return 0
    if cc_val < 64:
        return cc_val
    return cc_val - 128

def knob_worker():
    while True:
        time.sleep(KNOB_FLUSH_MS / 1000.0)
        with _knob_lock:
            if not _knob_delta:
                continue
            deltas = dict(_knob_delta)
            _knob_delta.clear()

        now = time.monotonic()
        for cc, delta in deltas.items():
            if delta == 0:
                continue
            pos = _knob_pos.get(cc, 64)
            pos = max(0, min(127, pos + delta))
            _knob_pos[cc] = pos

            kind, target, min_v, max_v = KNOBS[cc]
            v = min_v + (pos / 127.0) * (max_v - min_v)
            _last_sent[cc] = now

            if kind == "gain":
                send_cmd({"cmd": "set", "control": "gain", "value": int(round(v))})
            elif kind == "vol":
                send_cmd({"cmd": "setChannelVolume", "channel": target, "value": round(v, 3)})
            elif kind == "light_temp":
                kelvin = int(v)
                elgato_set_kelvin(kelvin)

            set_knob_led(cc, pos)

# ─── MIDI OUT (LED feedback) ──────────────────────────────────────────────────

def find_xtouch():
    midi_in = MidiIn()
    for i in range(midi_in.get_port_count()):
        if "X-TOUCH MINI" in midi_in.get_port_name(i):
            return i
    raise RuntimeError("X-Touch Mini not found")

PORT = find_xtouch()

midi_out = MidiOut()
midi_out.open_port(PORT)

_midi_lock = threading.Lock()
_last_led: dict = {}

def set_knob_led(cc: int, value: int):
    v = max(0, min(127, int(value)))
    key = f"cc{cc}"
    with _midi_lock:
        if _last_led.get(key) == v:
            return
        _last_led[key] = v
        midi_out.send_message([0xB0 | MIDI_CHANNEL, cc, v])

def set_knob_mode(knob_index: int, mode: int):
    with _midi_lock:
        midi_out.send_message([0xB0 | GLOBAL_CHANNEL, 48 + knob_index, mode])

def _led_note(press_note: int) -> int:
    return press_note - 8

def set_button_led(press_note: int, on: bool):
    note = _led_note(press_note)
    vel = 1 if on else 0
    key = f"btn{press_note}"
    with _midi_lock:
        if _last_led.get(key) == vel:
            return
        _last_led[key] = vel
        midi_out.send_message([0x90 | GLOBAL_CHANNEL, note, vel])

def set_fader_position(brightness: int):
    val = int((max(0, min(100, brightness)) - 0) / 100 * 127)
    with _midi_lock:
        midi_out.send_message([0xB0 | MIDI_CHANNEL, FADER_CC, val])

# ─── OPENXLR API (synchronous commands) ────────────────────────────────────────

def send_cmd(cmd: dict) -> bool:
    """Send a command synchronously and wait for OpenXLR to acknowledge.
    Returns True on success, False on failure."""
    body = json.dumps(cmd).encode()
    req = (
        f"POST /api/v1/commands HTTP/1.1\r\n"
        f"Host: localhost\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode() + body

    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2)
    try:
        s.connect(SOCK)
        s.sendall(req)
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = s.recv(65536)
            if not chunk:
                break
            resp += chunk
        try:
            s.settimeout(0.5)
            rest = s.recv(65536)
            if rest:
                resp += rest
        except socket.timeout:
            pass
        if b'"ok":true' in resp:
            return True
        if b'"ok":false' in resp:
            print(f"  [CMD REJECTED] {cmd}")
        return False
    except Exception as e:
        print(f"  [CMD ERROR] {e}")
        return False
    finally:
        s.close()


def _recv_http_response(s: socket.socket) -> tuple[int, dict, bytes]:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = s.recv(65536)
        if not chunk:
            raise ConnectionError("connection closed before headers complete")
        data += chunk

    header_part, _, rest = data.partition(b"\r\n\r\n")
    lines = header_part.decode("utf-8", errors="replace").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    te = headers.get("transfer-encoding", "").lower()
    cl = headers.get("content-length")

    if te == "chunked":
        body = b""
        buf = rest
        while True:
            while b"\r\n" not in buf:
                chunk_data = s.recv(65536)
                if not chunk_data:
                    raise ConnectionError("connection closed mid-chunk")
                buf += chunk_data
            size_line, _, buf = buf.partition(b"\r\n")
            chunk_size = int(size_line.strip(), 16)
            if chunk_size == 0:
                break
            while len(buf) < chunk_size + 2:
                chunk_data = s.recv(65536)
                if not chunk_data:
                    raise ConnectionError("connection closed mid-chunk-data")
                buf += chunk_data
            body += buf[:chunk_size]
            buf = buf[chunk_size + 2:]
    elif cl is not None:
        expected = int(cl)
        body = rest
        while len(body) < expected:
            chunk = s.recv(65536)
            if not chunk:
                break
            body += chunk
        body = body[:expected]
    else:
        body = rest
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            body += chunk

    return status, headers, body

def http_get(path: str) -> dict | None:
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(SOCK)
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: localhost\r\n"
            f"Accept: application/json\r\n"
            f"Connection: close\r\n\r\n"
        ).encode()
        s.sendall(req)
        status, headers, body = _recv_http_response(s)
        s.close()

        if status != 200:
            print(f"  http_get {path}: HTTP {status} — {body[:200]!r}")
            return None

        return json.loads(body)
    except Exception as e:
        print(f"  http_get {path}: {type(e).__name__}: {e}")
        return None

# ─── SHARED STATE ─────────────────────────────────────────────────────────────

last_state: dict = {}
active_mix: dict = {}
channel_muted: dict = {}
mic_muted: bool = False
_last_sent: dict = {}
_user_cycled: set = set()

_mute_suppress: dict = {}
_mute_retry: dict = {}
_mute_gen: dict[str, int] = {}  # Generation counter for _reassert validation
_mute_mix: dict[str, str] = {}   # Which mix target was muted by toggle_mute
_mic_mute_suppress: float = 0.0
_toggle_suppress: dict[int, float] = {}  # Button-specific suppress for light/profile toggles

_pending_volumes: dict[str, float] = {}

# ─── BUTTON DEBOUNCE ──────────────────────────────────────────────────────────

_last_btn_ts: dict[int, float] = {}
BTN_DEBOUNCE_SECS = 0.1  # 100 ms

def primary_mix() -> str:
    return "monitor2" if active_profile == "Speakers" else "monitor"

def get_channel(state: dict, channel_id: str) -> dict:
    channels = state.get("mixer", {}).get("channels", [])
    for ch in channels:
        if ch.get("id") == channel_id:
            return ch
    return {}

# ─── STATE DERIVATION ─────────────────────────────────────────────────────────

def debug_dump(state: dict):
    print("─── debug_dump ───")
    channels = state.get("mixer", {}).get("channels", [])
    for ch in channels:
        print(f"  ch={ch.get('id')!r}  mutedIn={ch.get('mutedIn')!r}  volume={ch.get('volume')!r}")
    mixes = state.get("mixer", {}).get("mixes", [])
    if mixes:
        for m in mixes:
            print(f"  mix id={m.get('id')!r}  name={m.get('name')!r}")
    print(f"  activeProfile={state.get('activeProfile')!r}")
    print(f"  primary_mix={primary_mix()!r}")
    print(f"  mic_source={_resolve_mic_source()!r}")
    print(f"  config={CONFIG_PATH}")
    print("──────────────────")

def derive_state(state: dict):
    channels = state.get("mixer", {}).get("channels", [])
    present_ids = {ch.get("id") for ch in channels}
    now = time.monotonic()
    p_mix = primary_mix()

    # Skip mic_mute LED updates while PulseAudio propagates
    if now - _mic_mute_suppress < SUPPRESS_SECS:
        pass
    
    for target in MIX_CYCLE:
        if target not in present_ids:
            continue
        # Skip during channel mute suppress window (user recently toggled)
        if now - _mute_suppress.get(target, 0) < SUPPRESS_SECS:
            continue

        ch = get_channel(state, target)
        muted_in = ch.get("mutedIn", [])

        # Update routing (only when first seen)
        in_mon = "monitor" in muted_in
        in_mon2 = "monitor2" in muted_in
        if in_mon and in_mon2:
            if target not in active_mix:
                active_mix[target] = "headphones"
        elif not in_mon and in_mon2:
            active_mix[target] = "headphones"
        elif in_mon and not in_mon2:
            active_mix[target] = "speakers"
        else:
            active_mix[target] = "headphones"
        if active_mix.get(target) == "speakers":
            _user_cycled.add(target)
        elif active_mix.get(target) == "headphones":
            _user_cycled.discard(target)

        # Sync channel muted state from hardware (NO send_cmd - read only)
        derived_muted = p_mix in muted_in
        channel_muted[target] = derived_muted

def apply_channel_state(target: str):
    dest = active_mix.get(target, "headphones")
    muted = channel_muted.get(target, False)
    p_mix = primary_mix()

    mon_muted = (dest != "headphones")
    mon2_muted = (dest != "speakers")

    if muted:
        if p_mix == "monitor":
            mon_muted = True
        else:
            mon2_muted = True

    send_cmd({"cmd": "setChannelMuted", "channel": target, "mix": "monitor", "value": mon_muted})
    send_cmd({"cmd": "setChannelMuted", "channel": target, "mix": "monitor2", "value": mon2_muted})
    _mute_suppress[target] = time.monotonic()
    _mute_retry.pop(target, None)

# ─── MIX ROUTING ──────────────────────────────────────────────────────────────

def cycle_mix(target: str):
    mixes = MIX_CYCLE.get(target, [])
    if len(mixes) < 2:
        return
    current = active_mix.get(target, mixes[0])
    idx = (mixes.index(current) + 1) % len(mixes)
    active_mix[target] = mixes[idx]
    _user_cycled.add(target)
    apply_channel_state(target)

def toggle_mute(target: str):
    p_mix = primary_mix()
    prev_muted = channel_muted.get(target, False)
    desired_muted = not prev_muted
    success = send_cmd({"cmd": "setChannelMuted", "channel": target, "mix": p_mix, "value": desired_muted})
    if DEBUG:
        print(f"    toggle_mute({target}): prev={prev_muted} -> desired={desired_muted}, success={success}, p_mix={p_mix}")
    if success:
        channel_muted[target] = desired_muted  # Update local state only after confirmation
        _mute_suppress[target] = time.monotonic()  # CRITICAL: prevent 500ms poll from clobbering

def update_cycle_led(note: int, target: str):
    if target in _user_cycled:
        set_button_led(note, active_mix.get(target, "headphones") == "speakers")
    else:
        set_button_led(note, False)

def update_mute_led(note: int, target: str):
    set_button_led(note, channel_muted.get(target, False))

# ─── PROFILE TOGGLE ───────────────────────────────────────────────────────────

def snapshot_volumes():
    global _pending_volumes
    _pending_volumes.clear()
    for cc, (kind, target, _, _) in KNOBS.items():
        if kind != "vol":
            continue
        ch = get_channel(last_state, target)
        if ch:
            _pending_volumes[target] = ch.get("volume", 1.0)

def restore_volumes():
    global _pending_volumes
    if not _pending_volumes:
        return
    for target, vol in _pending_volumes.items():
        send_cmd({"cmd": "setChannelVolume", "channel": target, "value": round(vol, 3)})
    for cc, (kind, target, min_v, max_v) in KNOBS.items():
        if kind == "vol" and target in _pending_volumes:
            v = _pending_volumes[target]
            pos = int((v - min_v) / (max_v - min_v) * 127) if max_v != min_v else 0
            _knob_pos[cc] = max(0, min(127, pos))
            set_knob_led(cc, _knob_pos[cc])
    _pending_volumes.clear()
    print(f"  Volumes restored after profile switch")

def toggle_profile() -> bool:
    global active_profile, _profile_toggle_time
    idx = (PROFILES.index(active_profile) + 1) % len(PROFILES)
    new_profile = PROFILES[idx]
    snapshot_volumes()
    success = send_cmd({"cmd": "loadProfile", "name": new_profile})
    if success:
        active_profile = new_profile
        _profile_toggle_time = time.monotonic()
        active_mix.clear()
        _mute_suppress.clear()
        _mute_retry.clear()
        _user_cycled.clear()
        _mute_mix.clear()
    return success

def sync_active_profile(state: dict):
    global active_profile, _mute_mix
    profile = state.get("activeProfile", "")
    if profile not in PROFILES:
        return
    if profile == active_profile:
        return
    if time.monotonic() - _profile_toggle_time < SUPPRESS_SECS:
        return
    # Profile changed - invalidate cached mute mix since mix definitions change
    _mute_mix.clear()
    active_profile = profile

# ─── COMMAND BUTTON ───────────────────────────────────────────────────────────

def run_command(cmd: str | list):
    """Execute a user-defined command from config. Supports list or shell string."""
    try:
        if isinstance(cmd, list):
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        else:
            result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=5)
        if result.returncode != 0:
            print(f"  CMD FAILED (rc={result.returncode}): {cmd}\n  stderr: {result.stderr.strip()}")
        else:
            print(f"  CMD OK: {cmd}")
    except Exception as e:
        print(f"  CMD ERROR: {e}")

# ─── MIDI IN ──────────────────────────────────────────────────────────────────

def on_midi(data):
    global last_state, active_profile, _fader_value, mic_muted, _mic_mute_suppress
    status = data[0]
    ch = status & 0x0F

    if status & 0xF0 == 0xB0:
        cc, val = data[1], data[2]

        if cc == FADER_CC and ch == FADER_CHANNEL:
            with _fader_lock:
                _fader_value = int(val / 127 * 100)
            return

        if cc not in KNOBS:
            return

        delta = _rel1_delta(val)
        now = time.monotonic()
        with _knob_lock:
            if delta != 0:
                _knob_delta[cc] = _knob_delta.get(cc, 0) + delta * KNOB_SENSITIVITY
            _knob_active_until[cc] = now + KNOB_IDLE_SECS

        _last_sent[cc] = now

    elif status & 0xF0 == 0x90 or status & 0xF0 == 0x80:
        # Note On (0x90) for toggle ON, Note Off (0x80) for toggle OFF
        # Both should trigger toggle button actions
        note, vel = data[1], data[2]
        
        now = time.monotonic()
        if now - _last_btn_ts.get(note, 0) < BTN_DEBOUNCE_SECS:
            return
        _last_btn_ts[note] = now

        if note in KNOB_PRESS_NOTES:
            cc = KNOB_PRESS_NOTES[note]
            _, target, _, _ = KNOBS[cc]
            cycle_mix(target)
            for btn_note, (btn_kind, btn_target) in BUTTONS.items():
                if btn_kind == "cycle" and btn_target == target:
                    update_cycle_led(btn_note, target)
                    break

        elif note in BUTTONS:
            kind, target = BUTTONS[note]

            if kind == "mic_mute":
                new_muted = not mic_muted
                if DEBUG:
                    print(f"  Button {note} MIC_MUTE: {mic_muted} -> {new_muted}")
                if usb_mic_mute(new_muted):
                    mic_muted = new_muted
                    _mic_mute_suppress = time.monotonic()
                    set_button_led(note, mic_muted)

            elif kind == "send":
                if DEBUG:
                    print(f"  Button {note} SEND({target}): channel_muted={channel_muted.get(target, False)}")
                toggle_mute(target)
                set_button_led(note, channel_muted.get(target, False))

            elif kind == "cycle":
                cycle_mix(target)
                update_cycle_led(note, target)

            elif kind == "light_toggle":
                new_on = 1 - light_state["on"]
                if DEBUG:
                    print(f"  Button {note} LIGHT_TOGGLE: {light_state['on']} -> {new_on}")
                if elgato_set(on=new_on):
                    now = time.monotonic()
                    _toggle_suppress[note] = now
                    set_button_led(note, light_state["on"] == 1)

            elif kind == "profile_toggle":
                if DEBUG:
                    print(f"  Button {note} PROFILE_TOGGLE: {active_profile} -> {PROFILES[(PROFILES.index(active_profile) + 1) % len(PROFILES)]}")
                if toggle_profile():
                    now = time.monotonic()
                    _toggle_suppress[note] = now
                    set_button_led(note, active_profile == "Speakers")

            elif kind == "command":
                run_command(target)
                set_button_led(note, True)
                threading.Timer(0.5, lambda n=note: set_button_led(n, False)).start()

# ─── STATE SYNC: OpenXLR → LEDs ───────────────────────────────────────────────

def update_leds(state: dict):
    global mic_muted
    now = time.monotonic()
    
    # Sync hardware state (channel_muted, active_mix) - always do this with polling
    derive_state(state)
    
    sync_active_profile(state)
    
    # mic_mute is managed by on_midi and mic_mute_poller
    if now - _mic_mute_suppress < SUPPRESS_SECS:
        pass  # Skip - already set correctly by on_midi
    else:
        set_button_led(8, mic_muted)

    for cc, (kind, target, min_v, max_v) in KNOBS.items():
        if now < _knob_active_until.get(cc, 0):
            continue

        if kind == "gain":
            v = ((state.get("device") or {}).get("state") or {}).get("gainDb", 0)
        elif kind == "vol":
            ch_state = get_channel(state, target)
            v = ch_state.get("volume", 1.0)
        elif kind == "light_temp":
            v = elgato_kelvin()

        cc_val = (v - min_v) / (max_v - min_v) * 127 if max_v != min_v else 0
        set_knob_led(cc, cc_val)

    for note in range(9, 15):
        kind, target = BUTTONS.get(note, ("", None))
        if kind != "send":
            continue
        # Skip LED update during suppress window - already set correctly by toggle_mute
        if now - _mute_suppress.get(target, 0) < SUPPRESS_SECS:
            continue
        set_button_led(note, channel_muted.get(target, False))

    # Light toggle (button 15) - skip LED update during suppress
    if now - _toggle_suppress.get(15, 0) < SUPPRESS_SECS:
        pass
    else:
        set_button_led(15, light_state["on"] == 1)

    for note in range(16, 22):
        kind, target = BUTTONS.get(note, ("", None))
        if kind != "cycle":
            continue
        if target in _user_cycled:
            set_button_led(note, active_mix.get(target, "headphones") == "speakers")
        else:
            set_button_led(note, False)

    # Profile toggle (button 23) - skip LED update during suppress
    if now - _toggle_suppress.get(23, 0) < SUPPRESS_SECS:
        pass
    else:
        set_button_led(23, active_profile == "Speakers")

# ─── STATE POLLING (replaces WS to avoid profile re-apply conflicts) ───────────

def poll_state():
    """Poll OpenXLR state periodically instead of persistent WS connection.
    This avoids triggering the profile re-apply mechanism that fights user changes."""
    global last_state
    while True:
        try:
            state = http_get("/api/v1/state")
            if state and "mixer" in state:
                last_state = state
                update_leds(state)
        except Exception:
            pass
        time.sleep(0.5)

# ─── STARTUP RESTORE ──────────────────────────────────────────────────────────

def fetch_initial_state() -> dict | None:
    for _ in range(10):
        state = http_get("/api/v1/state")
        if state and "mixer" in state:
            return state
        time.sleep(0.5)
    return None

def restore_ui_state():
    global mic_muted, active_profile

    elgato_restore()
    set_fader_position(light_state["brightness"])

    hw_muted = usb_mic_is_muted_retry(retries=5, delay=0.5)
    if hw_muted is not None:
        mic_muted = hw_muted
        print(f"  Mic muted at startup: {mic_muted}")
    else:
        print("  WARNING: could not read mic mute state at startup")

    state = fetch_initial_state()
    if state:
        global last_state
        last_state = state
        profile = state.get("activeProfile", "")

        if profile != DEFAULT_PROFILE:
            print(f"  Startup: forcing profile '{DEFAULT_PROFILE}' (was '{profile}')")
            send_cmd({"cmd": "loadProfile", "name": DEFAULT_PROFILE})
            active_profile = DEFAULT_PROFILE
            _profile_toggle_time = time.monotonic()
        elif profile in PROFILES:
            active_profile = profile
        else:
            active_profile = DEFAULT_PROFILE

        debug_dump(state)

        # Initialize channel_muted from hardware (profile's mute state)
        p_mix = primary_mix()
        for ch in state.get("mixer", {}).get("channels", []):
            target = ch.get("id")
            if target in MIX_CYCLE:
                channel_muted[target] = p_mix in ch.get("mutedIn", [])

        for cc, (kind, target, min_v, max_v) in KNOBS.items():
            if kind == "gain":
                v = ((state.get("device") or {}).get("state") or {}).get("gainDb", 0)
            elif kind == "vol":
                ch_state = get_channel(state, target)
                v = ch_state.get("volume", 1.0)
            elif kind == "light_temp":
                v = elgato_kelvin()
            cc_val = int((v - min_v) / (max_v - min_v) * 127) if max_v != min_v else 0
            _knob_pos[cc] = max(0, min(127, cc_val))
            set_knob_led(cc, cc_val)

        set_button_led(15, light_state["on"] == 1)
        update_leds(state)
        print(f"Initial state loaded (profile: {active_profile}, mic_muted: {mic_muted})")
    else:
        print("WARNING: could not fetch initial OpenXLR state; will sync on WS connect")

# ─── MAIN ─────────────────────────────────────────────────────────────────────

def main():
    for i in range(8):
        set_knob_mode(i, 0)

    restore_ui_state()

    threading.Thread(target=fader_worker, daemon=True).start()
    threading.Thread(target=knob_worker, daemon=True).start()
    threading.Thread(target=mic_mute_poller, daemon=True).start()
    threading.Thread(target=poll_state, daemon=True).start()

    midi_in = MidiIn()
    midi_in.open_port(PORT)

    print("Bridge running. Ctrl+C to stop.")
    try:
        while True:
            msg = midi_in.get_message()
            if msg:
                message, _delta = msg
                on_midi(message)
            time.sleep(0.001)
    except KeyboardInterrupt:
        print("\nStopped.")

if __name__ == "__main__":
    main()   