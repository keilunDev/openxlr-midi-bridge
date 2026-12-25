#!/usr/bin/env python3
"""
openxlr-midi-bridge.py
X-Touch Mini (Relative1 encoders) ↔ OpenXLR daemon + Elgato Ring Light.

Config: ~/.config/openxlr-midi-bridge/config.json
(auto-created with defaults on first run)

Encoder config: Relative1 (set in X-Touch Editor → Encoders → Min Value)
"""
import asyncio
import json
import os
import queue
import socket
import subprocess
import threading
import time
import urllib.request

from websockets.asyncio.client import unix_connect  # websockets >= 13
from rtmidi import MidiIn, MidiOut  # pip install python-rtmidi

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
    "suppress_secs": 1.0,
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

def usb_mic_mute(mute: bool):
    src = _resolve_mic_source()
    if not src:
        print("  WARNING: no mic source found, cannot mute")
        return
    subprocess.run(
        ["pactl", "set-source-mute", src, "1" if mute else "0"],
        capture_output=True,
    )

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
            last = cur
            mic_muted = cur
            set_button_led(8, mic_muted)

# ─── ELGATO LIGHT ─────────────────────────────────────────────────────────────

light_state = {"on": 0, "brightness": 50, "temperature": 250}
elgato_queue = queue.Queue()

def elgato_kelvin() -> int:
    t = light_state["temperature"]
    return int(2900 + (344 - t) / (344 - 143) * (7000 - 2900))

def elgato_set_kelvin(kelvin: int):
    clamped = max(2900, min(7000, kelvin))
    elgato_val = int(344 - (clamped - 2900) / (7000 - 2900) * (344 - 143))
    elgato_set(temperature=max(143, min(344, elgato_val)))

def elgato_set(**kwargs):
    light_state.update(kwargs)
    body = json.dumps({
        "numberOfLights": 1,
        "lights": [{
            "on": light_state["on"],
            "brightness": light_state["brightness"],
            "temperature": light_state["temperature"],
        }]
    }).encode()
    req = urllib.request.Request(
        f"http://{ELGATO_IP}:{ELGATO_PORT}/elgato/lights",
        data=body,
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    elgato_queue.put(req)

def elgato_toggle():
    elgato_set(on=1 - light_state["on"])

def elgato_brightness(pct: int):
    elgato_set(brightness=max(3, min(100, pct)))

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
            light_state["brightness"] = l.get("brightness", 50)
            light_state["temperature"] = l.get("temperature", 250)
    except Exception:
        pass

def elgato_worker():
    while True:
        req = elgato_queue.get()
        while not elgato_queue.empty():
            req = elgato_queue.get()
        try:
            urllib.request.urlopen(req, timeout=1)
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
    val = int((max(3, min(100, brightness)) - 3) / 97 * 127)
    with _midi_lock:
        midi_out.send_message([0xB0 | MIDI_CHANNEL, FADER_CC, val])

# ─── OPENXLR API (persistent connection + drain thread) ──────────────────────

cmd_queue = queue.Queue()

def send_cmd(cmd: dict):
    cmd_queue.put(cmd)

def cmd_worker():
    while True:
        s = None
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(SOCK)
            s.settimeout(None)

            def drain():
                while True:
                    try:
                        data = s.recv(65536)
                        if not data:
                            break
                        try:
                            if data.startswith(b"HTTP/"):
                                body = data.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in data else b""
                                if b'"ok":false' in body:
                                    print(f"  CMD ERROR: {body[:300]!r}")
                        except Exception:
                            pass
                    except Exception:
                        break

            threading.Thread(target=drain, daemon=True).start()

            while True:
                cmd = cmd_queue.get()
                body = json.dumps(cmd).encode()
                req = (
                    f"POST /api/v1/commands HTTP/1.1\r\n"
                    f"Host: localhost\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n\r\n"
                ).encode() + body
                try:
                    s.sendall(req)
                except Exception:
                    cmd_queue.putleft(cmd)
                    raise

        except Exception:
            if s:
                try: s.close()
                except Exception: pass
            time.sleep(0.5)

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
_mic_mute_suppress: float = 0.0

_pending_volumes: dict[str, float] = {}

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

    for target in MIX_CYCLE:
        if target not in present_ids:
            continue
        if now - _mute_suppress.get(target, 0) < SUPPRESS_SECS:
            continue

        ch = get_channel(state, target)
        muted_in = ch.get("mutedIn", [])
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

        derived_muted = p_mix in muted_in
        local_muted = channel_muted.get(target, False)

        if derived_muted != local_muted:
            retries = _mute_retry.get(target, 0)
            if retries < 3:
                print(f"  MISMATCH {target}: local={local_muted} openxlr={derived_muted} → re-sending (retry {retries+1})")
                send_cmd({"cmd": "setChannelMuted", "channel": target, "mix": p_mix, "value": local_muted})
                _mute_retry[target] = retries + 1
                _mute_suppress[target] = now
                continue
            else:
                print(f"  MISMATCH {target}: giving up after {retries} retries, adopting OpenXLR state")
                _mute_retry.pop(target, None)

        channel_muted[target] = derived_muted
        _mute_retry.pop(target, None)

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
    channel_muted[target] = not channel_muted.get(target, False)
    p_mix = primary_mix()
    send_cmd({"cmd": "setChannelMuted", "channel": target, "mix": p_mix, "value": channel_muted[target]})
    _mute_suppress[target] = time.monotonic()
    _mute_retry.pop(target, None)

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

def toggle_profile():
    global active_profile, _profile_toggle_time
    idx = (PROFILES.index(active_profile) + 1) % len(PROFILES)
    new_profile = PROFILES[idx]
    snapshot_volumes()
    send_cmd({"cmd": "loadProfile", "name": new_profile})
    active_profile = new_profile
    _profile_toggle_time = time.monotonic()
    channel_muted.clear()
    active_mix.clear()
    _mute_suppress.clear()
    _mute_retry.clear()
    _user_cycled.clear()

def sync_active_profile(state: dict):
    global active_profile
    profile = state.get("activeProfile", "")
    if profile not in PROFILES:
        return
    if profile == active_profile:
        return
    if time.monotonic() - _profile_toggle_time < 2.0:
        return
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
                _fader_value = int(val / 127 * 97) + 3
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

    elif status & 0xF0 in (0x90, 0x80):
        note, vel = data[1], data[2]

        if status & 0xF0 == 0x90 and vel == 0:
            return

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
                mic_muted = not mic_muted
                usb_mic_mute(mic_muted)
                _mic_mute_suppress = time.monotonic()
                set_button_led(note, mic_muted)

            elif kind == "send":
                toggle_mute(target)
                update_mute_led(note, target)

            elif kind == "cycle":
                cycle_mix(target)
                update_cycle_led(note, target)

            elif kind == "light_toggle":
                elgato_toggle()
                set_button_led(note, light_state["on"] == 1)

            elif kind == "profile_toggle":
                toggle_profile()
                set_button_led(note, active_profile == "Speakers")

            elif kind == "command":
                run_command(target)
                set_button_led(note, True)
                threading.Timer(0.5, lambda n=note: set_button_led(n, False)).start()

# ─── STATE SYNC: OpenXLR → LEDs ───────────────────────────────────────────────

def update_leds(state: dict):
    global mic_muted, _mic_mute_suppress
    derive_state(state)
    sync_active_profile(state)
    now = time.monotonic()

    if now - _mic_mute_suppress > SUPPRESS_SECS:
        hw_muted = usb_mic_is_muted()
        if hw_muted is not None:
            mic_muted = hw_muted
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
        set_button_led(note, channel_muted.get(target, False))

    set_button_led(15, light_state["on"] == 1)

    for note in range(16, 22):
        kind, target = BUTTONS.get(note, ("", None))
        if kind != "cycle":
            continue
        if target in _user_cycled:
            set_button_led(note, active_mix.get(target, "headphones") == "speakers")
        else:
            set_button_led(note, False)

    set_button_led(23, active_profile == "Speakers")

# ─── EVENT LISTENER ───────────────────────────────────────────────────────────

async def listen_events():
    global last_state
    while True:
        try:
            async with unix_connect(SOCK, uri="ws://localhost/api/v1/events") as ws:
                print("WS connected")

                state = http_get("/api/v1/state")
                if state and "mixer" in state:
                    last_state = state
                    update_leds(state)
                    print(f"LEDs synced on WS connect (profile: {active_profile})")

                while True:
                    msg = json.loads(await ws.recv())
                    if "mixer" in msg:
                        last_state = msg
                        update_leds(msg)
                    elif "activeProfile" in msg:
                        state = http_get("/api/v1/state")
                        if state and "mixer" in state:
                            last_state = state
                            restore_volumes()
                            update_leds(state)
                            print(f"LEDs re-synced after profile change → {active_profile}")
        except Exception as e:
            print(f"WS error: {e}")
            await asyncio.sleep(1)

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

        # Force the configured default profile on startup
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

    threading.Thread(target=cmd_worker, daemon=True).start()
    threading.Thread(target=elgato_worker, daemon=True).start()
    threading.Thread(target=fader_worker, daemon=True).start()
    threading.Thread(target=knob_worker, daemon=True).start()
    threading.Thread(target=mic_mute_poller, daemon=True).start()
    threading.Thread(target=lambda: asyncio.run(listen_events()), daemon=True).start()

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