#!/usr/bin/env python3
"""WatchDogsGo — new-UI prototype (raylib).

Default view: MAP/RADAR fullscreen + live TERMINAL below; tab menu hidden,
opens on TAB. CRT scanlines + intermittent glitch, drawn (no GLSL, works on any
GL/GLES). Real data via backend.py — reuses the OG watchdogs managers for ESP32
serial, GPS, network parsing and loot (imports the existing loot database).
Falls back to a demo view when the backend / ESP32 is unavailable.

Keys: TAB menu | <-/-> tab, UP/DOWN item (menu) | C cycle loot marker |
      G view: map / radar / clean | F fullscreen | ESC = quit prompt (Y/N)
"""
import json
import math
import os
import random
import re
import stat
import sys
import time
from pyray import *
import raylib as _rl_raw     # the unwrapped functions, for calls made hundreds of times a frame

HERE = os.path.dirname(os.path.abspath(__file__))
A = os.path.join(HERE, "assets")
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# ---- player "Text size" preference (global UI font scale) --------------------
# Three steps. LARGE is the default the owner wants (bigger than the old 1.16).
# WDGO_UISCALE (env) overrides this and locks the in-game setting.
TEXT_SIZES = [("NORMAL", 1.16), ("LARGE", 1.35), ("XL", 1.5)]
_TEXT_SIZE_MAP = dict(TEXT_SIZES)
DEFAULT_TEXT_SIZE = "LARGE"


def _ui_prefs_path():
    return os.path.join(os.path.expanduser("~"), ".wdgo", "ui.json")


def _read_ui_prefs():
    """('ok', dict) | ('missing', {}) | ('bad', {}) corrupt JSON | ('unsafe', {}) a
    file we do not read (link, FIFO, too big) - and therefore never overwrite.
    The game runs as root and reads the player's folder: never through a link,
    never blocking on a FIFO / device, never more than a small file."""
    try:
        fd = os.open(_ui_prefs_path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return "missing", {}
    except OSError:
        return "unsafe", {}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 65536:
            return "unsafe", {}
        raw = os.read(fd, 65537)
        if len(raw) > 65536:
            return "unsafe", {}
        d = json.loads(raw.decode("utf-8", "replace"))
        return ("ok", d) if isinstance(d, dict) else ("bad", {})
    except (ValueError, RecursionError):
        return "bad", {}
    except OSError:
        return "unsafe", {}
    finally:
        os.close(fd)


def load_ui_prefs():
    return _read_ui_prefs()[1]


def save_text_size(name):
    """Persist the chosen Text size step into ~/.wdgo/ui.json (atomic, best effort)."""
    p = _ui_prefs_path()
    dfd = -1
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        state, d = _read_ui_prefs()
        if state == "unsafe":
            return                           # keep a file we would not read: never replace it blind
        d["text_size"] = name
        # the game runs as root and writes into the player's folder: work relative to
        # the directory opened without following links, through a NEW private temp
        # file, so a planted link can never redirect the write
        dfd = os.open(os.path.dirname(p), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        tmp = ".ui.%d.%s.tmp" % (os.getpid(), os.urandom(4).hex())
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dfd)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(d, f)
            os.replace(tmp, os.path.basename(p), src_dir_fd=dfd, dst_dir_fd=dfd)
        except Exception:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
            raise
    except Exception:
        pass
    finally:
        if dfd >= 0:
            os.close(dfd)


def save_ui_pref(key, value):
    """Persist one UI preference into ~/.wdgo/ui.json (atomic, best effort).
    Same link-safe write as save_text_size, generalised to any key/value."""
    p = _ui_prefs_path()
    dfd = -1
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        state, d = _read_ui_prefs()
        if state == "unsafe":
            return                           # keep a file we would not read: never replace it blind
        d[key] = value
        dfd = os.open(os.path.dirname(p), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        tmp = ".ui.%d.%s.tmp" % (os.getpid(), os.urandom(4).hex())
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dfd)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(d, f)
            os.replace(tmp, os.path.basename(p), src_dir_fd=dfd, dst_dir_fd=dfd)
        except Exception:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
            raise
    except Exception:
        pass
    finally:
        if dfd >= 0:
            os.close(dfd)


def initial_text_size():
    """Stored step name, defaulting to LARGE for new AND existing players."""
    name = load_ui_prefs().get("text_size")
    return name if isinstance(name, str) and name in _TEXT_SIZE_MAP else DEFAULT_TEXT_SIZE
_ROOT = os.path.dirname(HERE)          # repo root, so the `watchdogs` package imports
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
# NOTE: `backend` (as `be`) is imported INSIDE main(), right after the instant
# pre-splash frame — its heavy managers import (serial/gps/network/loot + numpy)
# is a big chunk of cold-start time, so we draw "INITIALIZING" first, then import.
from watchdogs import channel_plan as chplan   # passive multi-card monitor channel plan (pure math, no radio)
from watchdogs import air_id            # device watch: names of the device kinds
from watchdogs import aprs as aprsmod   # APRS TNC2 frame builder/validator — compose PREVIEW only, never transmits
import wdgo_extras   # EXTRAS platform — pure stdlib, no raylib (see docs/EXTRAS_spec.md)
import wdgo_extras_hub   # EXTRAS hub client (signed index, checksum-verified installs)

W, H = 1280, 720


# --- Font glyph coverage -----------------------------------------------------
# Every TTF is baked with this codepoint set (load_font_ex below), so chat,
# status and mesh text render Polish/European letters and our punctuation as
# real glyphs instead of the "?" raylib draws for an unbaked codepoint. Keep
# _FONT_CP_LIST (ordered, for baking) and _FONT_CPS (set, for the display
# fallback) in step.
_FONT_CP_LIST = (
    list(range(0x20, 0x7F))        # ASCII printable
    + list(range(0xA0, 0x100))     # Latin-1 Supplement (Western European, ° ± × ÷ § µ ·)
    + list(range(0x100, 0x180))    # Latin Extended-A (Polish + most of Europe)
    + [0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015,   # hyphen/dashes – —
       0x2018, 0x2019, 0x201C, 0x201D,                   # ' ' " "
       0x2022, 0x2026, 0x2192, 0x21AA, 0x2713, 0x20AC])   # • … → ↪ ✓ €
_FONT_CPS = frozenset(_FONT_CP_LIST)
_FALLBACK_CH = "\u00b7"            # neutral middle dot (0xB7, baked) for unknown glyphs


def _disp(s):
    """Make an UNTRUSTED/incoming string safe to draw on ONE line.

    - collapses every C0/C1 control char and whitespace run (incl. embedded
      newlines/tabs that would otherwise spill onto the next chat row) to a
      single space, trimmed;
    - replaces any codepoint not baked into the fonts with a neutral '·' so a
      stray emoji/CJK degrades gracefully instead of rendering as '?'.
    Pure printable-ASCII text (the common case, and already-filtered local
    input) returns unchanged via the fast path."""
    s = str(s)
    if s.isascii() and s.isprintable():
        return s
    out = []
    gap = False
    for ch in s:
        o = ord(ch)
        if o <= 0x20 or o == 0x7F or 0x80 <= o <= 0x9F:   # control / whitespace -> collapse
            gap = True
            continue
        if gap and out:
            out.append(" ")
        gap = False
        out.append(ch if o in _FONT_CPS else _FALLBACK_CH)
    return "".join(out)


def _flat(s):
    """Collapse any whitespace / control-char run to single spaces, trimmed.
    Used to fold a multi-line message into a one-line reply quote."""
    return re.sub(r"\s+", " ",
                  re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(s))).strip()


def _san_nick(n):
    """A #general nick is attacker-controlled: strip control chars and bound
    the length so it cannot corrupt or bloat an outgoing reply / mention."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "", str(n))[:48].strip()


def _wd_author(entry):
    """Real author of a WDGWars #general log entry = (dir, text, kind).

    Hub-relayed messages arrive as disp == 'WDGWars' with the TRUE author
    embedded at the start of the body ('author [team]: message', or just
    'author: message'); dig it out and strip a trailing '[team]' bracket.
    Other entries (our own 'out', plain lines) keep their display name.
    Returns None for system ('sys') lines."""
    _d, text, kind = entry
    if kind == "sys":
        return None
    disp, _, body = text.partition(": ")
    if disp == "WDGWars" and ": " in body:
        author = body.split(": ", 1)[0]
        author = re.sub(r"\s*\[[^\]]*\]\s*$", "", author).strip()
        return _san_nick(author or disp)
    return _san_nick(disp)


def _wd_body(entry):
    """Body of a #general entry = (dir, text, kind), author prefix removed.
    For a hub-relayed 'WDGWars: author [team]: message' this returns just
    'message'; for anything else it returns the text after the display name."""
    _d, text, kind = entry
    disp, _, body = text.partition(": ")
    if disp == "WDGWars" and ": " in body:
        return body.split(": ", 1)[1]
    return body


_COLORS = {}


def C(r, g, b, a=255):
    """A Color, reused: building one through the wrapper is slow and a frame needs
    hundreds of the same ones. Never write to the returned struct."""
    k = (r, g, b, a)
    c = _COLORS.get(k)
    if c is None:
        if len(_COLORS) > 8192:
            _COLORS.clear()
        c = _COLORS[k] = Color(r, g, b, a)
    return c


# Frame pacing. The screen is redrawn only as often as what is on it needs; the keyboard
# is still read 60 times a second, and any key brings the full rate back at once.
PACE_INPUT_S = 2.0        # full rate this long after the last key
PACE_MOTION, PACE_IDLE = 30, 20      # fps: something sweeps or scans | nothing but slow glows
_PACE_KEYS = tuple(range(32, 97)) + tuple(range(256, 349))    # every GLFW key raylib reports


def pace_input(is_down=_rl_raw.IsKeyDown, mouse_down=_rl_raw.IsMouseButtonDown):
    return any(map(is_down, _PACE_KEYS)) or any(map(mouse_down, (0, 1, 2)))


def pace_wait(st, fps, now=time.monotonic, sleep=time.sleep, poll=poll_input_events, live=pace_input):
    """Called after a frame: hold the next one back so frames come at `fps`, unless a key
    is in use. Returns as soon as a key goes down, so its press is handled right away.
    `st` holds 'key' (last input) and 'frame' (when the previous frame began)."""
    t = now()
    if live():
        st["key"] = t
    if fps < 60 and t - st["key"] >= PACE_INPUT_S:
        end = st["frame"] + 1.0 / fps
        while t < end:
            sleep(min(1.0 / 60, end - t))
            poll()
            t = now()
            if live():
                st["key"] = t
                break
    st["frame"] = now()


VOID = C(5, 7, 10); BG0 = C(13, 20, 32); BG1 = C(5, 8, 13)
SURF = C(16, 21, 30); EDGE = C(42, 53, 69)
TEAL = C(34, 211, 219); MAGENTA = C(255, 46, 136); PURPLE = C(178, 59, 214)
DANGER = C(255, 59, 48); SUCCESS = C(57, 255, 136); WARN = C(255, 176, 32); ICE = C(130, 220, 255)
HI = C(232, 240, 248); TXT = C(159, 176, 195); DIM = C(92, 107, 125); GHOST = C(47, 59, 73)

# Honeycomb (loot-tile) renderer. Hex vertices are built on the INTEGER axial grid so
# neighbouring cells share bit-identical corners: fills go through draw_triangle_fan and
# every wall is drawn EXACTLY ONCE (dedup by owner), giving a clean comb with no doubled
# edges and no gaps. No per-hex numbers (the full info shows only on selection).
_SQ3 = 1.7320508075688772
# flat-top hex corner offsets in (du, dv) units of (half_x, half_y), ccw from the +x vertex
_HEX_CORNERS = ((2, 0), (1, 1), (-1, 1), (-2, 0), (-1, -1), (1, -1))
# axial (dq, dr) step to the neighbour that shares corner[i-1]..corner[i] (edge i)
_HEX_NEIGHBORS = ((1, 0), (0, 1), (-1, 1), (-1, 0), (0, -1), (1, -1))
# Persistent, module-scope raylib scratch, allocated once and reused every frame (see
# wmp_map.py for the same idiom). draw_triangle_fan / draw_line_ex / draw_ring copy every
# vertex into the rlgl batch during the call and never retain the pointer, so one shared
# buffer can be refilled and redrawn per hex without any per-hex ffi allocation or GC churn.
_HEX_FAN = None          # Vector2[8]: [center, c0..c5, c0] for one triangle-fan fill
_HEX_SEG = None          # Vector2[2]: [start, end] for one wall / frame line, and ring centre
# Corner geometry depends only on the view + the hex set, so it is recomputed only when a
# cheap view signature changes; a standing map then does zero per-hex corner float-math.
_HEX_GEO = {"sig": None, "corners": None}


def draw_loot_tiles(clusters, cluster_sel, hack_tgt, hack_prog, coslat, cref):
    if not clusters:
        return
    import pyray as _pr
    ffi = _pr.ffi
    global _HEX_FAN, _HEX_SEG
    if _HEX_FAN is None:
        _HEX_FAN = ffi.new("Vector2[8]")
        _HEX_SEG = ffi.new("Vector2[2]")
    fan = _HEX_FAN
    seg = _HEX_SEG
    fan_ptr = ffi.addressof(fan, 0)
    anchor = clusters[0]
    _, q0, r0 = anchor["_key"]
    x0, y0 = anchor["x"], anchor["y"]
    radius = anchor["_R"]
    half_x = 0.5 * radius * (coslat / cref)
    half_y = 0.5 * _SQ3 * radius
    owners = {cc["_key"]: i for i, cc in enumerate(clusters)}
    wall = C(139, 173, 186, 152)
    white = C(242, 250, 255, 255)
    # corner geometry cache: 6 (x, y) floats per hex, keyed by a cheap view signature. On a
    # static map this is a dict hit and no corner math runs; any pan/zoom/LOD or hex-count
    # change shifts the signature and triggers a full recompute (centres are read live below,
    # so fills and walls always use one self-consistent frame of geometry).
    sig = (len(clusters), anchor["_key"], round(x0, 2), round(y0, 2),
           round(radius, 3), round(half_x, 3))
    geo = _HEX_GEO["corners"]
    if geo is None or _HEX_GEO["sig"] != sig:
        geo = []
        for cc in clusters:
            _, q, r = cc["_key"]
            dq, dr = q - q0, r - r0
            u, v = 3 * dq, dq + 2 * dr
            geo.append([(x0 + (u + du) * half_x, y0 - (v + dv) * half_y) for du, dv in _HEX_CORNERS])
        _HEX_GEO["sig"] = sig
        _HEX_GEO["corners"] = geo
    # PASS 1: fills (alpha rises with the point count; vertices on the shared axial grid)
    for idx, cc in enumerate(clusters):
        corners = geo[idx]
        fan[0].x = cc["x"]
        fan[0].y = cc["y"]
        for k in range(6):
            cx, cy = corners[k]
            fan[k + 1].x = cx
            fan[k + 1].y = cy
        fan[7].x = corners[0][0]
        fan[7].y = corners[0][1]
        c = cc["color"]
        band = min(5, int(cc["count"]).bit_length() - 1)
        fill = C(c.r, c.g, c.b, 44 + 18 * band)
        draw_triangle_fan(fan_ptr, 8, fill)
    # PASS 2: walls (each shared edge drawn once, by the higher-indexed owner of the pair;
    # an edge touching the selected cell is left to the white frame below)
    for idx, cc in enumerate(clusters):
        if idx == cluster_sel:
            continue
        level, q, r = cc["_key"]
        corners = geo[idx]
        for i, (dq, dr) in enumerate(_HEX_NEIGHBORS, start=1):
            peer = owners.get((level, q + dq, r + dr))
            if peer is not None and (peer < idx or peer == cluster_sel):
                continue
            ax, ay = corners[i - 1]
            bx, by = corners[i % 6]
            seg[0].x = ax
            seg[0].y = ay
            seg[1].x = bx
            seg[1].y = by
            draw_line_ex(seg[0], seg[1], 1.0, wall)
    # selected cell: full white frame
    if 0 <= cluster_sel < len(clusters):
        corners = geo[cluster_sel]
        for i in range(1, 7):
            ax, ay = corners[i - 1]
            bx, by = corners[i % 6]
            seg[0].x = ax
            seg[0].y = ay
            seg[1].x = bx
            seg[1].y = by
            draw_line_ex(seg[0], seg[1], 3.0, white)
    # hack progress ring on the targeted hex
    if 0 <= hack_tgt < len(clusters) and hack_prog > 0.0:
        outer = 0.76 * min(2.0 * half_x, radius)
        inner = max(0.0, outer - 2.5)
        tgt = clusters[hack_tgt]
        seg[0].x = tgt["x"]
        seg[0].y = tgt["y"]
        draw_ring(seg[0], inner, outer, -90.0, -90.0 + 360.0 * min(hack_prog, 1.0), 32, DANGER)

# Faithful mirror of watchdogs/app.py MENU_CATS. Each item is the OG 5-tuple
# (hotkey, label, cmd, state_key, input_type). cmd starting with "_" = host-side
# Python action in the OG app; real ESP32 serial commands otherwise.
TABS = [
    ("SCAN", TEAL, [
        ("1", "WiFi Scan",        "scan_networks",          "wifi_scan",    None),
        ("2", "BLE Scan",         "scan_bt",                "ble_scan",     None),
        ("t", "BT Tracker",       "scan_bt",                "bt_tracking",  "mac"),
        ("a", "AirTag Scan",      "scan_airtag",            "bt_airtag",    None),
    ]),
    ("SNIFF", ICE, [
        ("1", "WiFi Wardrive",    "_wardrive_wifi",         "wardriving",   None),
        ("m", "Multi-Card Monitor","_multicard_monitor",    "_multicard_mon", None),
        ("2", "BT Wardrive",      "_wardrive_bt",           "bt_scanning",  None),
        ("c", "Cluster Wardrive", "_cluster",               "_cluster_scr", None),
        ("k", "Import Fleet Key", "_fleet_import",          "_fleet_import", None),
        ("3", "Pkt Sniffer",      "start_sniffer",          "sniffer",      None),
        ("4", "HS Capture",       "start_handshake",        "handshake",    None),
        ("5", "HS Capture no SD", "start_handshake_serial", "handshake",    None),
    ]),
    ("ATTACK", DANGER, [
        ("1", "Deauth",           "start_deauth",           "deauth",       "bssid_ch"),
        ("2", "Blackout",         "start_blackout",         "blackout",     None),
        ("3", "HS Capture",       "start_handshake",        "handshake",    None),
        ("4", "Evil Twin",        "_evil_twin",             "evil_twin",    None),
        ("5", "SAE Flood",        "sae_overflow",           "sae_flood",    "bssid_ch"),
        ("6", "HS Capture no SD", "start_handshake_serial", "handshake",    None),
        ("7", "Evil Portal",      "_evil_portal",           "portal",       None),
        ("d", "Dragon Drain",     "_dragon_drain",          "dragon_drain", None),
        ("m", "MITM",             "_mitm",                  "mitm",         None),
        ("k", "BlueDucky (WIP)",  "_bd_wip",                "_bd_wip",      None),
        ("j", "RACE Attack (WIP)","_race_wip",              "_race_wip",    None),
    ]),
    ("ADDONS", WARN, [
        ("x", "BLE HID (WIP)",    "_bt_hid_wip",            "_bt_hid_wip",  None),
        ("i", "HID Type (WIP)",   "_bt_hid_wip",            "_bt_hid_wip",  None),
        ("9", "Mesh Messaging",   "_lora_mesh",             "_lora_mesh",   None),
        ("w", "WDGWars Chat",     "_wdgwars",               "wdgwars",      None),
        ("u", "WDGWars Sync",     "_wdgwars_sync",          "_wdg_sync",    None),
        ("k", "WDGWars Pair",     "_wdgwars_pair",          "_wdg_pair",    None),
        ("f", "Flipper Zero",     "_flipper",               "_flipper",     None),
        ("a", "ADS-B Radar",      "_sdr_adsb",              "_sdr_adsb",    None),
        ("4", "433 MHz Scanner",  "_sdr_433",               "_sdr_433",     None),
        ("g", "433 Capture",      "_sdr_grab433",           "_sdr_grab433", None),
        ("e", "Emergency Radio",  "_sdr_emergency",         "_sdr_emergency", None),
        ("h", "433 Hunter",       "_sdr_keyhunt",           "_sdr_keyhunt", None),
        ("b", "433 Beep",         "_keyhunt_beep",          "_keyhunt_beep", None),
        ("s", "Monster RF SubGHz","_subghz",                "_subghz",      None),
        ("m", "Mute Sounds",      "_mute_toggle",           "_mute_toggle", None),
        ("p", "PipBoy Watch",     "_watch_connect",         "_watch",       None),
        ("y", "Proximity",        "_prox_toggle",           "_prox_toggle", None),
        ("z", "Prox Radar",       "_prox_view",             "_prox_view",   None),
        ("d", "Device Watch",     "_devices",               "_devices",     None),
        ("r", "Radio UV-K5",      "_uvk5",                  "_uvk5",        None),
    ]),
    ("SYSTEM", SUCCESS, [
        ("x", "STOP ALL",         "stop",                   "_stop_all",    None),
        ("t", "Text size",        "_text_size",             "_text_size",   None),
        ("r", "Reboot ESP32",     "_reboot_esp32",          "_reboot",      None),
        ("g", "GPS",              "_toggle_gps",            "_gps_toggle",  None),
        ("l", "LoRa",             "_toggle_lora",           "_lora_toggle", None),
        ("d", "SDR",              "_toggle_sdr",            "_sdr_toggle",  None),
        ("b", "USB",              "_toggle_usb",            "_usb_toggle",  None),
        ("w", "Whitelist",        "_whitelist",             "_wl_screen",   None),
        ("y", "Radio (WiFi card)","_radio_matrix",          "_radio_mx",    None),
        ("u", "Upload WPA-SEC",   "_wpasec_upload",         "_wpasec_up",   None),
        ("p", "Download WPA-SEC", "_wpasec_download",       "_wpasec_dl",   None),
        ("v", "Upload WiGLE",     "_wigle_upload",          "_wigle_up",    None),
        ("f", "Flash ESP32",      "_flash_esp32",           "_flash_esp",   None),
        ("i", "Update Game",      "_update_game",           "_gameupd",     None),
        ("k", "Backup Data",      "_backup_export",         "_backup_exp",  None),
        ("o", "Restore Data",     "_backup_import",         "_backup_imp",  None),
        ("s", "Session Data",     "_session_data",          "_session_data", None),
        ("c", "Captured Data",    "_captured_data",         "_captured_data", None),
        ("a", "Offline Maps",     "_maps",                  "_maps",        None),
    ]),
    ("CRISIS", MAGENTA, [
        ("w", "Wikipedia (Kiwix)", "_srv_wiki",             "_srv_wiki",    None),
        ("c", "Offline Nav System","_srv_ctos",             "_srv_ctos",    None),
        ("n", "Organic Maps",      "_srv_nav",              "_srv_nav",     None),
        ("s", "Status",            "_srv_status",           "_srv_status",  None),
    ]),
]
# short PL descriptions shown as a dwell-tooltip on each menu item (keyed by label;
# duplicate labels across tabs mean the same thing, so one entry covers them)
MENU_DESC = {
    # SCAN
    "WiFi Scan": "One-shot WiFi scan (SSID, channel, signal, security). ESP32 or AC1200 host card - pick in SYSTEM>Radio. No GPS needed.",
    "BLE Scan": "Scan nearby Bluetooth LE devices. Runs on the ESP32 / external node. (Host CM5 Bluetooth is a BT Wardrive option, not a one-shot scan.)",
    "BT Tracker": "Track one BT device by MAC address (live signal strength).",
    "AirTag Scan": "Detect Apple AirTags and BLE trackers nearby.",
    # SNIFF
    "WiFi Wardrive": "Continuous WiFi scan -> live map + loot log. ESP32 or AC1200 host card (SYSTEM>Radio). GPS optional - scanning starts now, positions tag once it gets a fix.",
    "BT Wardrive": "Continuous BLE scan -> live map + loot log. ESP32 / node, or the uConsole's own CM5 Bluetooth (experimental, SYSTEM>Radio). GPS optional.",
    "Pkt Sniffer": "Capture raw WiFi packets in monitor mode.",
    "HS Capture": "Capture a WPA handshake (for cracking), saved to SD card.",
    "HS Capture no SD": "Capture a WPA handshake, streamed over serial (no SD card).",
    # ATTACK
    "Deauth": "Disconnect clients of a target network (deauth on BSSID+ch).",
    "Blackout": "Mass deauth across all channels (WiFi jamming).",
    "Evil Twin": "Clone an AP + login portal to capture credentials.",
    "SAE Flood": "Flood WPA3 with SAE Commit frames (WPA3 attack).",
    "Evil Portal": "Standalone rogue AP with a captive portal (no cloning).",
    "Dragon Drain": "Host-side WPA3 SAE flood (scapy) - exhausts the AP.",
    "MITM": "Man-in-the-middle: ARP spoofing + traffic capture.",
    "BlueDucky (WIP)": "HID injection over Bluetooth - work in progress.",
    "RACE Attack (WIP)": "Airoha BT exploit (bleak GATT) - work in progress.",
    # ADDONS
    "BLE HID (WIP)": "Emulate a keyboard/mouse over BLE - work in progress.",
    "HID Type (WIP)": "Type text as a BLE HID device - work in progress.",
    "Mesh Messaging": "LoRa mesh chat: pick MeshCore or Meshtastic, set region/band + preset, then chat (off-grid).",
    "WDGWars Chat": "WDGWars chat over Reticulum/LXMF (game).",
    "WDGWars Sync": "Upload wardriving/ADS-B/MeshCore loot to the WDGWars portal.",
    "Cluster Wardrive": "XIAO acts as ESP-NOW core for a node fleet; streams fleet hits over serial.",
    "Import Fleet Key": "Join an existing fleet: type/paste the WDGFLEET1 line or its bare 32-hex key (from a Marauder/CZ/phone), or put it in ~/.wdgo/fleet_import.txt. NOTE: the 'Fingerprint' the phone shows is NOT the key - you need the full 32-hex line behind its QR / COPY LINE.",
    "WDGWars Pair": "Link this device to your WDGWars account with a short code (no 64-hex key typing).",
    "Flipper Zero": "Drive a Flipper Zero (SubGHz, NFC, Device Info).",
    "ADS-B Radar": "Track aircraft via RTL-SDR (dump1090, 1090 MHz).",
    "433 MHz Scanner": "Listen for 433 MHz sensors (rtl_433).",
    "433 Capture": "Record 433 MHz signals: raw .cu8 (URH) + decoded log + Flipper .sub.",
    "Emergency Radio": "Detect emergency RF (fire VHF, police TETRA).",
    "433 Hunter": "Fox-hunt a 433.92 MHz signal (RSSI + beep). Trigger the remote.",
    "433 Beep": "Cycle the 433 Hunter beep volume: loud / quiet / off.",
    "Monster RF SubGHz": "Lab5 Monster RF (CC1101) - sub-GHz RX/record.",
    "Mute Sounds": "Mute game sounds.",
    "PipBoy Watch": "Connect the PipBoy watch (BLE NUS, PIN).",
    "Proximity": "Proximity radar for other WDGWars players (BLE adv).",
    "Device Watch": "Trackers, drones, camera glasses and other Bluetooth devices around you. Listens by itself in the background.",
    "Prox Radar": "Open the proximity radar screen.",
    "Radio UV-K5": "Quansheng UV-K5 (WDGWARS) APRS receive - heard stations on the map. RX only (cable = no speaker/mic).",
    # SYSTEM
    "STOP ALL": "Stop all running attacks and scans.",
    "Text size": "Cycle the on-screen text size: NORMAL / LARGE / XL (saved). WDGO_UISCALE overrides it.",
    "Reboot ESP32": "Reboot the ESP32 firmware.",
    "GPS": "Toggle the GPS receiver (position, fix).",
    "LoRa": "Toggle the LoRa power rail (SX1262). Off also stops MeshCore / Meshtastic.",
    "SDR": "Toggle power to the RTL-SDR dongle.",
    "USB": "Toggle the USB port power (AIO GPIO).",
    "Whitelist": "Edit the ignored-MAC whitelist.",
    "Radio (WiFi card)": "Pick ESP32 or a host AC1200 card per WiFi function (both connected).",
    "Multi-Card Monitor": "TEST MODE (experimental): pick USB Wi-Fi cards, [S] then [Y] to confirm; they enter monitor mode and hop channels. Nothing is saved or sent and your internet card is untouched. Each card shows APs NOW / TOTAL: unique access points heard in the last 20 s / since the test started. The test keeps running after [ESC] (HUD shows MON:TEST); [S] on the map or SYSTEM > STOP ALL stops it and restores the cards. [W] saves AP observations (from beacons/probes) as GPS-tagged wardrive rows - no raw frames, no client data, nothing transmitted. [P] pins a card to 2.4 or 5 GHz. [X] forgets the preferred host card (pre-picked, marked PREFERRED). [SPACE]/[P] edit the picked set while a test runs, then [ENTER] switches cards without ending the wardrive.",
    "Upload WPA-SEC": "Upload handshakes to WPA-sec (cloud cracking).",
    "Download WPA-SEC": "Download cracked passwords from WPA-sec.",
    "Upload WiGLE": "Upload wardriving CSV to wigle.net (needs WDG_WIGLE_NAME + WDG_WIGLE_TOKEN).",
    "Flash ESP32": "Flash firmware to the ESP32 (board picker).",
    "Update Game": "Update the game (git pull).",
    "Backup Data": "Export ALL your data (loot, XP, badges, chat ID) to one ~/wdgo-backup file.",
    "Restore Data": "Restore the newest ~/wdgo-backup file, then relaunch.",
    "Session Data": "Browse captured loot sessions; preview files or delete a session ([X]).",
    "Captured Data": "Captured credentials: Evil Twin / portal logins + WPA-sec cracked WiFi ([TAB] switch).",
    "Offline Maps": "Download / manage offline vector-map packs (continents). The map renders from these; hand-copied packs are detected automatically.",
    # CRISIS
    "Wikipedia (Kiwix)": "Offline Wikipedia (Kiwix) in a kiosk browser.",
    "Offline Nav System": "WDGWorldMap - offline navigation (map + routing).",
    "Organic Maps": "Organic Maps - offline vector maps + navigation.",
    "Status": "Check whether crisis services are up (Kiwix/map).",
}
TIP_DELAY = 3.5     # seconds of dwell on a menu item before its tooltip appears

# commands that are host-side Python actions but map cleanly to a serial command
_PY_TO_SERIAL = {"_reboot_esp32": "reboot"}
QUIPS = ["stay dark", "ghost mode", "ctrl+alt+hack", "connection is power"]
MARKERS = [  # angle_deg, radius_px, color, type, label, info
    (-120, 70,  TEAL,    "WiFi",  "HomeNet_5G",  "WPA2  -42dBm  ch6"),
    (60,   150, MAGENTA, "BLE",   "AirPods-9c",  "BLE  -61dBm"),
    (25,   100, PURPLE,  "MESH",  "WDG_koko",    "MeshCore  -55dBm"),
    (150,  175, ICE,     "ADS-B", "RYR4T",       "FL310  412kt"),
    (-50,  120, TEAL,    "WiFi",  "Linksys_2A",  "WPA2  -67dBm  ch1"),
    (-100, 210, MAGENTA, "BLE",   "Tile_ff01",   "BLE  -73dBm"),
]
TERM = [
    ("18:42:07", "> boot ok - serial /dev/ttyUSB0 115200", DIM),
    ("18:42:07", "ESP32 ready - firmware projectZero", TEAL),
    ("18:42:09", "GPS fix 3D - 7 sats - 44.26N 70.53W", SUCCESS),
    ("18:42:10", "idle - press TAB for menu", TXT),
]

# Addons that need a hardware module powered first. cmd -> (module_key, label, addon_name).
# When launched with the module OFF, the game asks before enabling it.
ADDON_DEPS = {
    "_meshcore":      ("lora", "LoRa", "MeshCore Messenger"),
    "_lora_mesh":     ("lora", "LoRa", "Mesh Messaging"),
    "_sdr_adsb":      ("sdr",  "SDR",  "ADS-B Radar"),
    "_sdr_433":       ("sdr",  "SDR",  "433 MHz Scanner"),
    "_sdr_grab433":   ("sdr",  "SDR",  "433 Capture"),
    "_sdr_emergency": ("sdr",  "SDR",  "Emergency Radio"),
    "_sdr_keyhunt":   ("sdr",  "SDR",  "433 Hunter"),
}


def _detect_crisis():
    """Presence detection for the CRISIS offline services. Returns the set of
    available keys among {'wiki','ctos','nav'}, or None on failure (=> show all;
    never hide functionality just because a probe errored). Env WDGO_CRISIS
    overrides for testing: a comma list, empty/'none' = nothing present."""
    ov = os.environ.get("WDGO_CRISIS")
    if ov is not None:
        return {t.strip() for t in ov.replace("none", "").split(",") if t.strip()}
    try:
        import shutil, socket, subprocess
        home = os.path.expanduser("~")               # survival data is the login user's,
        su = os.environ.get("SUDO_USER")             # not /root even when run under sudo
        if su:
            try:
                import pwd
                home = pwd.getpwnam(su).pw_dir
            except Exception:
                home = "/home/" + su

        def _port(p):
            try:
                with socket.create_connection(("localhost", p), 0.4):
                    return True
            except Exception:
                return False

        def _zim():
            try:
                return any(f.lower().endswith(".zim")
                           for f in os.listdir(os.path.join(home, "survival", "zim")))
            except Exception:
                return False

        avail = set()
        try:    # Organic Maps = user flatpak
            if subprocess.run(["flatpak", "info", "app.organicmaps.desktop"],
                              capture_output=True, timeout=4).returncode == 0:
                avail.add("nav")
        except Exception:
            pass
        if shutil.which("kiwix-serve") or _zim() or _port(8080):   # Wikipedia/Kiwix
            avail.add("wiki")
        if (os.path.exists(os.path.join(home, "survival", "pmtiles", "planet.pmtiles"))
                or _port(8082)                                     # Offline Nav / WDGWorldMap
                or os.path.exists(os.path.join(home, ".local", "share",
                                               "applications", "ctos-map.desktop"))):
            avail.add("ctos")
        return avail
    except Exception:
        return None


def main():
    shot = os.environ.get("WDGO_SHOT")
    set_config_flags(FLAG_VSYNC_HINT | FLAG_WINDOW_RESIZABLE)
    init_window(W, H, "WatchDogsGo")
    set_window_min_size(640, 360)
    if os.environ.get("WDGO_WINDOW"):            # testing: e.g. WDGO_WINDOW=1280x680
        try:
            _ww, _wh = (int(v) for v in os.environ["WDGO_WINDOW"].lower().split("x"))
            set_window_size(_ww, _wh)
        except ValueError:
            pass
    set_target_fps(60)

    # ---- fit-to-window presentation ------------------------------------------
    # The game always renders at W x H. On the uConsole the compositor gives the
    # window exactly W x H and nothing changes. On a desktop with a panel (e.g.
    # Parrot / MATE) a 1280x720 window on a 1280x720 screen runs off the bottom,
    # hiding the chat input and status lines: there the window is made resizable,
    # maximized into the free area, and every frame is drawn into an off-screen
    # W x H frame that is scaled into the window, letterboxed.
    _present = [None]

    def frame_begin():
        sw, sh = get_screen_width(), get_screen_height()
        if (sw, sh) == (W, H) or sw <= 0 or sh <= 0:
            begin_drawing(); return False
        if _present[0] is None:
            _present[0] = load_render_texture(W, H)
            set_texture_filter(_present[0].texture, TEXTURE_FILTER_BILINEAR)
        begin_texture_mode(_present[0]); return True

    def frame_end(scaled):
        if scaled:
            end_texture_mode()
            sw, sh = get_screen_width(), get_screen_height()
            k = min(sw / W, sh / H); dw, dh = W * k, H * k
            begin_drawing(); clear_background(BLACK)
            draw_texture_pro(_present[0].texture, Rectangle(0, 0, float(W), float(-H)),
                             Rectangle((sw - dw) / 2, (sh - dh) / 2, dw, dh), Vector2(0, 0), 0, WHITE)
        end_drawing()

    _autofit_st = {"done": False, "t0": get_time()}   # unique name: main() is one scope, never reuse it

    def autofit():
        """Once, ~1.5 s after start: if the window runs past the monitor (desktop
        panel / title bar), maximize it so the WM fits it into the free area.
        Wayland gives no window position (stays 0,0) -> nothing happens there."""
        if _autofit_st["done"] or get_time() - _autofit_st["t0"] < 1.5:
            return
        _autofit_st["done"] = True
        if os.environ.get("WDGO_NO_AUTOFIT") or is_window_fullscreen():
            return
        try:
            mon = get_current_monitor()
            pos = get_window_position()
            if pos.y + H > get_monitor_height(mon) or pos.x + W > get_monitor_width(mon):
                maximize_window()
        except Exception:
            pass
    hide_cursor()            # keyboard-driven game; no mouse pointer on screen
    set_exit_key(KEY_NULL)   # ESC must not auto-close the window; we show a Y/N modal
    # NOTE: fullscreen is left to the compositor (labwc) — see the main loop. In-game
    # borderless sizes wrong on the rotated DSI panel (720x720 instead of 1280x720).

    # ---- animated pre-splash + threaded backend load --------------------------
    # A cold launch spends ~4-5s importing the backend managers and probing
    # serial/GPS/loot (connect() alone sleeps ~6s waiting for the XIAO over the USB
    # rail) BEFORE the real boot splash can render — the window would sit blank.
    # The backend is pure logic (no raylib, no signal handlers), so run its heavy
    # import + Backend() + connect() on a worker thread and animate a light loader
    # here on the GL thread meanwhile: the gorilla badge, a pulsing glow and a big
    # "INITIALIZING" with cycling dots. Deliberately simpler than the real splash
    # (no scramble, no progress bar, no system check) so the two never clash. Bonus:
    # the serial/USB wait now overlaps the loader instead of adding to it.
    _pcx = W // 2
    _ply = H // 2 - 70                           # logo centre (room for the label below)
    import threading
    _ld = {"bk": None, "connected": False, "err": None, "done": False}
    def _bootload():
        try:
            import backend as _be
            _b = _be.Backend(); _ld["bk"] = _b
            _b.connect(); _ld["connected"] = True
        except Exception as _e:
            _ld["err"] = _e
        finally:
            _ld["done"] = True
    _bt = threading.Thread(target=_bootload, name="bootload", daemon=True); _bt.start()

    # Extended glyph coverage baked into every font. pyray marshals an `int *`
    # argument, so the Python list becomes an ffi int[] cast to int* (passing the
    # array directly makes the wrapper take its address -> wrong type). _cp_buf is
    # kept referenced so it outlives every load_font_ex call below (a GC'd buffer
    # bakes 0 glyphs and silently falls back to ASCII).
    _cp_buf = _rl_raw.ffi.new("int[]", _FONT_CP_LIST)
    _cp_ptr = _rl_raw.ffi.cast("int *", _cp_buf)
    _cp_n = len(_FONT_CP_LIST)

    _plogo = None
    _plp = os.path.join(A, "boot", "logo.png")
    if os.path.isfile(_plp):
        _plogo = load_texture(_plp); set_texture_filter(_plogo, TEXTURE_FILTER_BILINEAR)
    _pfp = os.path.join(A, "ChakraPetch-Bold.ttf")
    _pf = load_font_ex(_pfp, 46, _cp_ptr, _cp_n) if os.path.isfile(_pfp) else get_font_default()
    set_texture_filter(_pf.texture, TEXTURE_FILTER_BILINEAR)
    _plw = measure_text_ex(_pf, "INITIALIZING...", 46, 3).x   # widest form -> stable left edge
    _pf0 = 0
    while (not _ld["done"] or _pf0 < 40) and not window_should_close():
        _st = get_time()
        _pulse = 0.5 + 0.5 * math.sin(_st * 2.2)
        _ez = min(1.0, _pf0 / 22.0); _ez = 1 - (1 - _ez) ** 3   # gentle scale-in
        _pd = int(320 * (0.90 + 0.10 * _ez))
        _dots = "." * (1 + (_pf0 // 12) % 3)                    # . .. ... cycling
        _scaled = frame_begin()
        clear_background(C(0, 0, 0, 255))
        draw_rectangle_gradient_v(0, 0, W, H, C(10, 17, 25, 255), C(4, 7, 11, 255))
        begin_blend_mode(BLEND_ADDITIVE)                       # soft cyan/magenta glow
        draw_circle(_pcx, _ply, _pd * 0.60, C(53, 230, 255, int(16 + 26 * _pulse)))
        draw_circle(_pcx, _ply, _pd * 0.50, C(255, 61, 240, int(10 + 16 * _pulse)))
        end_blend_mode()
        if _plogo:
            draw_texture_pro(_plogo, Rectangle(0, 0, _plogo.width, _plogo.height),
                             Rectangle(_pcx - _pd / 2, _ply - _pd / 2, _pd, _pd),
                             Vector2(0, 0), 0.0, C(255, 255, 255, 255))
        draw_ring(Vector2(_pcx, _ply), _pd / 2 + 3, _pd / 2 + 5, 0, 360, 72,
                  C(53, 230, 255, int(120 + 60 * _pulse)))
        draw_text_ex(_pf, "INITIALIZING" + _dots,
                     Vector2(_pcx - _plw / 2, _ply + _pd / 2 + 12), 46, 3, C(234, 255, 251, 255))
        frame_end(_scaled)
        _pf0 += 1
    if _plogo is not None: unload_texture(_plogo)
    if os.path.isfile(_pfp): unload_font(_pf)

    # if the loader loop was cut short (window closed mid-boot), wait for the worker
    # to finish so we never build a second Backend() racing it on the serial/USB rail.
    if not _ld["done"]:
        _bt.join(timeout=30)
    # collect the backend the worker built (fall back to a synchronous build if the
    # thread errored before finishing), then make sure it's connected.
    bk = _ld["bk"]
    if bk is None:
        import backend as be
        bk = be.Backend()
    # ---- WMP offline vector maps (<game>/maps/wmp/<pack>/). Packs and their block
    #      indexes open in a background thread; GL is set up lazily on the first map
    #      frame (render thread). Unique _wmp_* names: main() is one scope.
    _wmp_state = {"map": None, "err": ""}

    def _wmp_boot():
        if os.environ.get("WDGO_NO_WMP"):               # perf baseline: the game without the map reader
            _wmp_state["err"] = "disabled (WDGO_NO_WMP)"; return
        try:
            import pyray as _wmp_rl
            from watchdogs.wmp_map import WmpMap
            _wmp_obj = WmpMap(os.environ.get("WDGO_APP_DIR") or _ROOT, _wmp_rl)
            if _wmp_obj.ok:
                _wmp_state["map"] = _wmp_obj
            else:
                _wmp_state["err"] = "no map pack installed"
        except Exception as _wmp_ex:
            _wmp_state["err"] = "%s: %s" % (type(_wmp_ex).__name__, _wmp_ex)
    threading.Thread(target=_wmp_boot, name="wmp-boot", daemon=True).start()
    if not _ld["connected"]:
        try: bk.connect()
        except Exception: pass

    def font(name, size):
        p = os.path.join(A, name)
        f = load_font_ex(p, size, _cp_ptr, _cp_n) if os.path.isfile(p) else get_font_default()
        set_texture_filter(f.texture, TEXTURE_FILTER_BILINEAR)
        return f
    disp = font("ChakraPetch-SemiBold.ttf", 48); dispB = font("ChakraPetch-Bold.ttf", 48)
    mono = font("JetBrainsMono-Regular.ttf", 44); monoB = font("JetBrainsMono-Bold.ttf", 44)

    char = None
    cp = os.path.join(A, "hacker.png")
    if os.path.isfile(cp):
        char = load_texture(cp); set_texture_filter(char, TEXTURE_FILTER_BILINEAR)

    # player avatar for the map center (WDGWars operator) — replaces the skull
    player_tex = None
    pp = os.path.join(A, "map", "player.png")
    if os.path.isfile(pp):
        player_tex = load_texture(pp); set_texture_filter(player_tex, TEXTURE_FILTER_BILINEAR)

    # CRISIS menu is conditional: show only the offline services actually present
    # on this system (Kiwix / Offline Nav / Organic Maps). If none are found, the
    # whole CRISIS tab is hidden. Done once at startup -> zero per-frame cost.
    _crisis_avail = _detect_crisis()
    if _crisis_avail is not None:
        _CK = {"_srv_wiki": "wiki", "_srv_ctos": "ctos", "_srv_nav": "nav"}
        for _cat in list(TABS):
            if _cat[0] != "CRISIS":
                continue
            _items = _cat[2]
            if not any(_CK.get(it[2]) in _crisis_avail for it in _items):
                TABS.remove(_cat)          # nothing present -> drop CRISIS entirely
            else:                          # keep present services + non-service rows (Status)
                _items[:] = [it for it in _items
                             if it[2] not in _CK or _CK[it[2]] in _crisis_avail]
            break

    # ---- EXTRAS: discover user mini-apps and synthesise the EXTRAS tab ----
    # Scan reads manifests only (no extra code imported); the tab is appended
    # like CRISIS, only when >=1 extra is present. See wdgo_extras / docs.
    _extras = wdgo_extras.scan()
    # Always show EXTRAS (even empty) so the live [Rescan] is always reachable —
    # adding an extra never requires restarting the game.
    TABS.append(("EXTRAS", PURPLE, wdgo_extras.extras_tab_items(_extras)))
    MENU_DESC["Hub"] = "Browse and install reviewed extras (signed, checksum-verified, always sandboxed)."
    for _m in _extras:
        _d = ("DISABLED: " + _m.error) if _m.error else (_m.description or _m.about[:90])
        if _m.update_note:
            _d = "(%s) %s" % (_m.update_note, _d)
        MENU_DESC[_m.name[:18]] = _d

    # animated gorilla mascot, one looping clip per tab — keyed BY CATEGORY NAME
    # (assets/characters/<name>/) so CRISIS/EXTRAS (and any future tab) get their own
    # clip instead of falling back to SYSTEM. A tab with no folder shows the static char.
    GNAMES = ["scan", "sniff", "attack", "addons", "system", "extras", "crisis"]
    gchar_by_name = {}  # "<tabname>" -> [frame_texture, ...]
    for gn in GNAMES:
        folder = os.path.join(A, "characters", gn)
        frames = []
        if os.path.isdir(folder):
            for fn in sorted(os.listdir(folder)):
                if fn.lower().endswith(".png"):
                    tx = load_texture(os.path.join(folder, fn))
                    set_texture_filter(tx, TEXTURE_FILTER_BILINEAR)
                    frames.append(tx)
        if frames:
            gchar_by_name[gn] = frames
    GFPS = 5.0  # gorilla animation playback rate (slower = calmer loop)

    target = load_render_texture(W, H)
    set_texture_filter(target.texture, TEXTURE_FILTER_BILINEAR)

    tab, sel, field, menu_open, msel = 2, 0, False, False, -1
    _pace_st = {"key": time.monotonic(), "frame": time.monotonic()}
    map_view = 0                # [G] cycles: 0 = map, 1 = radar scope (map off), 2 = clean
    if os.environ.get("WDGO_VIEW") in ("1", "2"):   # test hook: start in radar / clean view
        map_view = int(os.environ["WDGO_VIEW"]); field = True
    if os.environ.get("WDGO_MENU"): menu_open = True
    if os.environ.get("WDGO_TAB"): tab = int(os.environ["WDGO_TAB"]) % len(TABS)
    scanning = bool(os.environ.get("WDGO_SCAN"))
    confirm_quit = bool(os.environ.get("WDGO_QUIT"))
    quit_modules = []           # active modules (GPS/LoRa/SDR) shown on the quit prompt
    quit_can_restore = False    # True when current rails differ from the launch snapshot
    quit_mode = "off"           # how to exit: 'off' | 'leave' | 'restore'
    confirm_restore = False     # Y/N guard before overwriting data on restore
    confirm_del = None          # session name pending delete in LOOT DB (Y/N), or None
    _del_size_name = None       # cache: session whose on-disk size was measured for the dialog
    _del_size_val = 0
    dep_prompt = None           # (item, module_key, module_label, addon_name) when an addon needs a module OFF
    pending_restart = False     # OTA/restore asked to relaunch — deferred until no flash is running
    next_glitch, glitch_until = 2.0, 0.0
    frame = 0
    worms = [{"x": 0.0, "y": 0.0, "dir": (1, 0), "seg": 0.0, "trail": [], "life": 0, "init": False} for _ in MARKERS]

    # ---- real backend (ESP32 serial + GPS + loot DB import) ----
    # NOTE: `bk` was built + connected on a worker thread during the animated
    # pre-splash above (overlapping the ~6s serial/USB wait). Nothing to do here.

    # ---- notification sounds (bundled in wdgong_ui/assets/sounds, respect Mute Sounds) ----
    sounds = {}
    try:
        init_audio_device()
        _sdir = os.path.join(A, "sounds")
        for _k, _f in (("mesh", "meshcore_notify.wav"), ("emergency", "warning.wav"),
                       ("fire", "fire.wav"), ("police", "police.wav"), ("ems", "ambulance.wav"),
                       ("pip", "keyhunt_pip.wav")):
            _p = os.path.join(_sdir, _f)
            if os.path.isfile(_p):
                sounds[_k] = load_sound(_p)
    except Exception:
        sounds = {}

    running_keys = set()     # state_keys currently toggled on
    input_mode = None        # pending target-input dialog: "bssid_ch" | "mac" | "fleetkey"
    fleet_import_msg = ("", True)   # last fleet-key import result shown in its dialog
    input_item = None        # the (hk,label,cmd,skey,inp) awaiting input
    input_buf = ""
    # Evil Twin / Evil Portal pickers
    et_screen = None         # None | "net" | "portal"
    et_mode = "twin"         # "twin" | "portal"
    et_sel = 0               # cursor in network picker
    et_selected = set()      # multi-selected network rows
    portal_sel = 0           # cursor in portal picker
    portal_list = []         # [(name, html|None), ...]
    et_pending = False       # waiting for a scan to open the net picker
    scan_ready = False       # a scan finished while a radio screen was up: show it after ESC
    # messenger screens (MeshCore / WDGWars chat)
    msg_screen = None        # None | "meshcore" | "wdgwars"
    msg_buf = ""             # compose input
    msg_scroll = 0           # chat scroll offset (lines from bottom)
    msg_sel = None           # #general only: selected wd_log entry index (None = live tail)
    msg_reply_entry = None   # #general: snapshot of the replied-to entry (None = plain send)
    _chat_wrap = {"key": None, "rows": []}   # cached wrapped chat rows (rebuilt only when the log/width changes, not every frame)
    loot_screen = False      # LOOT DATABASE stats screen
    loot_log_scroll = 0      # scroll offset in the session-log journal
    loot_log_sel = 0         # selected session row in the journal
    loot_detail = None       # drilled-in session dict (None = journal list)
    loot_detail_files = []   # cached file list of the drilled-in session
    loot_detail_scroll = 0   # file-list scroll in the drill-in view
    loot_detail_sel = 0      # selected file in the drill-in view
    loot_adsb = None         # ADS-B tracks of the drilled-in session (adsb_tracks.load) or None
    loot_adsb_sel = -1       # highlighted aircraft (-1 = all equal)
    loot_adsb_cov = True     # show the receiver coverage outline
    loot_adsb_msg = ""       # last action (KML saved ...)
    loot_adsb_busy = False   # background ADS-B load/export in flight (off the UI loop)
    _adsb_job = {}           # worker handoff: {"kind","name","data","done"}
    loot_preview = None      # opened file preview dict (None = file list)
    loot_preview_scroll = 0  # scroll in the file preview
    loot_log_refresh_t = 0.0 # last journal auto-refresh time
    prox_screen = False      # WDGWARS proximity radar screen
    uvk5_screen = False      # UV-K5 (WDGWARS radio) companion screen - RX only
    uvk5_tab = 0             # 0 VFO, 1 SKANER, 2 STACJE, 3 WIADOMOSCI
    uvk5_sel = 0             # wybrana stacja (zakladka STACJE)
    uvk5_msg_scroll = 0      # scroll feedu wiadomosci
    uvk5_msg_count = 0       # ilu wiadomosci widziano (by nowy pakiet nie przewijal czytanego)
    uvk5_vfo_mhz = 144.800   # VFO: zadana czestotliwosc RX
    uvk5_vfo_mod = "fm"      # VFO: modulacja fm/am/usb/lsb
    uvk5_vfo_bw = "narrow"   # VFO: pasmo narrow/wide
    uvk5_step_khz = 12.5     # VFO: krok strojenia strzalkami
    uvk5_edit = False        # VFO: tryb edycji cyfr czestotliwosci
    uvk5_edit_digit = 0      # VFO: indeks zaznaczonej cyfry (0..7, kropka pomijana)
    uvk5_edit_hz = 0         # VFO: robocza kopia czestotliwosci w Hz (bez dryfu float)
    uvk5_preset_focus = False  # VFO: fokus na liscie presetow
    uvk5_preset_sel = 0      # VFO: zaznaczony preset
    uvk5_scan_cursor = -1    # SKANER: kursor punktu (-1 = sledz pik)
    uvk5_peak_dbm = None     # S-meter: trzymany szczyt sygnalu
    uvk5_peak_t = 0.0        # S-meter: czas ostatniej aktualizacji szczytu
    uvk5_scan_seq = -1       # SKANER: ostatni seq sweepu (wykrycie swiezego pomiaru)
    uvk5_scan_seq_t = 0.0    # SKANER: czas ostatniego nowego sweepu
    uvk5_last_key_t = 0.0    # VFO: czas ostatniego klawisza (idle-adopt freq z radia)
    # --- APRS compose (WIADOMOSCI > [N]): editor nakladany na liste RX. BUDUJE i POKAZUJE
    # ramke (aprsmod.build_frame/frame_status) — ZERO nadawania, przycisk WYSLIJ zablokowany. ---
    uvk5_compose = False     # edytor APRS otwarty (nakladka na obszar tresci y128-644)
    uvk5_c_type = "message"  # typ ramki: message / bulletin / status
    uvk5_c_mycall = ""       # nadawca MYCALL+SSID (pusty -> podglad pokazuje [MYCALL])
    uvk5_c_dest = ""         # odbiorca (tylko message)
    uvk5_c_bulletin = "0"    # numer biuletynu 0-9 (tylko bulletin)
    uvk5_c_text_msg = ""     # tresc osobno na typ, by przelaczanie nie gubilo tekstu
    uvk5_c_text_bln = ""
    uvk5_c_text_sts = ""
    uvk5_c_field = 0         # fokus: 0=Typ 1=Nadawca 2=Adres 3=Tresc
    uvk5_c_cursor = 0        # pozycja kursora w aktywnym polu tekstowym
    uvk5_c_err = ""          # krotki komunikat bledu przy etykiecie aktywnego pola
    uvk5_c_err_t = 0.0       # czas pokazania bledu (zanik po ~1.5s)
    uvk5_c_started = False   # czy istnieje szkic ([N] = "Resume draft" vs "Nowa")
    cluster_screen = False   # Cluster-core (node fleet) screen
    fleet_sel = 0            # selected row in the fleet health table (for manual channel pins)
    cluster_overlay = None   # fleet-screen modal: None | "release" | "export" (QR of the fleet key)
    cluster_release_mac = ""  # MAC captured when the Release prompt opened (release only THIS one)
    mitm_ifaces_sig = None    # last-seen MITM interface list; a change forces re-confirm of the pick
    adsb_trails = {}         # icao -> recent [(lat,lon)] breadcrumb trail for the ADS-B radar
    pair_screen = False      # WDGWars device-pairing screen
    scan_modal = None        # scan-results modal: None | "wifi" | "ble" | "airtag"
    scan_modal_scroll = 0    # scroll offset in the scan-results modal
    pending_scan = None      # scan type launched from SCAN tab, awaiting completion
    pending_scan_t = 0.0     # when that scan was launched (safety-net timer)
    zoom = 1.0               # map zoom factor
    map_pan = [0.0, 0.0]     # D-pad pan offset (dlat, dlon) added to your position; 0 recenters
    _tray_rect = [None]      # last-frame service-tray bbox (x,y,w,h) so edge pointers can dodge it
    _last_coslat = 1.0       # last frame's cos(lat), so pan speed matches E-W on screen
    ZOOM_LABELS = [(0.6, "REGION"), (0.85, "CITY"), (1.0, "DISTRICT"),
                   (1.4, "STREET"), (1.9, "BLOCK"), (2.5, "CLOSE")]
    cluster_sel = -1         # selected cluster on the map (-1 = none / nav off)
    cluster_sel_key = None   # cell-key of the selected cluster (survives GPS drift/rebuild)
    cluster_drill = False    # drill-down popup (individual nodes of a cluster) open
    cluster_scroll = 0       # scroll offset inside the drill-down popup
    clusters = []            # current geographic clusters (recomputed on zoom/move)
    cl_cache_key = None      # (zoom, center) the clusters were built for
    cl_cache_t = 0.0
    _cl_idx = {"n": 0, "levels": None, "lvl": 0, "cref": None}   # incremental geo HEX index (honeycomb LOD bins)
    _cl_view = {"tiles": False}   # AUTO render mode: translucent tiles (dense) vs balloons (sparse)
    markers_on = load_ui_prefs().get("markers_on", True)   # [M] loot-balloon layer AUTO/OFF
    if not isinstance(markers_on, bool):
        markers_on = True
    _lc = {"n": -1, "valid": [], "med": None}   # loot filter cache: loot only grows, so key on length
    # The world map is WMP vector packs on plain black (no raster basemap).
    wl_screen = False        # whitelist editor
    radio_screen = False     # radio matrix (ESP32 vs host WiFi card)
    radio_sel = 0
    mon_screen = False       # multi-card monitor test screen (pick cards, run the test)
    mon_cards = []           # cached monitor-capable card inventory (radio_detect.monitor_cards)
    mon_band = chplan.BAND_BOTH  # which band the plan covers ("2.4"/"5"/"both")
    mon_dwell = chplan.DEFAULT_DWELL_MS  # dwell time per channel in ms
    mon_scroll = 0           # first card row shown (more cards than fit on screen)
    mon_iw = True            # the `iw` tool is present (read at open / [R])
    mon_sel = 0              # selection cursor over mon_cards (scroll follows it)
    mon_inv_ver = -1         # version of the background inventory shown in mon_cards
    mon_pick = set()         # chosen (phy, mac) cards to put in monitor mode
    mon_pin_mode = {}        # phy -> pin band mode "2.4"/"5" ([P] cycles); absent = "auto"
    mon_confirm = None       # pending Y/N confirm: ("start", None) | ("driver", (port, id))
    mon_msg = ""             # transient hint/warning line shown on the screen
    mon_msg_t = 0.0          # when mon_msg was set (fades after mon_msg_dur seconds)
    mon_msg_col = WARN       # colour of the transient line (WARN / SUCCESS)
    mon_msg_dur = 4.0        # how long the transient line stays (driver results last longer)
    mon_drv_seq = -1         # last driver-load result seq shown (from monitor_driver_result)
    mon_was_active = False   # test was active last frame (refresh the list on active -> idle)
    mon_pin_key = {}         # phy -> full card identity when its pin was set (follows a re-plug)
    mon_pin_parked = {}      # identity -> pin of a card that is not plugged in right now
    mon_pick_bound = set()   # picks made while a twin shared the card's identity: bound to that plug
    mon_prepick = False      # pre-pick the preferred card once the first fresh card list arrives
    mon_sw_active = False     # a card-switch was in progress last frame (show its result once)
    wl_sel = 0               # selected whitelist entry
    wl_scan = False          # scan-&-select sub-mode
    wl_scan_sel = 0
    flash_screen = False     # ESP32 firmware flash board picker
    flash_sel = 0
    data_screen = False      # captured credentials viewer (Evil Twin + WPA-sec)
    maps_screen = False      # offline-maps (WMP pack) download / manager screen
    maps_sel = 0             # selected row in the pack list
    maps_scroll = 0
    maps_rows = []           # merged rows: [{id,name,release,status,bytes,...}]
    maps_info = {}           # catalog source/signed/err
    maps_free = 0            # free disk bytes
    maps_dl = {}             # id -> wmp_download.Download (active downloads)
    maps_msg = ("", True)    # (text, ok) status line
    maps_confirm = None      # pending delete confirm: a pack dir name or None
    # `snap` is a single immutable {packs, info} generation (swapped atomically, so
    # maps_refresh never reads packs from one fetch with info from another).
    # `live` holds the last LIVE pack list, kept separately from the per-try status,
    # so repeated transient errors never erase a once-good catalogue.
    maps_cat = {"snap": {"packs": [], "info": {"source": "placeholder", "err": "not loaded"}},
                "live": None, "pending": False}
    _maps_snap_seen = None   # the snap generation maps_refresh last merged

    def _maps_catalog_fetch():
        """Fetch the catalogue off the game thread (network can be slow/unset)."""
        import watchdogs.wmp_download as _wd
        try:
            packs, info = _wd.catalog(timeout=6.0)
        except Exception as _e:
            packs, info = [], {"source": "placeholder", "err": str(_e)[:60]}
        if info.get("source") == "live":
            maps_cat["live"] = packs                  # remember the last good live list
        shown = maps_cat["live"] if maps_cat["live"] is not None else packs
        maps_cat["snap"] = {"packs": shown, "info": info}   # single atomic swap
        maps_cat["pending"] = False

    def maps_fetch_catalog():
        if maps_cat["pending"]:
            return
        maps_cat["pending"] = True
        threading.Thread(target=_maps_catalog_fetch, name="wmp-catalog", daemon=True).start()

    def maps_refresh():
        """Rebuild the pack list = last-fetched catalogue merged with installed (a
        cheap disk scan). The catalogue itself is fetched in the background."""
        nonlocal maps_rows, maps_info, maps_free, maps_sel, _maps_snap_seen
        import watchdogs.wmp_download as _wd
        app = os.environ.get("WDGO_APP_DIR") or _ROOT
        inst = {p["dirname"]: p for p in _wd.installed(app)}   # keyed by on-disk folder
        inst_by_id = {}
        for p in inst.values():
            inst_by_id.setdefault(p["id"], p)
        snap = maps_cat["snap"]                        # one generation: packs + info together
        _maps_snap_seen = snap
        maps_info = snap["info"]
        maps_free = _wd.disk_free(app)
        rows = []
        used = set()
        for c in snap["packs"]:
            pid = c["id"]; i = inst_by_id.get(pid)
            if i: used.add(i["dirname"])
            dl = maps_dl.get(pid)
            if dl and dl.alive():
                status = "downloading"
            elif i and i.get("complete"):
                status = "installed"
            elif i:
                status = "partial"
            elif c.get("base_url"):
                status = "available"
            else:
                status = "soon"          # listed but no download URL yet
            rows.append({"id": pid, "dirname": (i or {}).get("dirname"), "name": c["name"],
                         "release": (i or {}).get("release", "") or c.get("release", ""),
                         "status": status,
                         "bytes": (i or {}).get("bytes", 0),
                         "size": c.get("total_bytes", 0) or (i or {}).get("bytes", 0),
                         "base_url": c.get("base_url", ""), "entry": c})
        for dn, i in inst.items():        # installed but not in the catalogue (hand-copied)
            if dn in used:
                continue
            rows.append({"id": i["id"], "dirname": dn, "name": i["name"], "release": i["release"],
                         "status": "installed" if i.get("complete") else "partial",
                         "bytes": i["bytes"], "size": i["bytes"], "base_url": "", "entry": None})
        maps_rows = rows
        if maps_sel >= len(rows):         # list shrank -> keep the selection valid
            maps_sel = max(0, len(rows) - 1)
    data_scroll = 0
    data_tab = 0             # 0 = Evil Twin / portal, 1 = WPA-sec cracked WiFi
    mc_region_screen = False  # MeshCore region picker
    mc_region_sel = 0
    mc_contacts_panel = False # mesh nodes/contacts side panel (in messenger, [H])
    mesh_screen = False       # LoRa Mesh picker (stack -> region/band -> preset -> name)
    mesh_sel = 0              # selected row in the LoRa Mesh picker
    mesh_pick = ""            # stack being configured ("meshcore" | "meshtastic")
    mesh_name_edit = False    # editing the Meshtastic owner name in the picker
    mesh_name_buf = ""        # owner-name edit buffer
    # companion screens
    comp_screen = None        # None | flipper | subghz | mitm | watch | gameupd | extra
    active_extra = None       # running EXTRA (wdgo_extras.ExtraHost) or None
    _extra_origin = [0, 0]    # viewport origin fed to the active extra's draw calls
    _extra_view = [0, 0]      # viewport (w, h) the extra draws into
    comp_sel = 0
    comp_scroll = 0
    watch_pin = ""            # PipBoy PIN entry buffer
    air_tab = 0               # Device Watch: 0 nearby, 1 alerts, 2 log
    air_addr = None           # the device whose card is open
    air_hunt = False          # fox hunt for it
    air_wipe = False          # Y/N: empty the log?
    air_pop_live = []         # Device Watch find pop-ups currently on screen
    air_rows = []             # rows of the open tab
    air_rows_t = 0.0          # when ALERTS / LOG were read from the disk
    air_beep_t = 0.0
    hack_prog = 0.0           # SPACE-to-hack progress 0..1
    hacked = set()            # labels of pwned nodes
    if os.environ.get("WDGO_ET"):            # test hook: open a picker directly
        et_screen = os.environ["WDGO_ET"]
        if et_screen == "portal": portal_list = bk.get_portals()
    if os.environ.get("WDGO_LOOT"):          # test hook: open loot/stats screen
        loot_screen = True
    if os.environ.get("WDGO_PROX"):          # test hook: open proximity radar
        prox_screen = True
    if os.environ.get("WDGO_UVK5"):          # test hook: open UV-K5 radio screen (value = initial tab, new order 0=VFO..3=WIADOMOSCI)
        bk._mgr("uvk5"); bk.host_action("_uvk5", None); uvk5_screen = True
        try: uvk5_tab = max(0, min(3, int(os.environ["WDGO_UVK5"])))
        except Exception: uvk5_tab = 0
        _um0 = bk.uvk5()
        if _um0:
            if uvk5_tab == 0:   _um0.request_vfo(uvk5_vfo_mhz, uvk5_vfo_mod, uvk5_vfo_bw)
            elif uvk5_tab == 1: _um0.request_scan(144.0, 0.025, 64)
            else:               _um0.request_aprs(True)
        if os.environ.get("WDGO_UVK5_COMPOSE") and uvk5_tab == 3:  # test hook: open APRS compose form
            uvk5_compose = True; uvk5_c_started = True
    if os.environ.get("WDGO_CLUSTER"):       # test hook: select first cluster
        cluster_sel = 0
    if os.environ.get("WDGO_CLUSTER_SIM"):   # demo/test hook: open fleet screen + sim
        bk.start_cluster(); cluster_screen = True
    elif os.environ.get("WDGO_CLUSTER_BRIDGE_AUTO"):  # real bridge: start the fleet on launch
        bk.start_cluster(); cluster_screen = True
    if not os.environ.get("WDGO_NO_MESH_RESUME"):   # auto-listen: resume last configured LoRa stack
        bk.auto_resume_mesh()
    if os.environ.get("WDGO_WL"):            # test hook: whitelist editor
        wl_screen = True; wl_scan = (os.environ["WDGO_WL"] == "scan")
    if os.environ.get("WDGO_FLASH"):         # test hook: flash board picker
        flash_screen = True
    if os.environ.get("WDGO_REGION"):        # test hook: MeshCore region picker
        mc_region_screen = True
    if os.environ.get("WDGO_COMP"):          # test hook: companion screen
        comp_screen = os.environ["WDGO_COMP"]
    if os.environ.get("WDGO_DATA"):          # test hook: captured data viewer
        data_screen = True
        bk.captures.extend(["Email: demo@example.invalid | Password: hunter2",
                            "User: admin | Password: r00t",
                            "email: test@example.invalid | password: qwerty123"])
    if os.environ.get("WDGO_MSG"):           # test hook: open messenger w/ demo msgs
        msg_screen = os.environ["WDGO_MSG"]
        demo = [("sys", "connecting to #general...", "sys"), ("in", "node_a: siema z terenu", "in"),
                ("out", "uConsole: elo, mam fix GPS", "out"), ("in", "[DM] node_b: widzisz mnie?", "dm"),
                ("in", "node_a: 5 nodeow w zasiegu", "in")]
        (bk.mc_log if msg_screen == "meshcore" else bk.wd_log).extend(demo)

    def new_worms(n):
        return [{"x": 0.0, "y": 0.0, "dir": (1, 0), "seg": 0.0, "trail": [], "life": 0, "init": False} for _ in range(n)]

    def live_markers():
        """Build map markers from real scanned WiFi + BLE; None -> demo."""
        nets = bk.networks(); bles = bk.ble_devices
        if not nets and not bles:
            return None
        out = []
        for i, n in enumerate(nets[:12]):
            h = sum(ord(c) for c in (n.bssid or n.ssid or str(i)))
            ang = (h * 47 + i * 23) % 360
            try:
                rssi = int(str(n.rssi).replace("dBm", "").strip())
            except (ValueError, AttributeError):
                rssi = -75
            strength = max(0.0, min(1.0, (rssi + 90) / 50.0))
            rr = int(258 - strength * 188)
            auth = (n.auth or "")
            col = MAGENTA if "WPA3" in auth or "SAE" in auth else (PURPLE if "WPA2" in auth else TEAL)
            info = "%s  %sdBm  ch%s" % (auth or "open", n.rssi or "?", n.channel or "?")
            out.append((ang, rr, col, "WiFi", n.ssid or "<hidden>", info))
        for j, (mac, rssi_s, name, tag) in enumerate(bles[:8]):
            h = sum(ord(c) for c in (mac or str(j)))
            ang = (h * 59 + j * 31) % 360
            try: rssi = int(str(rssi_s).strip())
            except (ValueError, AttributeError): rssi = -78
            strength = max(0.0, min(1.0, (rssi + 90) / 50.0))
            rr = int(258 - strength * 188)
            col = WARN if tag else MAGENTA
            lab = (name or mac[-8:]) + (" [%s]" % tag if tag else "")
            out.append((ang, rr, col, "BLE", lab, "%s  %sdBm" % (mac, rssi_s)))
        return out

    def dispatch(item):
        """Run a menu item like the OG _execute_item: toggle/stop/send."""
        nonlocal scanning, input_mode, input_item, fleet_import_msg, pending_scan
        nonlocal et_screen, et_mode, et_sel, et_selected, portal_sel, portal_list, et_pending
        nonlocal msg_screen, msg_buf, msg_scroll, msg_sel, msg_reply_entry, prox_screen, wl_screen, wl_sel, wl_scan
        nonlocal uvk5_screen, uvk5_tab, uvk5_sel, uvk5_msg_scroll
        nonlocal uvk5_edit, uvk5_preset_focus, uvk5_scan_cursor
        nonlocal radio_screen, radio_sel
        nonlocal mon_screen, mon_cards, mon_band, mon_dwell, mon_scroll, mon_iw
        nonlocal mon_sel, mon_confirm, mon_msg, mon_prepick
        nonlocal flash_screen, flash_sel, mc_region_screen, mc_region_sel
        nonlocal comp_screen, comp_sel, comp_scroll, cluster_screen, pair_screen
        nonlocal air_tab, air_addr, air_hunt, air_wipe, air_rows, air_rows_t
        nonlocal active_extra, _extras, sel
        nonlocal loot_screen, loot_detail, loot_preview, loot_log_sel, data_screen
        nonlocal mesh_screen, mesh_sel, mesh_pick, fleet_sel
        nonlocal maps_screen, maps_sel, maps_scroll
        hk, label, cmd, skey, inp = item
        # During a flash, refuse any command that changes board power or resets it —
        # cutting USB power or rebooting mid-write bricks the run.
        if bk.flash_busy() and cmd in ("_toggle_usb", "_toggle_gps", "_toggle_lora",
                                       "_toggle_sdr", "_reboot_esp32", "restart"):
            bk.set_status("flashing ESP32 - power/reset locked until it finishes")
            return True
        # Text size = cycle NORMAL -> LARGE -> XL (saved); WDGO_UISCALE overrides + locks
        if cmd == "_text_size":
            # like the GPS/LoRa toggles: returns falsy so the SYSTEM menu stays open,
            # and the new size is visible live in the open menu as you cycle it.
            if _scale_locked:
                bk.set_status("Text size %s (set by WDGO_UISCALE=%s) - unset it to change here"
                              % (_scale_name[0], _env_scale_raw))
                return
            names = [n for n, _ in TEXT_SIZES]
            i = names.index(_scale_name[0]) if _scale_name[0] in names else 0
            nn = names[(i + 1) % len(names)]
            _scale_name[0] = nn
            _scale_box[0] = _TEXT_SIZE_MAP[nn]
            save_text_size(nn)
            bk.set_status("Text size: %s (%.2fx) - saved" % (nn, _scale_box[0]))
            return
        # LoRa Mesh = unified picker (MeshCore/Meshtastic -> region/band -> preset -> chat)
        if cmd == "_lora_mesh":
            # If a stack is already running in the background, jump straight to the
            # live chat; otherwise open the config picker to start one.
            if bk.mesh_running():
                msg_screen = "mesh"; msg_buf = ""; msg_scroll = 0; msg_sel = None; msg_reply_entry = None
            else:
                mesh_screen = True; mesh_sel = 0
                mesh_pick = bk.mesh_stack() or "meshcore"
            return True
        # Session Data manager = the LOOT DATABASE screen (browse / preview / delete)
        if cmd == "_session_data":
            loot_screen = True; loot_detail = None; loot_preview = None
            loot_log_sel = 0; bk.sessions_refresh(); return True
        # Captured Data = the captured-credentials viewer (also [P] on the map)
        if cmd == "_captured_data":
            data_screen = True; return True
        # Offline Maps = download / manage WMP vector-map packs (continents)
        if cmd == "_maps":
            maps_screen = True; maps_sel = 0; maps_scroll = 0
            maps_fetch_catalog(); maps_refresh()
            return True
        # Import Fleet Key = text dialog for a WDGFLEET1 line (uConsole has no camera)
        if cmd == "_fleet_import":
            input_mode = "fleetkey"; input_item = item; fleet_import_msg = ("", True); return True
        # companion screens (Flipper / SubGHz / MITM / Watch / Update Game)
        _COMP = {"_flipper": "flipper", "_subghz": "subghz", "_mitm": "mitm",
                 "_watch_connect": "watch", "_update_game": "gameupd", "_devices": "devices"}
        if cmd in _COMP:
            comp_screen = _COMP[cmd]; comp_sel = 0; comp_scroll = 0
            if comp_screen == "flipper": bk._mgr("flipper"); bk.host_action("_flipper", None)
            elif comp_screen == "subghz": bk._mgr("subghz"); bk.host_action("_subghz", None)
            elif comp_screen == "mitm": bk._mgr("mitm")
            elif comp_screen == "watch": bk.prox_pause(); bk._mgr("watch"); bk.watch_scan()
            elif comp_screen == "gameupd": bk.check_game_update()
            elif comp_screen == "devices": air_tab = 0; air_addr = None; air_hunt = air_wipe = False; air_rows = []; air_rows_t = 0.0
            return True
        # EXTRAS: rescan the folder, or launch a third-party mini-app
        if cmd == "_extra_rescan":
            _extras = wdgo_extras.scan()
            for _i2 in range(len(TABS)):
                if TABS[_i2][0] == "EXTRAS":
                    TABS[_i2] = ("EXTRAS", PURPLE, wdgo_extras.extras_tab_items(_extras))
                    break
            for _m2 in _extras:
                _d2 = ("DISABLED: " + _m2.error) if _m2.error else (_m2.description or _m2.about[:90])
                if _m2.update_note:
                    _d2 = "(%s) %s" % (_m2.update_note, _d2)
                    bk._term("[EXTRAS] %s %s" % (_m2.name, _m2.update_note), "ok")
                MENU_DESC[_m2.name[:18]] = _d2
            sel = 0   # list may have changed length — park the cursor on Rescan
            bk.set_status("extras rescanned (%d found)" % len(_extras))
            return True
        if cmd == "_extra_hub":
            # built-in hub browser, drawn through the same extras viewport
            active_extra = wdgo_extras_hub.HubScreen(_make_extra_bridge(wdgo_extras.ExtraMeta("hub")))
            active_extra.open()
            comp_screen = "extra"; comp_sel = 0; comp_scroll = 0
            return True
        if cmd.startswith("_extra:"):
            _eid = cmd.split(":", 1)[1]
            _meta = next((m for m in _extras if m.id == _eid), None)
            if _meta is None:
                bk.set_status("extra not found"); return True
            if _meta.error:
                bk.set_status("extra disabled: " + _meta.error); return True
            # Sandboxed by default (jailed non-root subprocess + capability broker);
            # only code the user trusts may ever run in-process. See wdgo_extras.make_host.
            # launch() puts a consent card in front of code the user has not approved yet.
            active_extra = wdgo_extras.launch(_meta, _make_extra_bridge(_meta),
                                              os.path.join(wdgo_extras.data_root(), _meta.id))
            active_extra.open()
            comp_screen = "extra"; comp_sel = 0; comp_scroll = 0
            return True
        # MeshCore region picker
        if cmd == "_meshcore_region":
            regs = bk.mc_regions(); mc_region_sel = 0
            for i, (k, _, _) in enumerate(regs):
                if k == bk.mc_region_current(): mc_region_sel = i
            mc_region_screen = True; return True
        # whitelist editor
        if cmd == "_whitelist":
            wl_screen = True; wl_sel = 0; wl_scan = False; return True
        # The radio screens open only over the map: stacked on another screen (fleet,
        # loot, an extra...) that screen would still read B/R/arrows/X beneath them.
        if cmd in ("_radio_matrix", "_multicard_monitor") and (
                comp_screen or cluster_screen or loot_screen or prox_screen or wl_screen
                or mesh_screen or mc_region_screen or scan_modal or pair_screen
                or data_screen or msg_screen or et_screen or flash_screen
                or cluster_drill or radio_screen or mon_screen or uvk5_screen):
            bk.set_status("close the open screen first [ESC], then open %s"
                          % ("Radio" if cmd == "_radio_matrix" else "Multi-Card Monitor"))
            return True
        # radio matrix (which radio serves which WiFi function)
        if cmd == "_radio_matrix":
            bk.radio_detect_refresh(); radio_screen = True; radio_sel = 0; return True
        # multi-card monitor test screen (inventory + plan + run the test)
        if cmd == "_multicard_monitor":
            # the inventory (iw / lsusb / ip) is read in the background; the screen
            # shows the last snapshot and takes the new one when it arrives
            if not bk.monitor_active():
                bk.monitor_refresh()
            bk.monitor_clear_outcome()           # opening the screen clears the last result
            mon_screen = True; mon_scroll = 0; mon_sel = 0
            mon_confirm = None; mon_msg = ""
            if bk.monitor_active():               # reopened while a test runs: target = the running set
                _run_phys = set(bk.monitor_status().get("cards", {}))
                if _run_phys and not mon_pick:    # don't clobber a set the player already edited
                    for c in mon_cards:
                        if c["phy"] in _run_phys:
                            mon_pick.add((c["phy"], c.get("mac", "")))
                            if not _mon_unique_key(c):
                                mon_pick_bound.add((c["phy"], c.get("mac", "")))
            else:                                 # at rest: pre-pick the preferred host card
                mon_prepick = True                # (again after the first fresh read, below)
                if not mon_pick:
                    _pref = bk.monitor_preferred(mon_cards)
                    _pc = next((c for c in mon_cards if c["phy"] == _pref.get("phy")), None) \
                        if _pref.get("phy") else None
                    if _pc is not None and bk.monitor_pick_check(_pc)[0]:
                        mon_pick.add((_pc["phy"], _pc.get("mac", "")))
            return True
        # firmware flash board picker
        if cmd == "_flash_esp32":
            flash_screen = True; flash_sel = 0
            boards = bk.flash_boards()
            for i, (k, _) in enumerate(boards):
                if k == bk.flash_default_board(): flash_sel = i
            return True
        # proximity radar screen
        if cmd == "_prox_view":
            bk.prox_ensure(); prox_screen = True; return True
        if cmd == "_prox_toggle":
            bk.prox_toggle(); return
        # UV-K5 (WDGWARS radio) companion screen - RX only. Default tab = VFO.
        if cmd == "_uvk5":
            bk._mgr("uvk5"); bk.host_action("_uvk5", None)   # only connects now (no mode)
            uvk5_screen = True; uvk5_tab = 0; uvk5_sel = 0; uvk5_msg_scroll = 0
            uvk5_edit = False; uvk5_preset_focus = False; uvk5_scan_cursor = -1
            _um = bk.uvk5()
            if _um:
                _um.request_vfo(uvk5_vfo_mhz, uvk5_vfo_mod, uvk5_vfo_bw)   # VFO mode + live S-meter
            return True
        # messenger screens
        if cmd == "_meshcore":
            bk.host_action("_meshcore", None)       # start LoRa + MeshCore
            msg_screen = "meshcore"; msg_buf = ""; msg_scroll = 0; msg_sel = None; msg_reply_entry = None; return True
        if cmd == "_wdgwars":
            bk.start_wdgwars()
            msg_screen = "wdgwars"; msg_buf = ""; msg_scroll = 0
            msg_sel = None; msg_reply_entry = None; return True
        # WDGWars portal upload — push pending loot sessions (background)
        if cmd == "_wdgwars_sync":
            bk.wdgwars_sync(); bk.set_status("WDGWars Sync"); return True
        # WDGWars device pairing — request a code, poll, save the key
        if cmd == "_wdgwars_pair":
            bk.pair_start(); pair_screen = True; return True
        # STOP ALL
        if cmd == "stop" or skey == "_stop_all":
            bk.stop_attacks(); running_keys.clear(); scanning = False
            pending_scan = None                 # cancel any awaited scan dialog
            bk.set_wardrive(None)
            bk.set_mode("idle"); bk.set_status("stopped all"); return
        # Evil Twin: pick target network(s) -> portal -> serial sequence
        if cmd == "_evil_twin":
            et_mode = "twin"
            if bk.networks():
                et_screen = "net"; et_sel = 0; et_selected = set()
            else:
                bk.set_mode("scan"); bk.send("scan_networks")
                et_pending = True; scanning = True
                bk.set_status("Evil Twin: scanning for targets...")
            return True
        # Evil Portal: standalone rogue AP, portal picker only
        if cmd == "_evil_portal":
            et_mode = "portal"; portal_list = bk.get_portals(); portal_sel = 0
            et_screen = "portal"; bk.set_status("Evil Portal: pick a template")
            return True
        # Firmware serial-wardrive (node streams WiGLE, host tags GPS) — toggle on/off
        if cmd in ("_wardrive_wifi", "_wardrive_bt"):
            if skey in running_keys:
                bk.stop_wardrive_serial(); running_keys.discard(skey); scanning = False
            else:
                bk.start_wardrive_serial("wifi" if cmd == "_wardrive_wifi" else "bt")
                running_keys.add(skey); scanning = True
            return
        # Cluster-core (node fleet): start / re-open / stop the fleet screen.
        # The menu only STARTS or RE-OPENS the fleet: selecting it never stops a
        # running fleet (that was confusing). Escape hides the screen while the
        # fleet keeps collecting; stopping is explicit — [X] on the fleet screen,
        # STOP ALL (S), or starting any other radio op (one radio, mutually
        # exclusive — the backend yields the cluster automatically).
        if cmd == "_cluster":
            if not bk.cluster_active():
                bk.start_cluster()
            cluster_screen = True
            fleet_sel = 0
            return True
        # host-side python action -> reuse the OG manager via backend.host_action
        if cmd.startswith("_"):
            nets = bk.networks()
            tgt = nets[msel] if (0 <= msel < len(nets)) else None
            if bk.host_action(cmd, tgt):
                bk.set_status(label)
            else:
                bk._term(label + " - not implemented", "warn")
            return
        # needs a target first (deauth/sae = bssid+ch, tracker = mac)
        if inp in ("bssid_ch", "mac") and skey not in running_keys:
            nets = bk.networks()
            if msel >= 0 and nets and msel < len(nets):
                n = nets[msel]
                param = ("%s %s" % (n.bssid, n.channel)) if inp == "bssid_ch" else n.bssid
                _fire(cmd, skey, label, param)
            else:
                input_mode = inp; input_item = item
                bk.set_status("enter %s (or scan+select a target)" % inp)
            return
        _fire(cmd, skey, label, "")

    def _fire(cmd, skey, label, param):
        nonlocal scanning
        if skey in running_keys:                 # toggle off
            bk.send("stop"); running_keys.discard(skey); scanning = False
            bk.set_wardrive(None)
            bk.set_mode("idle"); bk.set_status("stopped " + label); return
        full = (cmd + " " + param).strip()
        if cmd in ("scan_networks", "scan_bt", "scan_airtag"):
            try: bk.net and bk.net.clear()
            except Exception: pass
            if cmd in ("scan_bt", "scan_airtag"): bk.ble_devices.clear()
            if cmd == "scan_networks":
                # honor the radio matrix: a host AC1200 does a one-shot scan list,
                # the ESP32 does its streaming scan. start_wifi_scan() picks and runs.
                # Only show 'running' if it actually started (a pinned busy card is
                # refused - keep its reason on the status bar, do not fake 'running').
                if bk.start_wifi_scan():
                    running_keys.add(skey); scanning = True
                    bk.set_status("running " + label)
                return
            # BLE/AirTag are parsed by their own regexes, so keep idle (airtag counts
            # must not hit the CSV parser)
            bk.set_mode("idle")
        elif cmd.startswith("start_sniffer"):
            bk.set_mode("sniffer")
        else:
            bk.set_mode("idle")
        bk.send(full)
        running_keys.add(skey)
        if skey in ("wardriving", "bt_scanning"):   # continuous wardrive sweep (auto-repeat)
            bk.set_wardrive(cmd)
        if any(k in label.lower() for k in ("scan", "wardrive", "sniff", "deauth", "blackout", "flood", "handshake", "hs ")):
            scanning = True
        bk.set_status("running " + label)

    # global UI font scale — the player "Text size" setting (SYSTEM > Text size).
    # Held in a 1-element box so the setting can change it live; text()/tw()/gtext()
    # and every layout helper read _scale_box[0], so measurement-based layout stays
    # consistent at any size. WDGO_UISCALE (env) overrides the setting and locks it.
    _env_scale_raw = os.environ.get("WDGO_UISCALE")
    _scale_locked = _env_scale_raw is not None
    _env_scale = None
    if _scale_locked:
        try:
            _env_scale = float(_env_scale_raw)
        except ValueError:
            _env_scale = None
            _scale_locked = False
    _ts_name = initial_text_size()
    if _scale_locked and _env_scale:
        _scale_box = [_env_scale]
        # show which step the override matches (e.g. "LARGE"), else the raw number
        _match = next((n for n, v in TEXT_SIZES if abs(v - _env_scale) < 1e-6), None)
        _scale_name = [_match or ("%.2f" % _env_scale)]
    else:
        _scale_box = [_TEXT_SIZE_MAP[_ts_name]]
        _scale_name = [_ts_name]

    def line_h(sz, pad=7):
        """A line step for text drawn at `sz`: the scaled glyph box plus padding.
        Derive vertical steps from this so lines never overlap at LARGE / XL.
        (Named line_h, not lh: several screens use a local `lh` for a fixed step.)"""
        return int(sz * _scale_box[0]) + pad

    def text(f, s, x, y, sz, col, sp=1.0, raw=False):
        draw_text_ex(f, s, Vector2(float(x), float(y)), float(sz if raw else sz * _scale_box[0]), sp, col)
    def tw(f, s, sz, sp=1.0, raw=False):
        return measure_text_ex(f, s, float(sz if raw else sz * _scale_box[0]), sp).x

    def wrap_px(f, s, sz, maxw, sp=1.0, max_lines=0):
        """Word-wrap `s` so each line measures <= maxw at the real font (never by
        character count). Over-long single words are hard-split by BINARY SEARCH
        (O(log n) per split, never O(n^2)); max_lines>0 stops once that many lines
        exist, so a pathological entry can never stall the render thread."""
        s = str(s)[:2000]   # belt: bound input even on reload / non-chat callers
        out, cur = [], ""
        def _full():
            return bool(max_lines) and len(out) >= max_lines
        for word in s.split():
            if _full():
                break
            while tw(f, word, sz, sp) > maxw and len(word) > 1:
                lo, hi = 1, len(word)        # widest prefix of `word` that fits maxw
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if tw(f, word[:mid], sz, sp) <= maxw:
                        lo = mid
                    else:
                        hi = mid - 1
                if cur:
                    out.append(cur); cur = ""
                out.append(word[:lo]); word = word[lo:]
                if _full():
                    break
            if _full():
                break
            trial = (cur + " " + word) if cur else word
            if cur and tw(f, trial, sz, sp) > maxw:
                out.append(cur); cur = word
            else:
                cur = trial
        if cur and not _full():
            out.append(cur)
        if max_lines and len(out) > max_lines:
            out = out[:max_lines]
        return out or [""]

    def clip_px(f, s, sz, maxw, sp=1.0):
        """Trim `s` to the widest prefix that fits maxw at the real font (by measured
        width, not character count), so a single line never runs off its panel."""
        s = str(s)
        if maxw <= 0 or tw(f, s, sz, sp) <= maxw:
            return s
        lo, hi = 0, len(s)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if tw(f, s[:mid], sz, sp) <= maxw:
                lo = mid
            else:
                hi = mid - 1
        return s[:lo]

    _POP_COL = {"TRACKER": (255, 70, 70), "CAMERA": (255, 150, 40), "DRONE": (60, 200, 255),
                "GLASSES": (190, 120, 255), "HACK TOOL": (90, 230, 120), "ADULT TOY": (255, 90, 200)}

    # --- Device Watch find-panel artwork -------------------------------------
    # Each _art_* draws a recognizable vector illustration of the found hardware,
    # centred on (cx, cy) in a ~2*s box, animated by `now`, faded by alpha a (0..1).
    # rgb is the category accent; every alpha/channel is wrapped in int() so no
    # float ever reaches C() (a float colour channel crashes raylib on the uConsole).
    def _art_camera(cx, cy, s, rgb, now, a, lost=False):
        r, g, b = rgb
        bw, bh = int(s * 1.7), int(s * 1.05)
        bx, byy = cx - bw // 2, cy - bh // 2
        # viewfinder bump on top of the body
        draw_rectangle(bx + int(bw * 0.16), byy - int(s * 0.24), int(bw * 0.3), int(s * 0.26),
                       C(26, 34, 46, int(235 * a)))
        draw_rectangle_rounded(Rectangle(bx, byy, bw, bh), 0.22, 8, C(24, 32, 44, int(238 * a)))
        lr = int(s * 0.46)
        draw_circle(cx, cy, lr, C(12, 18, 26, int(242 * a)))
        draw_circle(cx, cy, int(lr * 0.56), C(r, g, b, int(55 * a)))
        draw_circle(cx, cy, int(lr * 0.3), C(r, g, b, int(185 * a)))
        draw_circle_lines(cx, cy, lr, C(r, g, b, int(225 * a)))
        # a scanning ring sweeping out of the lens
        t = (now * 0.9) % 1.0
        draw_circle_lines(cx, cy, int(lr * 0.4 + t * lr * 1.4), C(r, g, b, int(185 * a * (1.0 - t))))
        # blinking record LED on the body corner
        blink = 0.5 + 0.5 * math.sin(now * 6.0)
        draw_circle(bx + bw - int(s * 0.22), byy + int(s * 0.24), int(s * 0.1) + 1,
                    C(255, 60, 60, int((70 + 150 * blink) * a)))

    def _art_tracker(cx, cy, s, rgb, now, a, lost=False):
        r, g, b = (255, 70, 70) if lost else rgb
        for k in range(3):                                   # expanding radar pings
            t = ((now * 0.8) + k / 3.0) % 1.0
            draw_circle_lines(cx, cy, int(s * 0.3 + t * s * 1.25), C(r, g, b, int(170 * a * (1.0 - t))))
        draw_circle(cx, cy, int(s * 0.5), C(236, 239, 243, int(236 * a)))   # white tag disc
        draw_circle_lines(cx, cy, int(s * 0.5), C(r, g, b, int(225 * a)))
        draw_circle(cx, cy, int(s * 0.17), C(r, g, b, int(205 * a)))        # logo dot
        if lost:
            draw_circle_lines(cx, cy, int(s * 0.5) + 2, C(255, 70, 70, int(200 * a)))

    def _art_drone(cx, cy, s, rgb, now, a, lost=False):
        r, g, b = rgb
        arm = int(s * 0.6)
        for dx, dy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            ex, ey = cx + dx * arm, cy + dy * arm
            draw_line_ex(Vector2(float(cx), float(cy)), Vector2(float(ex), float(ey)), 4.0,
                         C(r, g, b, int(195 * a)))
            rot = int(s * 0.33)
            ang = (now * 720.0 * (1 if dx * dy > 0 else -1)) % 360.0
            draw_circle_lines(ex, ey, rot, C(r, g, b, int(55 * a)))         # rotor disc hint
            draw_ring(Vector2(float(ex), float(ey)), float(rot - 3), float(rot), ang, ang + 110, 16,
                      C(r, g, b, int(205 * a)))                            # two spinning blades
            draw_ring(Vector2(float(ex), float(ey)), float(rot - 3), float(rot), ang + 180, ang + 290, 16,
                      C(r, g, b, int(205 * a)))
            draw_circle(ex, ey, int(s * 0.09) + 1, C(28, 38, 52, int(238 * a)))  # hub
        draw_rectangle_rounded(Rectangle(cx - int(s * 0.26), cy - int(s * 0.2), int(s * 0.52), int(s * 0.4)),
                               0.4, 8, C(30, 40, 54, int(240 * a)))         # body
        draw_circle(cx, cy, int(s * 0.1), C(r, g, b, int(205 * a)))

    def _art_glasses(cx, cy, s, rgb, now, a, lost=False):
        r, g, b = rgb
        lr = int(s * 0.4)
        off = int(s * 0.52)
        for sgn in (-1, 1):
            draw_circle(cx + sgn * off, cy, lr, C(18, 24, 34, int(232 * a)))
            draw_circle_lines(cx + sgn * off, cy, lr, C(r, g, b, int(225 * a)))
        draw_line_ex(Vector2(float(cx - off + lr), float(cy)), Vector2(float(cx + off - lr), float(cy)),
                     3.0, C(r, g, b, int(225 * a)))                         # bridge
        draw_line_ex(Vector2(float(cx - off - lr), float(cy)),
                     Vector2(float(cx - off - lr - int(s * 0.42)), float(cy - int(s * 0.18))), 3.0,
                     C(r, g, b, int(185 * a)))                              # temples
        draw_line_ex(Vector2(float(cx + off + lr), float(cy)),
                     Vector2(float(cx + off + lr + int(s * 0.42)), float(cy - int(s * 0.18))), 3.0,
                     C(r, g, b, int(185 * a)))
        blink = 0.5 + 0.5 * math.sin(now * 5.0)                            # recording dot
        draw_circle(cx + off, cy - int(lr * 0.55), int(s * 0.1) + 1,
                    C(255, 60, 60, int((70 + 150 * blink) * a)))

    def _art_hacker(cx, cy, s, rgb, now, a, lost=False):
        r, g, b = rgb
        bw, bh = int(s * 1.05), int(s * 1.5)
        bx, byy = cx - bw // 2, cy - bh // 2
        draw_rectangle_rounded(Rectangle(bx, byy, bw, bh), 0.18, 8, C(234, 238, 243, int(236 * a)))  # white shell
        draw_rectangle_rounded(Rectangle(bx, byy, bw, int(bh * 0.14)), 0.6, 6, C(r, g, b, int(220 * a)))  # accent top
        sw, sh = int(bw * 0.76), int(bh * 0.42)                            # dot-matrix screen
        sxx, syy = cx - sw // 2, byy + int(bh * 0.22)
        draw_rectangle(sxx, syy, sw, sh, C(150, 200, 120, int(232 * a)))
        t = (now * 0.8) % 1.0                                              # scan line
        ly = syy + int(t * sh)
        draw_line(sxx, ly, sxx + sw, ly, C(40, 70, 30, int(200 * a)))
        draw_circle(sxx + int(sw * 0.36), syy + int(sh * 0.4), 2, C(30, 50, 25, int(230 * a)))   # dolphin eyes
        draw_circle(sxx + int(sw * 0.62), syy + int(sh * 0.4), 2, C(30, 50, 25, int(230 * a)))
        draw_ring(Vector2(float(cx), float(syy + int(sh * 0.56))), float(sw * 0.11), float(sw * 0.11 + 2),
                  20, 160, 12, C(30, 50, 25, int(220 * a)))                # dolphin smile
        draw_circle(cx, byy + int(bh * 0.8), int(s * 0.14), C(r, g, b, int(205 * a)))  # round button

    def _art_toy(cx, cy, s, rgb, now, a, lost=False):
        # Deliberately abstract + discreet: a neutral pink pulsing BLE wave glyph.
        r, g, b = 255, 120, 200
        for k in range(3):
            t = ((now * 0.7) + k / 3.0) % 1.0
            draw_circle_lines(cx, cy, int(s * 0.25 + t * s * 1.1), C(r, g, b, int(150 * a * (1.0 - t))))
        pulse = 0.5 + 0.5 * math.sin(now * 3.0)
        draw_circle(cx, cy, int(s * 0.3 + s * 0.05 * pulse), C(r, g, b, int(200 * a)))
        draw_circle(cx, cy, int(s * 0.15), C(255, 205, 232, int(220 * a)))

    def _art_chip(cx, cy, s, rgb, now, a, lost=False):
        r, g, b = rgb
        sz = int(s * 0.95)
        draw_rectangle_rounded(Rectangle(cx - sz // 2, cy - sz // 2, sz, sz), 0.14, 8,
                               C(24, 32, 44, int(238 * a)))
        for i in range(3):                                                 # pins down each side
            py = cy - int(sz * 0.3) + int(sz * 0.3 * i)
            for sgn in (-1, 1):
                draw_rectangle(cx + sgn * (sz // 2) - (0 if sgn < 0 else -1), py, int(s * 0.18), 3,
                               C(r, g, b, int(150 * a)))
        pulse = 0.5 + 0.5 * math.sin(now * 3.0)
        draw_circle_lines(cx, cy, int(sz * 0.3 + sz * 0.18 * pulse), C(r, g, b, int(150 * a * (1.0 - pulse))))
        # bluetooth rune in the middle
        rw, rh = s * 0.3, s * 0.48
        pts = [(cx - rw, cy - rh / 2), (cx + rw, cy + rh / 2), (cx, cy + rh),
               (cx, cy - rh), (cx + rw, cy - rh / 2), (cx - rw, cy + rh / 2)]
        for i in range(len(pts) - 1):
            draw_line_ex(Vector2(float(pts[i][0]), float(pts[i][1])),
                         Vector2(float(pts[i + 1][0]), float(pts[i + 1][1])), 2.0, C(r, g, b, int(220 * a)))

    def _art_for(kind, cat):
        k = (kind or "").lower()
        if k in ("alpr", "camera") or cat == "CAMERA":
            return _art_camera
        if k in ("airtag", "findmy", "smarttag", "findhub", "tile", "chipolo", "tracker") or cat == "TRACKER":
            return _art_tracker
        if k == "drone" or cat == "DRONE":
            return _art_drone
        if k == "glasses" or cat == "GLASSES":
            return _art_glasses
        if k == "hacker" or cat == "HACK TOOL":
            return _art_hacker
        if k == "toy" or cat == "ADULT TOY":
            return _art_toy
        return _art_chip

    def _draw_air_pops(items, now):
        """Device Watch find panel: one LARGE window in the right ~1/3 of the MAP area
        showing the newest device the background BLE scanner found, with an animated
        vector illustration of the hardware and full live info. Slides in from the right,
        holds, then fades/slides out; alerts pulse. The list is trimmed every frame so it
        can never grow, and the newest survivor drives the panel. Robust: never raises."""
        if not items:
            return
        items[:] = [p for p in items if now - p["born"] < (7.0 if p.get("sev") == "alert" else 4.5)]
        if not items:
            return
        _top, _bot = 64, 514
        pw = 410
        px = W - 14 - pw
        py = _top + 10
        ph = _bot - _top - 20                                   # ~430, fits inside the map
        try:
            p = items[-1]
            sev = p.get("sev", "find")
            age = now - p.get("born", now)
            life = 7.0 if sev == "alert" else 4.5
            slide = min(1.0, max(0.0, age / 0.25))
            ease = 1.0 - (1.0 - slide) ** 3                     # ease-out for the slide-in
            fade = min(1.0, max(0.0, (life - age) / 0.6))
            a = slide * fade
            if a <= 0.01:
                return
            x = int(px + (1.0 - ease) * (pw + 40))              # slide in from the right edge

            info = None
            try:
                info = bk.air_find(p.get("addr", ""))
            except Exception:
                info = None
            g = info if isinstance(info, dict) else {}
            cat = g.get("cat") or p.get("cat") or "DEVICE"
            kind = g.get("kind", "")
            title = g.get("title") or p.get("title") or p.get("label") or cat
            why = g.get("why")
            if not isinstance(why, list):
                wy = p.get("why")
                why = [wy] if wy else []
            rssi = g.get("rssi")
            near = g.get("near", "")
            conf = int(g.get("conf", 0) or 0)
            lost = bool(g.get("lost", False))
            gps = bool(g.get("gps", False))
            canring = bool(g.get("can_ring", False))
            rgb = _POP_COL.get(cat, (120, 200, 220))
            r, g0, b = rgb

            pulse = (0.6 + 0.4 * math.sin(now * 7.0)) if sev == "alert" else 1.0
            # outer glow / border (urgent pulse on alerts)
            draw_rectangle_rounded(Rectangle(x - 3, py - 3, pw + 6, ph + 6), 0.06, 10,
                                   C(r, g0, b, int(90 * a * pulse)))
            draw_rectangle_rounded(Rectangle(x, py, pw, ph), 0.06, 10, C(12, 17, 25, int(246 * a)))
            draw_rectangle_rounded(Rectangle(x, py, 6, ph), 0.5, 8, C(r, g0, b, int(255 * a)))  # left edge
            draw_rectangle_lines_ex(Rectangle(x, py, pw, ph), 1, C(r, g0, b, int(110 * a * pulse)))

            ix = x + 22                                         # inner left margin
            iw = pw - 40                                        # inner content width

            # header: category (colored) + severity tag + "+N more" badge
            text(monoB, cat, ix, py + 14, 24, C(r, g0, b, int(255 * a)))
            tag = "ALERT" if sev == "alert" else "FIND"
            tagc = (255, 70, 70) if sev == "alert" else (r, g0, b)
            text(monoB, tag, x + pw - 20 - int(tw(monoB, tag, 15)), py + 20, 15,
                 C(tagc[0], tagc[1], tagc[2], int(230 * a)))
            n = len(items)
            if n > 1:
                badge = "+%d more" % (n - 1)
                text(monoB, badge, x + pw - 20 - int(tw(monoB, badge, 13)), py + 40, 13,
                     C(159, 176, 195, int(220 * a)))
            draw_rectangle(ix, py + 48, iw, 1, C(r, g0, b, int(90 * a)))

            # artwork (centred ~150px band under the header)
            acx, acy = x + pw // 2, py + 48 + 85
            try:
                _art_for(kind, cat)(acx, acy, 72, rgb, now, a, lost)
            except Exception:
                pass

            # title / label, large and clipped to the panel
            ty = py + 48 + 170
            text(monoB, clip_px(monoB, title, 22, iw), ix, ty, 22, C(232, 240, 248, int(255 * a)))
            ty += 34

            # up to two "why" reason lines
            for line in [w for w in why if w][:2]:
                text(monoB, clip_px(monoB, str(line), 15, iw), ix, ty, 15, C(159, 176, 195, int(235 * a)))
                ty += 22
            ty += 6

            # signal strength bars from rssi (closer = more bars)
            text(monoB, "SIGNAL", ix, ty, 14, C(92, 107, 125, int(220 * a)))
            nb = 0 if rssi is None else max(0, min(5, int((rssi + 95) / 13)))
            bx0 = ix + int(tw(monoB, "SIGNAL ", 14)) + 6
            for i in range(5):
                bh = 6 + i * 4
                on = i < nb
                draw_rectangle(bx0 + i * 12, ty + 22 - bh, 8, bh,
                               C(r, g0, b, int((235 if on else 55) * a)))
            if rssi is not None:
                text(monoB, "%d dBm" % int(rssi), bx0 + 5 * 12 + 10, ty + 4, 14,
                     C(159, 176, 195, int(220 * a)))
            if near:
                text(monoB, str(near), ix, ty + 30, 15, C(r, g0, b, int(235 * a)))
            ty += 54

            # GPS tag, confidence dots, and a LOST flag
            gcol = (90, 230, 120) if gps else (92, 107, 125)
            text(monoB, "GPS " + ("OK" if gps else "--"), ix, ty, 14,
                 C(gcol[0], gcol[1], gcol[2], int(230 * a)))
            cdx = ix + int(tw(monoB, "GPS OK  ", 14)) + 10
            for i in range(3):
                draw_circle(cdx + i * 14, ty + 8, 4, C(r, g0, b, int((230 if i < conf else 55) * a)))
            if lost:
                lp = 0.5 + 0.5 * math.sin(now * 8.0)
                text(monoB, "LOST", x + pw - 20 - int(tw(monoB, "LOST", 16)), ty - 2, 16,
                     C(255, 70, 70, int((160 + 95 * lp) * a)))

            # footer: where/how to handle this device (the pop-up is info only; actions
            # live in the Device Watch screen). Anchored just above the countdown bar.
            fy = py + ph - 74
            draw_rectangle(ix, fy, iw, 1, C(r, g0, b, int(70 * a)))
            text(monoB, "HANDLE IN DEVICE WATCH", ix, fy + 8, 13, C(92, 107, 125, int(220 * a)))
            text(monoB, clip_px(monoB, "ADDONS > Device Watch > NEARBY", 13, iw), ix, fy + 24, 13,
                 C(r, g0, b, int(220 * a)))
            acts = "[H] guide to it" + ("   [R] make it ring" if canring else "")
            text(monoB, clip_px(monoB, acts, 14, iw), ix, fy + 42, 14, C(232, 240, 248, int(235 * a)))

            # countdown bar along the bottom (remaining life)
            rem = max(0.0, min(1.0, (life - age) / life))
            draw_rectangle(ix, py + ph - 16, iw, 4, C(40, 52, 66, int(220 * a)))
            draw_rectangle(ix, py + ph - 16, int(iw * rem), 4, C(r, g0, b, int(235 * a)))
        except Exception:
            return

    def halo(x, y, col, layers=((20, 26), (12, 34)), batched=False):
        # batched=True: caller already opened a BLEND_ADDITIVE batch and will close
        # it, so we skip the per-call begin/end (each blend-mode switch flushes the
        # whole raylib render batch — a separate GPU draw + driver sync).
        if not batched:
            begin_blend_mode(BLEND_ADDITIVE)
        for rad, al in layers:
            draw_circle(int(x), int(y), rad, C(col.r, col.g, col.b, al))
        if not batched:
            end_blend_mode()
    def gtext(f, s, x, y, sz, col, sp=1.0, g=55, batched=False):
        # batched=True: caller owns the BLEND_ADDITIVE batch (each blend switch
        # flushes raylib's whole render batch), so draw only the glow copies here
        # and let the caller lay the solid text over all of them afterwards.
        sz = sz * _scale_box[0]
        if not batched:
            begin_blend_mode(BLEND_ADDITIVE)
        for ox, oy in ((-2, 0), (2, 0), (0, -2), (0, 2)):
            draw_text_ex(f, s, Vector2(float(x + ox), float(y + oy)), float(sz), sp, C(col.r, col.g, col.b, g))
        if not batched:
            end_blend_mode()
            draw_text_ex(f, s, Vector2(float(x), float(y)), float(sz), sp, col)

    def cyber_panel(x, y, w, h, col):
        """Cyberpunk overlay frame: dark fill + scanlines + glowing neon corner brackets."""
        x, y, w, h = int(x), int(y), int(w), int(h)
        draw_rectangle(x, y, w, h, C(8, 12, 19, 250))
        for sy in range(y + 4, y + h - 3, 4):            # faint scanlines
            draw_rectangle(x + 2, sy, w - 4, 1, C(col.r, col.g, col.b, 7))
        draw_rectangle_lines_ex(Rectangle(x, y, w, h), 1, C(col.r, col.g, col.b, 60))
        # top + bottom accent hairlines between the brackets
        L, th = 40, 3
        draw_rectangle(x + L, y, w - 2 * L, 2, C(col.r, col.g, col.b, 130))
        draw_rectangle(x + L, y + h - 2, w - 2 * L, 2, C(col.r, col.g, col.b, 130))
        corners = ((x, y, 1, 1), (x + w - 1, y, -1, 1),
                   (x, y + h - 1, 1, -1), (x + w - 1, y + h - 1, -1, -1))
        begin_blend_mode(BLEND_ADDITIVE)                 # soft glow under each corner
        for cx, cy, dx, dy in corners:
            draw_circle(cx, cy, 11, C(col.r, col.g, col.b, 38))
            draw_circle(cx, cy, 6, C(col.r, col.g, col.b, 60))
        end_blend_mode()
        for cx, cy, dx, dy in corners:                   # the neon L brackets
            draw_line_ex(Vector2(cx, cy), Vector2(cx + dx * L, cy), th, col)
            draw_line_ex(Vector2(cx, cy), Vector2(cx, cy + dy * L), th, col)
            draw_rectangle(cx - (0 if dx > 0 else 2), cy - (0 if dy > 0 else 2), 2, 2, HI)

    # ===== BOOT SPLASH + SYSTEM CHECK (WDGWorldMap boot style) =====
    # Lifted 1:1 from the offline WDGWorldMap boot splash (#wdgboot): radial bg,
    # corner brackets, scanlines + masked grid, a glowing circular logo that
    # scales/glitches/pulses in, a character-SCRAMBLE brand + tag, and a
    # cyan->magenta progress bar. Renamed to WatchDogsGo + real system checks.
    def run_splash():
        checks = bk.system_check()
        tot = len(checks)
        CY = C(53, 230, 255); MG = C(255, 61, 240); WHT = C(234, 255, 251)
        TAGC = C(159, 232, 255); DOMC = C(127, 179, 191); GRN = C(49, 224, 122); RED = C(255, 77, 94)
        led = {"ok": GRN, "warn": WARN, "fail": RED, "info": DOMC}
        CH = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789#%&/()=?+*<>[]{}$@!"
        logo_tex = None
        lp = os.path.join(A, "boot", "logo.png")
        if os.path.isfile(lp):
            logo_tex = load_texture(lp); set_texture_filter(logo_tex, TEXTURE_FILTER_BILINEAR)

        def scramble(final, prog):
            # WDGWorldMap-style name DECODE: the full-length string shows as
            # flickering random glyphs from the start, resolving left->right.
            n = len(final)
            k = prog * n
            o = []
            for i, ch in enumerate(final):
                if ch == " ":
                    o.append(" ")
                elif i < k:
                    o.append(ch)                                   # resolved
                else:
                    o.append(CH[random.randint(0, len(CH) - 1)])   # still decoding (flickers)
            return "".join(o)

        sf = 0
        splashshot = os.environ.get("WDGO_SPLASHSHOT")
        reveal_start = 24; reveal_every = 4
        while not window_should_close():
            st = get_time()
            shown = max(0, min(tot, (sf - reveal_start) // reveal_every + 1)) if sf >= reveal_start else 0
            done = shown >= tot and sf > reveal_start + tot * reveal_every + 24
            blink = int(st * 1.5) % 2 == 0
            if (get_key_pressed() != 0 or is_mouse_button_pressed(0)) and sf > 6:
                break
            if done and sf > reveal_start + tot * reveal_every + 90 and not splashshot:
                break

            begin_texture_mode(target)
            clear_background(C(0, 0, 0, 255))
            # radial-ish background
            draw_rectangle_gradient_v(0, 0, W, H, C(10, 17, 25, 255), C(4, 7, 11, 255))
            # grid (masked to center-ish by fading edges)
            for x in range(0, W, 64): draw_line(x, 0, x, H, C(53, 230, 255, 9))
            for y in range(0, H, 64): draw_line(0, y, W, y, C(53, 230, 255, 9))
            cxc = W // 2

            # ---- logo (scale-in + pulse + brief glitch) ----
            intro = min(1.0, sf / 46.0)
            ease = 1 - (1 - intro) ** 3
            d = int(176 * (0.86 + 0.14 * ease))
            ly = 150
            pulse = 0.5 + 0.5 * math.sin(st * 1.8)
            gx = random.randint(-3, 3) if 30 <= sf <= 48 and sf % 2 == 0 else 0
            begin_blend_mode(BLEND_ADDITIVE)
            draw_circle(cxc + gx, ly, d * 0.62, C(53, 230, 255, int(26 + 30 * pulse)))
            draw_circle(cxc + gx, ly, d * 0.52, C(255, 61, 240, int(14 + 18 * pulse)))
            end_blend_mode()
            if logo_tex:
                draw_texture_pro(logo_tex, Rectangle(0, 0, logo_tex.width, logo_tex.height),
                                 Rectangle(cxc + gx - d / 2, ly - d / 2, d, d), Vector2(0, 0), 0.0,
                                 C(255, 255, 255, int(255 * ease)))
            draw_ring(Vector2(cxc + gx, ly), d / 2 + 3, d / 2 + 5, 0, 360, 72, C(53, 230, 255, int(150 * ease)))

            # ---- brand (scramble) ----
            bp = max(0.0, min(1.0, (sf - 18) / 40.0))
            brand = scramble("WatchDogsGo", bp) if bp < 1 else "WatchDogsGo"
            bw = tw(dispB, brand, 46, 3)
            gtext(dispB, brand, cxc - bw / 2, ly + d / 2 + 18, 46, WHT, 3, 60)
            # tag (scramble)
            tp = max(0.0, min(1.0, (sf - 34) / 46.0))
            tag = scramble("FIELD PENTEST SYSTEM", tp)
            text(mono, tag, cxc - tw(mono, tag, 22, 2) / 2, ly + d / 2 + 76, 22, TAGC, 2)
            dp = max(0.0, min(1.0, (sf - 60) / 36.0))
            dom = scramble("WDGWars.pl", dp)
            text(mono, dom, cxc - tw(mono, dom, 15, 4) / 2, ly + d / 2 + 108, 15, DOMC, 4)

            # ---- system checks (2-column grid, revealed) ----
            okn = sum(1 for _, _, s in checks[:shown] if s == "ok")
            gy = ly + d / 2 + 142
            cols = 2; per = (tot + cols - 1) // cols
            colw = 420; gx0 = cxc - colw - 18
            crowh = min(24, int((H - 150 - gy) // max(1, per)))
            cfs = 17 if crowh >= 22 else 15
            for i in range(shown):
                col = i // per; row = i % per
                name, val, state = checks[i]
                rx = gx0 + col * (colw + 36); ry = int(gy + row * crowh)
                lc = led.get(state, DOMC)
                begin_blend_mode(BLEND_ADDITIVE)
                draw_circle(rx + 6, ry + crowh // 2, 6, C(lc.r, lc.g, lc.b, 80))
                end_blend_mode()
                draw_circle(rx + 6, ry + crowh // 2, 3.5, lc)
                text(mono, name.upper(), rx + 20, ry, cfs, WHT, 1)
                sv = val[:14]
                text(mono, sv, rx + colw - tw(mono, sv, cfs, 1), ry, cfs, lc, 1)

            # ---- progress bar (cyan -> magenta, glow, white edge) ----
            frac = shown / max(1, tot)
            bw2 = 560; bx = cxc - bw2 // 2; by = H - 92; bh = 8
            draw_rectangle(bx, by, bw2, bh, C(53, 230, 255, 30))
            draw_rectangle_lines_ex(Rectangle(bx, by, bw2, bh), 1, C(53, 230, 255, 90))
            fw = int((bw2 - 2) * frac)
            for xx in range(fw):
                f = xx / max(1, bw2 - 2)
                col = C(int(53 + (255 - 53) * f), int(230 + (61 - 230) * f), int(255 + (240 - 255) * f))
                draw_line(bx + 1 + xx, by + 1, bx + 1 + xx, by + bh - 1, col)
            begin_blend_mode(BLEND_ADDITIVE)
            if fw > 1: draw_rectangle(bx + fw - 2, by - 1, 3, bh + 2, WHT)
            end_blend_mode()
            num = ("SYSTEM READY" if shown >= tot else "INITIALIZING %d%%" % int(frac * 100))
            text(mono, num, cxc - tw(mono, num, 14, 4) / 2, by + 16, 14, GRN if shown >= tot else DOMC, 4)
            # OK/WARN/FAIL tally
            warn = sum(1 for _, _, s in checks[:shown] if s == "warn")
            fail = sum(1 for _, _, s in checks[:shown] if s == "fail")
            tally = "OK %d   WARN %d   FAIL %d" % (okn, warn, fail)
            text(mono, tally, cxc - tw(mono, tally, 13, 2) / 2, by - 24, 13, DOMC, 2)

            # ---- corner brackets ----
            for (ox, oy, sx, sy) in ((26, 26, 1, 1), (W - 26, 26, -1, 1), (26, H - 26, 1, -1), (W - 26, H - 26, -1, -1)):
                draw_line_ex(Vector2(ox, oy), Vector2(ox + sx * 36, oy), 2, C(53, 230, 255, 140))
                draw_line_ex(Vector2(ox, oy), Vector2(ox, oy + sy * 36), 2, C(53, 230, 255, 140))
            end_texture_mode()

            _scaled = frame_begin()
            clear_background(BLACK)
            draw_texture_rec(target.texture, Rectangle(0, 0, float(W), float(-H)), Vector2(0, 0), WHITE)
            begin_blend_mode(BLEND_ADDITIVE)
            for y in range(0, H, 3): draw_line(0, y, W, y, C(53, 230, 255, 6))
            end_blend_mode()
            for y in range(0, H, 3): draw_line(0, y, W, y, C(0, 0, 0, 30))
            # vignette
            draw_rectangle_gradient_v(0, 0, W, 90, C(0, 0, 0, 150), C(0, 0, 0, 0))
            draw_rectangle_gradient_v(0, H - 90, W, 90, C(0, 0, 0, 0), C(0, 0, 0, 150))
            draw_rectangle_gradient_h(0, 0, 120, H, C(0, 0, 0, 130), C(0, 0, 0, 0))
            draw_rectangle_gradient_h(W - 120, 0, 120, H, C(0, 0, 0, 0), C(0, 0, 0, 130))
            frame_end(_scaled)
            sf += 1
            if splashshot and sf > int(os.environ.get("WDGO_SPLASHFRAME", "120")):
                take_screenshot(splashshot); break
        if logo_tex:
            unload_texture(logo_tex)

    if os.environ.get("WDGO_SPLASHSHOT") or not shot:
        run_splash()
        if os.environ.get("WDGO_SPLASHSHOT"):
            bk.close(); close_window(); return

    # Fullscreen is handled by the compositor (labwc windowRule ToggleFullscreen on the
    # "WatchDogsGo" window) because the uConsole DSI panel is 720x1280 + Transform 270;
    # GLFW ignores the rotation and sizes its own borderless window to 720x720, leaving
    # the desktop visible on both sides. labwc is transform-aware and fills 1280x720.
    fs_dbg = bool(os.environ.get("WDGO_FSDEBUG"))
    fs_dbg_t = 0.0
    tip_last = (-2, -2)         # (tab, sel) the dwell timer is tracking
    tip_since = 0.0             # when the current item was first hovered
    tip_key = None             # which MENU_DESC the tooltip scroll is tracking
    tip_scroll = 0             # first wrapped line shown in a too-tall tooltip
    tip_auto_t = 0.0           # timer for the slow auto-scroll of a too-tall tooltip
    emerg_was = False           # edge-detect emergency detections for the siren sound
    keyhunt_next_beep = 0.0     # fox-hunt pip scheduler (rate rises as you get hotter)
    hunt_full = False           # 433 Hunter / Capture panel: expanded full-screen view ([H])

    # ---- EXTRAS bridge: the raylib-backed services an extra's ctx facade calls.
    # All extra draw coords are local to its viewport; we offset by _extra_origin
    # (set each frame) and the host scissor clips them. Colours are by name only.
    _EPAL = {"txt": TXT, "hi": HI, "dim": DIM, "teal": TEAL, "danger": DANGER,
             "warn": WARN, "success": SUCCESS, "magenta": MAGENTA, "ice": ICE,
             "void": VOID, "edge": EDGE, "purple": PURPLE}
    _EKEYS = {"up": KEY_UP, "down": KEY_DOWN, "left": KEY_LEFT, "right": KEY_RIGHT,
              "enter": KEY_ENTER, "space": KEY_SPACE, "tab": KEY_TAB, "backspace": KEY_BACKSPACE,
              "minus": KEY_MINUS, "equal": KEY_EQUAL, "comma": KEY_COMMA, "period": KEY_PERIOD,
              "slash": KEY_SLASH, "bracket_left": KEY_LEFT_BRACKET, "bracket_right": KEY_RIGHT_BRACKET}

    def _ecol(name):
        return _EPAL.get(name, TXT)

    def _ekey(name):
        name = str(name).lower()
        if name in _EKEYS:
            return _EKEYS[name]
        if len(name) == 1 and (name.isalpha() or name.isdigit()):
            return ord(name.upper())    # raylib letter/digit keycodes == ASCII
        return None

    _extra_tex = {}      # (extra id, image name) -> (pixel buffer it was made from, Texture)

    def _make_extra_bridge(meta):
        import types as _types
        b = _types.SimpleNamespace()

        def _bi(name, w, h, rgba, x, y, scale, alpha):
            # Raw RGBA only, w*h*4 bytes, already size-checked by the caller: nothing
            # here parses a file. One small texture per image, rebuilt if the pixels change.
            key = (meta.id, name)
            ent = _extra_tex.get(key)
            if ent is None or ent[0] is not rgba:
                if len(rgba) != w * h * 4 or not (0 < w <= 512 and 0 < h <= 512):
                    return
                if ent is not None:
                    unload_texture(ent[1])
                if len(_extra_tex) >= 32:                 # bound GPU use across many extras
                    for _k in list(_extra_tex):
                        unload_texture(_extra_tex.pop(_k)[1])
                import pyray as _pr
                _buf = _pr.ffi.new("unsigned char[]", bytes(rgba))
                _tex = load_texture_from_image(Image(_buf, w, h, 1, 7))    # 7 = UNCOMPRESSED_R8G8B8A8
                set_texture_filter(_tex, TEXTURE_FILTER_POINT)
                ent = _extra_tex[key] = (rgba, _tex)
            draw_texture_ex(ent[1], Vector2(_extra_origin[0] + x, _extra_origin[1] + y), 0.0,
                            float(max(1, min(8, int(scale)))), C(255, 255, 255, max(0, min(255, int(alpha)))))

        def _bt(s, x, y, size, color, bold):
            text(monoB if bold else mono, str(s), _extra_origin[0] + x, _extra_origin[1] + y,
                 max(6, min(80, size)), _ecol(color))

        def _br(x, y, w, h, color, fill, alpha):
            cc = _ecol(color); c = C(cc.r, cc.g, cc.b, max(0, min(255, int(alpha))))
            if fill:
                draw_rectangle(int(_extra_origin[0] + x), int(_extra_origin[1] + y), int(w), int(h), c)
            else:
                draw_rectangle_lines_ex(Rectangle(_extra_origin[0] + x, _extra_origin[1] + y, w, h), 1, c)

        def _bl(x1, y1, x2, y2, color, thick):
            draw_line_ex(Vector2(_extra_origin[0] + x1, _extra_origin[1] + y1),
                         Vector2(_extra_origin[0] + x2, _extra_origin[1] + y2), max(1.0, float(thick)), _ecol(color))

        def _bc(x, y, r, color):
            draw_circle(int(_extra_origin[0] + x), int(_extra_origin[1] + y), float(r), _ecol(color))

        def _bgps():
            st = bk.state
            if not (st and getattr(st, "gps_fix_valid", False)):
                return None
            return {"valid": True,
                    "lat": float(getattr(st, "gps_latitude", 0.0) or 0.0),
                    "lon": float(getattr(st, "gps_longitude", 0.0) or 0.0),
                    "sats": int(getattr(st, "gps_satellites", 0) or 0),
                    "speed_kmh": float(getattr(st, "gps_speed_kmh", 0.0) or 0.0),
                    "heading": float(getattr(st, "gps_heading", 0.0) or 0.0)}

        b.draw_text = _bt
        b.draw_rect = _br
        b.draw_line = _bl
        b.draw_circle = _bc
        b.draw_image = _bi
        b.measure = lambda s, size=16: tw(mono, str(s), max(6, min(80, size)))
        # a scaled line step for text drawn at `size` (honours the Text size setting),
        # so bridge-drawn screens can space rows without overlap at LARGE / XL
        b.line_h = lambda size=16, pad=7: line_h(max(6, min(80, size)), pad)
        b.key_down = lambda name: (lambda k: bool(k is not None and is_key_down(k)))(_ekey(name))
        b.key_pressed = lambda name: (lambda k: bool(k is not None and is_key_pressed(k)))(_ekey(name))
        b.view = lambda: (_extra_view[0], _extra_view[1])
        # key names an extra may query — shipped to the sandbox as a per-frame snapshot
        b.key_names = (list(_EKEYS.keys()) + [chr(_c) for _c in range(ord("a"), ord("z") + 1)]
                       + [str(_d) for _d in range(10)])
        b.gps = _bgps
        def _bnets(limit=None):
            return [{"ssid": getattr(n, "ssid", ""), "bssid": getattr(n, "bssid", ""),
                     "channel": getattr(n, "channel", 0)} for n in (bk.networks(limit=limit) or [])]
        b.loot_networks = _bnets
        b.loot_counts = lambda: {"networks": bk.network_count()}
        b.log = lambda msg, level="info": bk._term(
            "[%s] %s" % (meta.id, msg),
            {"info": "raw", "ok": "ok", "warn": "warn", "error": "err"}.get(level, "raw"))

        def _bchars():
            out = []
            c = get_char_pressed()
            while c > 0:
                if 32 <= c < 127:
                    out.append(chr(c))
                c = get_char_pressed()
            return out
        b.chars = _bchars

        def _bloot_save(name, text):
            # permission "loot_write": write ONLY into loot/extras/<id>/ — a per-extra
            # namespace inside the loot tree, never a core loot file.
            # symlink-safe, atomic and size-bounded (wdgo_extras.loot_save)
            try:
                return wdgo_extras.loot_save(os.path.join(bk._app_dir, "loot"), meta.id, name, text)
            except Exception as _exc:
                bk._term("[%s] loot save failed: %s" % (meta.id, _exc), "warn")
                return None
        b.loot_save = _bloot_save

        b.release_all = lambda: None
        return b

    # a crash can leave sandboxed add-on processes behind: clean them up once
    try:
        import wdgo_extras_sandbox as _wxs
        _wxs.reap_orphans()
    except Exception:
        pass

    def _mon_pin_bands():
        """The per-card band pins ({phy: "2.4"|"5"}) for the cards in this test, as
        the backend wants them: it shares a band between cards pinned to it in
        contiguous channel blocks. Only picked cards count; "auto" cards are absent."""
        _p = {}
        for c in mon_cards:
            if (c["phy"], c.get("mac", "")) not in mon_pick:
                continue                     # only cards in this test (else: "no such card")
            _m = mon_pin_mode.get(c["phy"])
            if _m:
                _p[c["phy"]] = _m
        return _p

    def _mon_unique_key(c):
        """The card's full identity when NO other listed card shares it, else None."""
        k = bk.monitor_card_key(c)
        if k is None or sum(1 for x in mon_cards if bk.monitor_card_key(x) == k) != 1:
            return None
        return k

    def _mon_frozen():
        """Everything a start / switch dialog confirms: picks, band pins, plug-bound
        picks, band and dwell - compared again on [Y]."""
        return (tuple(sorted(mon_pick)), tuple(sorted(_mon_pin_bands().items())),
                tuple(sorted(mon_pick_bound)), mon_band, mon_dwell)

    def _mon_target_key():
        """A hashable snapshot of the picked set + its band pins, to tell when the
        TARGET differs from the running test (-> offer a card switch)."""
        return bk.monitor_set_key(sorted(mon_pick), _mon_pin_bands())

    _SDR_ITEM_MODE = {"_sdr_adsb": "adsb", "_sdr_433": "433", "_sdr_emergency": "emergency",
                      "_sdr_keyhunt": "keyhunt", "_sdr_grab433": "grab433"}

    def _host_item_on(key):
        """A host-side menu item that runs in the background (an SDR mode) is ON -
        these are not in running_keys, so the menu reads the live SDR state."""
        _want = _SDR_ITEM_MODE.get(key)
        return bool(_want) and bk.sdr_on() and _want in bk.sdr_mode().split("+")

    # Background services / toggles that are host actions (never in running_keys):
    # state_key -> live check. The menu marks them like a running item.
    _HOST_ON = {
        "_cluster_scr":   lambda: bk.cluster_active(),
        "dragon_drain":   lambda: bk.dragon_running(),
        "mitm":           lambda: bk.mitm_running(),
        "_lora_mesh":     lambda: bk.mesh_running(),
        "_flipper":       lambda: bk.flipper_connected(),
        "_subghz":        lambda: bk.subghz_connected(),
        "_watch":         lambda: bk.watch_connected(),
        "_prox_toggle":   lambda: bk.prox_on(),
        "_devices":       lambda: bk.air_on(),
        "_mute_toggle":   lambda: bk.is_muted(),
        "_gps_toggle":    lambda: bk.rail_live("gps"),
        "_lora_toggle":   lambda: bk.rail_live("lora"),
        "_sdr_toggle":    lambda: bk.rail_live("sdr"),
        "_usb_toggle":    lambda: bk.rail_live("usb"),
        "_multicard_mon": lambda: bk.monitor_active(),
    }

    def _item_state(key, in_running):
        """(lit, badge) for a menu row: lit = draw it as running; badge = the short
        word after the dot ('' = none). Settings show their value instead."""
        if key == "_text_size":
            return False, _scale_name[0]
        if key == "_keyhunt_beep":
            return False, ("OFF", "LOW", "LOUD")[max(0, min(2, bk.keyhunt_beep_level()))]
        if key == "_multicard_mon" and bk.monitor_active():
            return True, "TEST"
        if key == "_mute_toggle":
            return (True, "MUTED") if bk.is_muted() else (False, "")
        try:
            on = in_running or _host_item_on(key) or bool(_HOST_ON.get(key, lambda: False)())
        except Exception:
            on = in_running
        return on, ("ON" if on else "")

    def _mon_pin_nums(c, mode):
        """Tunable channel numbers of card `c` in band `mode` ("2.4" / "5"); [] otherwise."""
        key = {"2.4": "band24", "5": "band5"}.get(mode)
        return [ch["number"] for ch in c.get(key, []) if chplan.tunable(ch)] if key else []

    watch_open = False
    while not (window_should_close() and bk.quit_ok()):
        t = get_time()
        # the Watch screen uses the Bluetooth adapter: proximity waits while it is open,
        # however it is left (Esc, or another screen opened over it from the menu)
        if (comp_screen == "watch") != watch_open:
            watch_open = not watch_open
            (bk.prox_pause if watch_open else bk.prox_resume)()
        # a hub install/remove that finished after the hub screen closed -> rescan
        if comp_screen != "extra":
            try:
                if wdgo_extras_hub.take_changes():
                    dispatch(("r", "Rescan", "_extra_rescan", "_extra_rescan", None))
            except Exception:
                pass
        # menu-item dwell timer: reset while the menu is closed so the tooltip only
        # appears after the user actually settles on an item (TIP_DELAY seconds)
        if not menu_open:
            tip_last = (-2, -2); tip_since = t
        if fs_dbg and t - fs_dbg_t > 1.0:
            fs_dbg_t = t
            print("[FSDBG] bl=%s fs=%s w=%d h=%d" % (
                is_window_state(FLAG_BORDERLESS_WINDOWED_MODE), is_window_fullscreen(),
                get_screen_width(), get_screen_height()), flush=True)
        autofit()
        bk.poll()
        _cue = bk.consume_notify()        # play a notification sound (e.g. MeshCore msg)
        if _cue and not bk.is_muted():
            _snd = sounds.get(_cue)
            if _snd is not None:
                try: play_sound(_snd)
                except Exception: pass
        # Device Watch: a notable find pops a card (and a short blip; alarms already
        # blipped above via consume_notify, so only quiet finds blip here)
        for _pp in bk.air_pops():
            if not bk.air_popups():
                continue
            air_pop_live.append({"sev": _pp[0], "cat": _pp[1], "label": _pp[2],
                                 "title": _pp[3], "why": _pp[4], "addr": _pp[5], "born": t})
            if _pp[0] == "find" and not _cue and not bk.is_muted():
                _fs = sounds.get("pip")       # a short blip; skip it if an alarm just rang
                if _fs is not None:
                    try:
                        set_sound_volume(_fs, 0.8); set_sound_pitch(_fs, 1.0)   # the hunter leaves these changed
                        play_sound(_fs)
                    except Exception: pass
        del air_pop_live[:-5]
        # Collect a finished background ADS-B job (load or KML export). Assign the
        # loaded tracks only if the player is still on the session they asked about.
        if loot_adsb_busy and _adsb_job.get("done"):
            loot_adsb_busy = False
            _still = loot_detail is not None and loot_detail.get("name") == _adsb_job.get("name")
            if _adsb_job.get("kind") == "load":
                if _still and _adsb_job.get("data"):
                    loot_adsb = _adsb_job["data"]; loot_adsb_sel, loot_adsb_msg = -1, ""
                elif _still:
                    loot_adsb_msg = "no ADS-B tracks in this session"
            elif _adsb_job.get("kind") == "kml":
                loot_adsb_msg = _adsb_job.get("msg", "")
                if _still:
                    loot_detail_files = bk.session_files(loot_detail["name"])
            _adsb_job.clear()
        if bk.consume_restart():          # OTA/restore finished -> relaunch to apply
            pending_restart = True
        # defer the relaunch until any flash is done and everything is saved
        if pending_restart and not bk.flash_busy() and bk.restart_ok():
            bk.close(); close_window()
            os.execv(sys.executable, [sys.executable] + sys.argv)
        # a scan truly FINISHED (WiFi "Scan results printed" / BLE "Summary:") -> the
        # backend has the full list by now, so pop the ordered summary modal immediately.
        if bk.consume_scan_done():
            if not bk.is_wardriving():        # continuous wardrive: keep sweeping, no modal
                scanning = False
                running_keys.discard("wifi_scan"); running_keys.discard("wardriving")
                running_keys.discard("ble_scan")   # one-shot BLE scan finished: drop its key
                if pending_scan and (radio_screen or mon_screen):
                    scan_ready = True                  # remembered: opened right after ESC
                elif pending_scan:
                    scan_modal = pending_scan; scan_modal_scroll = 0
                    pending_scan = None; menu_open = False
        if scan_ready and not (radio_screen or mon_screen):
            scan_ready = False
            if pending_scan:                           # even an empty result is shown
                scan_modal = pending_scan; scan_modal_scroll = 0
                pending_scan = None; menu_open = False
        # safety net for a firmware that never signals completion: open late, only if
        # results actually arrived (never an empty modal). Keep waiting past 14 s if
        # nothing is in yet (a slow scan still pops its modal when done); give up only
        # at a hard cap so a late completion isn't silently dropped.
        if pending_scan and t - pending_scan_t > 14.0 and not (radio_screen or mon_screen):
            _have = bool(bk.networks()) if pending_scan == "wifi" else bool(bk.ble_devices or bk.airtags)
            if _have:
                scan_modal = pending_scan; scan_modal_scroll = 0; menu_open = False
                pending_scan = None
            elif t - pending_scan_t > 45.0:
                bk.set_status("scan timed out - no results"); pending_scan = None
        # suppress single-key shortcuts while typing text (chat, line input, or the
        # Meshtastic owner-name field — else S/F/U etc. fire global actions mid-word)
        typing = bool(msg_screen or input_mode or (mesh_screen and mesh_name_edit))
        # A confirmation/dialog is on top: it must consume Y/N/Esc alone, and NOTHING
        # beneath it (global map keys, loot/cluster nav, opening new screens) may act,
        # so one keypress can't answer a hidden prompt or open a screen under it.
        confirming = bool(confirm_quit or confirm_restore
                          or confirm_del is not None or dep_prompt is not None
                          or mon_confirm is not None)
        if (not typing and not menu_open and not wl_screen and not flash_screen
                and not mc_region_screen and not comp_screen and not scan_modal
                and not radio_screen and not mon_screen and not maps_screen  # modal: their own keys only
                and not confirming):
            if is_key_pressed(KEY_G):
                map_view = (map_view + 1) % 3
                field = map_view != 0                 # both map-off views share the FIELD look
                bk.set_status(("view: MAP", "view: RADAR - [G] clean view",
                               "view: CLEAN - [G] back to map")[map_view])
            if is_key_pressed(KEY_F): toggle_borderless_windowed()   # manual (dev/non-labwc)
            if is_key_pressed(KEY_H) and bk.sdr_on() and \
               ("keyhunt" in bk.sdr_mode().lower() or "grab433" in bk.sdr_mode().lower()):
                hunt_full = not hunt_full   # expand/shrink the 433 Hunter / Capture panel
            if bk.sdr_on() and "keyhunt" in bk.sdr_mode().lower() and not loot_screen:
                if is_key_pressed(KEY_K): bk.keyhunt_learn()          # learn the next remote pressed
                if is_key_pressed(KEY_J): bk.keyhunt_reset_target()   # back to the car key
            # [C] cluster nav is handled in the map render block (needs cluster geometry)
            if is_key_pressed(KEY_S):          # S = definitive STOP (firmware + wardrive + attacks + cluster)
                bk.stop_attacks()              # unified: ESP + host Wi-Fi scanner + fleet
                bk.set_wardrive(None); bk.set_mode("idle")
                running_keys.clear(); scanning = False
                pending_scan = None            # cancel any awaited scan dialog immediately
                bk.set_status("STOP - all scanning/attacks/cluster halted")
            if is_key_pressed(KEY_L) or is_key_pressed(KEY_GRAVE):
                loot_screen = not loot_screen
                if not loot_screen:   # closing the whole DB: drop detail/preview/ADS-B
                    loot_detail = None; loot_detail_files = []
                    loot_preview = None; loot_adsb = None
            if is_key_pressed(KEY_P): data_screen = not data_screen
            if is_key_pressed(KEY_U):    # open the game-update (OTA) screen
                comp_screen = "gameupd"; comp_sel = 0; comp_scroll = 0; bk.check_game_update()
            # map zoom
            # multiplicative zoom: fine steps up close, but can pull all the way out
            # to a whole-world view (installed WMP packs render; otherwise plain black)
            if is_key_pressed(KEY_EQUAL) or is_key_pressed(KEY_KP_ADD):
                # cap zoom-in at Block; with a vector map down to street level (~z16.5)
                zoom = min(16.0 if _wmp_state["map"] is not None else 1.9, zoom * 1.5)
            if is_key_pressed(KEY_MINUS) or is_key_pressed(KEY_KP_SUBTRACT): zoom = max(0.0004, zoom / 1.5)  # zoom-out floor
            if is_key_pressed(KEY_ZERO) or is_key_pressed(KEY_KP_0):
                zoom = 1.0; map_pan[0] = map_pan[1] = 0.0          # recenter on YOU + reset zoom
            if is_key_pressed(KEY_HOME):
                # recenter on YOU (live fix or last-known median) but KEEP the zoom (0 resets zoom too).
                if (bk.state and bk.state.gps_fix_valid) or _lc["med"]:
                    map_pan[0] = map_pan[1] = 0.0
                else:
                    bk.set_status("no position yet - can't recenter")
            # D-pad pans the map to explore away from your position (0 recenters).
            # Only on the bare map. Every screen that consumes the arrows itself must
            # be excluded, or the map pans behind it and ends up off-centre once it
            # closes: loot/cluster/data/proximity, the radio, LoRa Mesh and Evil Twin
            # pickers, and the LoRa Mesh chat (arrows scroll its backlog). While a map
            # cluster is selected/drilled the arrows navigate clusters.
            if (not loot_screen and not cluster_screen and not data_screen and not prox_screen
                    and not radio_screen and not mon_screen and not mesh_screen and not et_screen and not msg_screen
                    and not uvk5_screen
                    and not maps_screen
                    and cluster_sel < 0 and not cluster_drill):
                # ~12 px per 1/60 s, in degrees (screen-constant), whatever the frame rate
                _ps = 12.0 * min(3.0, get_frame_time() * 60.0) / (9000.0 * max(0.0004, zoom))
                if is_key_down(KEY_UP):    map_pan[0] += _ps
                if is_key_down(KEY_DOWN):  map_pan[0] -= _ps
                if is_key_down(KEY_LEFT):  map_pan[1] -= _ps / max(0.2, _last_coslat)
                if is_key_down(KEY_RIGHT): map_pan[1] += _ps / max(0.2, _last_coslat)
                map_pan[0] = max(-85.0, min(85.0, map_pan[0]))
                map_pan[1] = max(-180.0, min(180.0, map_pan[1]))
        # Radio / Multi-Card screens sit on top of whatever was open (e.g. the fleet
        # screen, via Tab > SYSTEM): while they are up, nothing beneath reacts to keys.
        _radio_top = radio_screen or mon_screen
        if prox_screen and not _radio_top and is_key_pressed(KEY_O): bk.prox_toggle()
        if uvk5_screen and not _radio_top:
            _um = bk.uvk5()
            _uk_now = time.monotonic()
            if any(is_key_pressed(_k) for _k in (KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT,
                                                 KEY_ENTER, KEY_A, KEY_K, KEY_M, KEY_B, KEY_P)):
                uvk5_last_key_t = _uk_now
            # Mirror a tune made ON THE RADIO: when the operator turns the knob the
            # stream reports a new freq (a keypress hands RX back to them). Adopt it
            # into the game's working value, but only once the user is not actively
            # tuning from the game - so game-side stepping stays instant.
            if uvk5_tab == 0 and not uvk5_edit and not uvk5_preset_focus and _um:
                _st = _um.status()
                _rf = _st.get("radio_freq"); _rfa = _st.get("radio_freq_age")
                if (_rf and _rfa is not None and _rfa < 1.0
                        and (_uk_now - uvk5_last_key_t) > 1.0
                        and abs(_rf - uvk5_vfo_mhz) > 5e-4):
                    uvk5_vfo_mhz = _rf
            # Tabs: 0=VFO 1=SKANER 2=STACJE 3=WIADOMOSCI. One mode-request per switch
            # (never per frame). While editing VFO digits, <-/-> pick the digit instead.
            _in_edit = (uvk5_tab == 0 and uvk5_edit)
            if (not _in_edit) and (not uvk5_compose) and (is_key_pressed(KEY_RIGHT) or is_key_pressed(KEY_LEFT)):
                uvk5_tab = (uvk5_tab + (1 if is_key_pressed(KEY_RIGHT) else -1)) % 4
                uvk5_edit = False; uvk5_preset_focus = False
                if _um:
                    if uvk5_tab == 0:   _um.request_vfo(uvk5_vfo_mhz, uvk5_vfo_mod, uvk5_vfo_bw)
                    elif uvk5_tab == 1: _um.request_scan(144.0, 0.025, 64)   # 2m sweep
                    else:               _um.request_aprs(True)               # APRS RX
            # [A] toggles APRS RX only where it makes sense (stations / messages)
            if is_key_pressed(KEY_A) and _um and uvk5_tab in (2, 3) and not uvk5_compose:
                _um.request_aprs(not bool(_um.status().get("aprs")))
            if uvk5_tab == 0:                               # --- VFO ---
                if uvk5_edit:
                    _eppos = (0, 1, 2, 4, 5, 6, 7, 8)       # string indices, '.' at 3 skipped
                    _decades = {0: 100000000, 1: 10000000, 2: 1000000,
                                4: 100000, 5: 10000, 6: 1000, 7: 100, 8: 10}
                    if is_key_pressed(KEY_RIGHT): uvk5_edit_digit = min(7, uvk5_edit_digit + 1)
                    if is_key_pressed(KEY_LEFT):  uvk5_edit_digit = max(0, uvk5_edit_digit - 1)
                    _dec = _decades[_eppos[uvk5_edit_digit]]
                    if is_key_pressed(KEY_UP):   uvk5_edit_hz = min(1300000000, uvk5_edit_hz + _dec)
                    if is_key_pressed(KEY_DOWN): uvk5_edit_hz = max(1000000, uvk5_edit_hz - _dec)
                    if is_key_pressed(KEY_M):
                        _mods = ("fm", "am", "usb", "lsb")
                        _ci = _mods.index(uvk5_vfo_mod) if uvk5_vfo_mod in _mods else 0
                        uvk5_vfo_mod = _mods[(_ci + 1) % 4]
                    if is_key_pressed(KEY_B):
                        uvk5_vfo_bw = "wide" if uvk5_vfo_bw == "narrow" else "narrow"
                    if is_key_pressed(KEY_ENTER):
                        uvk5_vfo_mhz = int(uvk5_edit_hz) / 1000000.0
                        uvk5_edit = False
                        if _um: _um.set_vfo_freq(uvk5_vfo_mhz, uvk5_vfo_mod, uvk5_vfo_bw)
                elif uvk5_preset_focus:
                    _ps = _um.presets() if _um else []
                    if _ps:
                        if is_key_pressed(KEY_DOWN): uvk5_preset_sel = min(len(_ps) - 1, uvk5_preset_sel + 1)
                        if is_key_pressed(KEY_UP):   uvk5_preset_sel = max(0, uvk5_preset_sel - 1)
                        if is_key_pressed(KEY_ENTER):
                            _lbl, _mhz, _mod, _bw = _ps[max(0, min(uvk5_preset_sel, len(_ps) - 1))]
                            uvk5_vfo_mhz = _mhz; uvk5_vfo_mod = _mod; uvk5_vfo_bw = _bw
                            uvk5_preset_focus = False
                            if _um: _um.set_vfo_freq(uvk5_vfo_mhz, uvk5_vfo_mod, uvk5_vfo_bw)
                    if is_key_pressed(KEY_P): uvk5_preset_focus = False
                else:
                    _step_hz = int(round(uvk5_step_khz * 1000))
                    _hz = int(round(uvk5_vfo_mhz * 1000000))
                    if is_key_pressed(KEY_UP):
                        _hz = min(1300000000, _hz + _step_hz); uvk5_vfo_mhz = _hz / 1000000.0
                        if _um: _um.set_vfo_freq(uvk5_vfo_mhz, uvk5_vfo_mod, uvk5_vfo_bw)
                    if is_key_pressed(KEY_DOWN):
                        _hz = max(1000000, _hz - _step_hz); uvk5_vfo_mhz = _hz / 1000000.0
                        if _um: _um.set_vfo_freq(uvk5_vfo_mhz, uvk5_vfo_mod, uvk5_vfo_bw)
                    if is_key_pressed(KEY_K):
                        _steps = (5, 6.25, 12.5, 25, 100)
                        try: _si = _steps.index(uvk5_step_khz)
                        except ValueError: _si = 2
                        uvk5_step_khz = _steps[(_si + 1) % len(_steps)]
                    if is_key_pressed(KEY_ENTER):
                        uvk5_edit = True; uvk5_edit_digit = 0
                        uvk5_edit_hz = int(round(uvk5_vfo_mhz * 1000000))
                    if is_key_pressed(KEY_P):
                        uvk5_preset_focus = True; uvk5_preset_sel = max(0, min(uvk5_preset_sel, 3))
            elif uvk5_tab == 1:                             # --- SKANER ---
                _lp, _lr, _lseq = _um.latest_sweep() if _um else (None, None, 0)
                _npts = _lp[2] if _lp else 0
                _pk = None
                if _lr:
                    for _ci, _d in enumerate(_lr):
                        if _d is not None and (_pk is None or _d > _lr[_pk]): _pk = _ci
                if _npts and (is_key_pressed(KEY_UP) or is_key_pressed(KEY_DOWN)):
                    _cur = uvk5_scan_cursor if uvk5_scan_cursor >= 0 else (_pk if _pk is not None else 0)
                    _cur += (1 if is_key_pressed(KEY_UP) else -1)
                    uvk5_scan_cursor = max(0, min(_npts - 1, _cur))
                if is_key_pressed(KEY_P): uvk5_scan_cursor = -1
                if is_key_pressed(KEY_ENTER) and _lp:
                    _idx = uvk5_scan_cursor if uvk5_scan_cursor >= 0 else (_pk if _pk is not None else -1)
                    if _idx is not None and _idx >= 0:
                        uvk5_vfo_mhz = _lp[0] + _idx * _lp[1]
                        uvk5_tab = 0; uvk5_edit = False; uvk5_preset_focus = False
                        if _um: _um.request_vfo(uvk5_vfo_mhz, uvk5_vfo_mod, uvk5_vfo_bw)
            elif uvk5_tab == 2:                             # --- STACJE ---
                _nst = len(bk.uvk5_stations())
                if is_key_pressed(KEY_DOWN): uvk5_sel = min(max(0, _nst - 1), uvk5_sel + 1)
                if is_key_pressed(KEY_UP):   uvk5_sel = max(0, uvk5_sel - 1)
            else:                                           # --- WIADOMOSCI ---
                if uvk5_compose:
                    # APRS editor OWNS the keys: tab-switch is already blocked above.
                    # Only builds + previews a frame — NOTHING here transmits or queues.
                    _CALL_OK = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"
                    _ctypes = ("message", "bulletin", "status")
                    _seq = [0, 1, 2, 3] if uvk5_c_type != "status" else [0, 1, 3]

                    def _edit_str(val, cur, kind, limit, bad=""):
                        # Process this frame's text input for one field. Returns
                        # (val, cur, err). Rejects ONLY the offending input and keeps
                        # text+cursor; sets a short WARN reason on reject.
                        err = ""
                        c = get_char_pressed()
                        while c > 0:
                            ch = chr(c)
                            if kind == "call":
                                u = ch.upper()
                                if u in _CALL_OK:
                                    if len(val) >= limit: err = "Call too long"
                                    else: val = val[:cur] + u + val[cur:]; cur += 1
                                else:
                                    err = "Use A-Z 0-9 -"
                            else:   # content: printable ASCII, no reserved bytes
                                if not (0x20 <= ord(ch) <= 0x7E) or ch in bad:
                                    err = "Use ASCII"
                                elif len(val) >= limit:
                                    err = "Limit %d chars" % limit
                                else:
                                    val = val[:cur] + ch + val[cur:]; cur += 1
                            c = get_char_pressed()
                        if is_key_pressed(KEY_LEFT):  cur = max(0, cur - 1)
                        if is_key_pressed(KEY_RIGHT): cur = min(len(val), cur + 1)
                        if is_key_pressed(KEY_HOME):  cur = 0
                        if is_key_pressed(KEY_END):   cur = len(val)
                        if is_key_pressed(KEY_BACKSPACE) and cur > 0:
                            val = val[:cur - 1] + val[cur:]; cur -= 1
                        if is_key_pressed(KEY_DELETE) and cur < len(val):
                            val = val[:cur] + val[cur + 1:]
                        cur = max(0, min(cur, len(val)))
                        return val, cur, err

                    # --- field navigation (Tab/Shift+Tab, Up/Down, Enter) ---
                    _shift = is_key_down(KEY_LEFT_SHIFT) or is_key_down(KEY_RIGHT_SHIFT)
                    _nav = 0
                    if is_key_pressed(KEY_TAB):   _nav = -1 if _shift else 1
                    if is_key_pressed(KEY_DOWN):  _nav = 1
                    if is_key_pressed(KEY_UP):    _nav = -1
                    if is_key_pressed(KEY_ENTER): _nav = 1
                    _e = ""
                    if _nav:
                        try: _fi = _seq.index(uvk5_c_field)
                        except ValueError: _fi = 0
                        uvk5_c_field = _seq[(_fi + _nav) % len(_seq)]
                        if uvk5_c_field == 1:
                            uvk5_c_cursor = len(uvk5_c_mycall)
                        elif uvk5_c_field == 2 and uvk5_c_type == "message":
                            uvk5_c_cursor = len(uvk5_c_dest)
                        elif uvk5_c_field == 3:
                            uvk5_c_cursor = len(uvk5_c_text_msg if uvk5_c_type == "message"
                                                else uvk5_c_text_bln if uvk5_c_type == "bulletin"
                                                else uvk5_c_text_sts)
                        else:
                            uvk5_c_cursor = 0
                    elif uvk5_c_field == 0:                 # Typ selector: <-/-> cykl
                        if is_key_pressed(KEY_RIGHT) or is_key_pressed(KEY_LEFT):
                            _d = 1 if is_key_pressed(KEY_RIGHT) else -1
                            uvk5_c_type = _ctypes[(_ctypes.index(uvk5_c_type) + _d) % 3]
                    elif uvk5_c_field == 1:                 # Nadawca (MYCALL)
                        uvk5_c_mycall, uvk5_c_cursor, _e = _edit_str(uvk5_c_mycall, uvk5_c_cursor, "call", 9)
                    elif uvk5_c_field == 2:
                        if uvk5_c_type == "bulletin":       # numer biuletynu 0-9
                            c = get_char_pressed()
                            while c > 0:
                                if chr(c).isdigit(): uvk5_c_bulletin = chr(c); uvk5_c_cursor = 1
                                else: _e = "Use 0-9"
                                c = get_char_pressed()
                            if is_key_pressed(KEY_BACKSPACE): uvk5_c_bulletin = "0"
                        else:                               # odbiorca (message)
                            uvk5_c_dest, uvk5_c_cursor, _e = _edit_str(uvk5_c_dest, uvk5_c_cursor, "call", 9)
                    else:                                   # Tresc (per typ)
                        _bad = "|~" + ("{" if uvk5_c_type == "message" else "")
                        if uvk5_c_type == "message":
                            uvk5_c_text_msg, uvk5_c_cursor, _e = _edit_str(uvk5_c_text_msg, uvk5_c_cursor, "content", 67, _bad)
                        elif uvk5_c_type == "bulletin":
                            uvk5_c_text_bln, uvk5_c_cursor, _e = _edit_str(uvk5_c_text_bln, uvk5_c_cursor, "content", 67, _bad)
                        else:
                            uvk5_c_text_sts, uvk5_c_cursor, _e = _edit_str(uvk5_c_text_sts, uvk5_c_cursor, "content", 62, _bad)
                    if _e:
                        uvk5_c_err = _e; uvk5_c_err_t = _uk_now
                else:
                    if is_key_pressed(KEY_DOWN): uvk5_msg_scroll += 1
                    if is_key_pressed(KEY_UP):   uvk5_msg_scroll = max(0, uvk5_msg_scroll - 1)
                    if is_key_pressed(KEY_N):    # open the APRS editor in place of the RX list
                        uvk5_compose = True
                        if not uvk5_c_started:   # brand-new draft: focus the recipient so a
                            uvk5_c_started = True  # missing MYCALL never blocks getting started
                            uvk5_c_field = 3 if uvk5_c_type == "status" else 2
                            uvk5_c_cursor = 0
                        while get_char_pressed() > 0:   # drain so this 'n' never enters a field
                            pass
        if cluster_screen and not confirming and not _radio_top:      # cluster fleet screen
            _fn = bk.cluster_nodes()
            if cluster_overlay == "release":        # confirm: release node / whole fleet
                if is_key_pressed(KEY_R):
                    # Release ONLY the node whose MAC we captured when the prompt
                    # opened. If it dropped off the fleet meanwhile, cancel instead of
                    # releasing whatever row the index now points at.
                    if cluster_release_mac and any(n.get("mac") == cluster_release_mac for n in _fn):
                        bk.cluster_release(cluster_release_mac)
                    else:
                        bk.set_status("node gone - release cancelled")
                    cluster_overlay = None
                elif is_key_pressed(KEY_A):
                    bk.cluster_release_all(); cluster_overlay = None
            elif cluster_overlay == "export":       # QR of the fleet key — any of these closes it
                if is_key_pressed(KEY_E):
                    cluster_overlay = None
            else:
                if is_key_pressed(KEY_X):               # stop the fleet core (and close)
                    bk.stop_cluster(); cluster_screen = False
                elif is_key_pressed(KEY_A):             # adopt the first pending joiner
                    _cj = bk.cluster_joins()
                    if _cj: bk.cluster_accept(_cj[0])
                elif is_key_pressed(KEY_E):             # export the fleet key (QR + line) for a phone
                    cluster_overlay = "export"
                elif is_key_pressed(KEY_R) and _fn:     # release a node from the fleet (asks first)
                    cluster_release_mac = _fn[max(0, min(fleet_sel, len(_fn) - 1))].get("mac") or ""
                    cluster_overlay = "release"
                elif _fn:                               # select a node + pin its scan band
                    fleet_sel = max(0, min(fleet_sel, len(_fn) - 1))
                    if is_key_pressed(KEY_DOWN): fleet_sel = min(len(_fn) - 1, fleet_sel + 1)
                    if is_key_pressed(KEY_UP):   fleet_sel = max(0, fleet_sel - 1)
                    # LEFT/RIGHT cycle the selected node's manual channel band; AUTO hands
                    # it back to the brain's auto split.
                    if is_key_pressed(KEY_RIGHT): bk.cluster_cycle_band(_fn[fleet_sel].get("mac"), +1)
                    if is_key_pressed(KEY_LEFT):  bk.cluster_cycle_band(_fn[fleet_sel].get("mac"), -1)
        if (loot_screen and not data_screen and not _radio_top and is_key_pressed(KEY_D) and loot_detail is None
                and loot_preview is None and not confirming):
            data_screen = True   # password history
        # Loot nav only runs when LOOT is the top view: Captured Data (data_screen)
        # sits above it, so its keys must not drive the hidden session list.
        if loot_screen and not data_screen and not confirming and not _radio_top:  # loot nav (3 levels)
            if loot_adsb is not None:                                 # ADS-B tracks map
                _ids = sorted(loot_adsb["tracks"], key=lambda k: -len(loot_adsb["tracks"][k]["pts"]))
                if _ids:
                    if is_key_pressed(KEY_DOWN): loot_adsb_sel = min(len(_ids) - 1, loot_adsb_sel + 1)
                    if is_key_pressed(KEY_UP):   loot_adsb_sel = max(-1, loot_adsb_sel - 1)
                if is_key_pressed(KEY_C): loot_adsb_cov = not loot_adsb_cov
                if is_key_pressed(KEY_K) and loot_detail is not None and not loot_adsb_busy:
                    # KML export writes the whole track set — do it off the UI loop.
                    loot_adsb_busy = True; loot_adsb_msg = "exporting KML..."
                    _knm = loot_detail["name"]; _kdata = loot_adsb; _job = _adsb_job
                    def _kml_worker(nm=_knm, data=_kdata, job=_job):
                        kp = bk.adsb_export_kml(nm, data)
                        job.update(kind="kml", name=nm,
                                   msg=(("KML saved: " + kp) if kp else "KML export failed - see the terminal"),
                                   done=True)
                    threading.Thread(target=_kml_worker, daemon=True).start()
            elif loot_preview is not None:                            # L3: file preview
                _plen = len(loot_preview.get("lines", []))
                if is_key_pressed(KEY_DOWN): loot_preview_scroll += 1
                if is_key_pressed(KEY_UP):   loot_preview_scroll = max(0, loot_preview_scroll - 1)
                if is_key_pressed(KEY_PAGE_DOWN): loot_preview_scroll += 20
                if is_key_pressed(KEY_PAGE_UP):   loot_preview_scroll = max(0, loot_preview_scroll - 20)
            elif loot_detail is not None:                            # L2: session file list
                if is_key_pressed(KEY_X):        # delete THIS session (asks first)
                    confirm_del = loot_detail["name"]
                if is_key_pressed(KEY_A) and loot_detail["counts"].get("adsb") and not loot_adsb_busy:
                    # The track reader can parse up to 200k points — load in the
                    # background and show it only if we're still on this session.
                    loot_adsb_busy = True; loot_adsb_msg = "loading tracks..."
                    _anm = loot_detail["name"]; _job = _adsb_job
                    def _adsb_worker(nm=_anm, job=_job):
                        try:
                            data = bk.adsb_tracks(nm)
                        except Exception:
                            data = None
                        job.update(kind="load", name=nm, data=data, done=True)
                    threading.Thread(target=_adsb_worker, daemon=True).start()
                if loot_detail_files:
                    if is_key_pressed(KEY_DOWN): loot_detail_sel = min(len(loot_detail_files) - 1, loot_detail_sel + 1)
                    if is_key_pressed(KEY_UP):   loot_detail_sel = max(0, loot_detail_sel - 1)
                    if is_key_pressed(KEY_ENTER) and 0 <= loot_detail_sel < len(loot_detail_files):
                        loot_preview = bk.file_preview(loot_detail["name"],
                                                       loot_detail_files[loot_detail_sel]["name"])
                        loot_preview_scroll = 0
            else:                                                    # L1: session journal
                _slist = bk.sessions() or []
                if _slist:
                    if is_key_pressed(KEY_DOWN): loot_log_sel = min(len(_slist) - 1, loot_log_sel + 1)
                    if is_key_pressed(KEY_UP):   loot_log_sel = max(0, loot_log_sel - 1)
                    if is_key_pressed(KEY_X) and 0 <= loot_log_sel < len(_slist):
                        confirm_del = _slist[loot_log_sel]["name"]    # delete selected (asks first)
                    if is_key_pressed(KEY_ENTER) and 0 <= loot_log_sel < len(_slist):
                        loot_detail = _slist[loot_log_sel]
                        loot_detail_files = bk.session_files(loot_detail["name"])
                        loot_detail_sel = 0; loot_detail_scroll = 0
        _esc_now = is_key_pressed(KEY_ESCAPE)      # this frame closes something: no other action
        if radio_screen and not confirm_quit and not _esc_now:      # radio matrix keys
            _rr = bk.radio_rows()
            if _rr:
                radio_sel = max(0, min(radio_sel, len(_rr) - 1))
                if is_key_pressed(KEY_DOWN): radio_sel = (radio_sel + 1) % len(_rr)
                if is_key_pressed(KEY_UP):   radio_sel = (radio_sel - 1) % len(_rr)
                if (is_key_pressed(KEY_LEFT) or is_key_pressed(KEY_RIGHT)
                        or is_key_pressed(KEY_ENTER) or is_key_pressed(KEY_SPACE)):
                    _cap = _rr[radio_sel][0]
                    _new = bk.radio_cycle(_cap)
                    # host BLE (the uConsole's own CM5 Bluetooth) is experimental: it is
                    # allowed, but flag it so the player knows it still needs field testing.
                    if _cap == "ble" and _new == "host":
                        bk.radio_toast("Host BLE (CM5 Bluetooth) is experimental - please report how it scans")
            if is_key_pressed(KEY_R): bk.radio_detect_refresh()
        if maps_screen:                        # offline-maps manager keys
            _mn = len(maps_rows)
            if maps_confirm is None:
                if _mn:
                    if is_key_pressed(KEY_DOWN): maps_sel = (maps_sel + 1) % _mn
                    if is_key_pressed(KEY_UP):   maps_sel = (maps_sel - 1) % _mn
                if is_key_pressed(KEY_R):
                    maps_fetch_catalog(); maps_refresh(); maps_msg = ("refreshing...", True)
                if _mn and (is_key_pressed(KEY_ENTER) or is_key_pressed(KEY_SPACE)):
                    _row = maps_rows[maps_sel]; _pid = _row["id"]
                    _d = maps_dl.get(_pid)
                    if _d and _d.alive():
                        _d.cancel(); maps_msg = ("canceling %s..." % _pid, True)
                    elif _row["status"] in ("available", "partial") and _row.get("entry"):
                        import watchdogs.wmp_download as _wd
                        _app = os.environ.get("WDGO_APP_DIR") or _ROOT
                        maps_dl[_pid] = _wd.Download(_app, _row["entry"]).start()
                        maps_msg = ("downloading %s" % _row["name"], True); maps_refresh()
                    elif _row["status"] == "soon":
                        maps_msg = ("%s not downloadable yet (no host URL)" % _row["name"], False)
                    elif _row["status"] == "installed":
                        maps_msg = ("%s already installed" % _row["name"], True)
                if _mn and is_key_pressed(KEY_X):
                    _row = maps_rows[maps_sel]
                    if _row["status"] in ("installed", "partial") and _row.get("dirname"):
                        maps_confirm = _row["dirname"]
                    else:
                        maps_msg = ("nothing to delete", False)
            else:                              # delete confirm
                if is_key_pressed(KEY_Y):
                    import watchdogs.wmp_download as _wd
                    _app = os.environ.get("WDGO_APP_DIR") or _ROOT
                    _ok, _m = _wd.delete_pack(_app, maps_confirm)
                    maps_msg = (_m, _ok); maps_confirm = None; maps_refresh()
                elif is_key_pressed(KEY_N):
                    maps_confirm = None
        if mon_screen:                         # take a finished background inventory read
            _inv = bk.monitor_inventory()
            if _inv[0] != mon_inv_ver:
                _old_cards = mon_cards
                mon_inv_ver, mon_cards, mon_iw = _inv[0], _inv[1], _inv[2]
                mon_sel = max(0, min(mon_sel, len(mon_cards) - 1))
                if mon_prepick and not _inv[3]:   # the first finished read after opening
                    mon_prepick = False
                    if not mon_pick and not bk.monitor_active():
                        _pref = bk.monitor_preferred(mon_cards)
                        _pc = next((c for c in mon_cards if c["phy"] == _pref.get("phy")), None) \
                            if _pref.get("phy") else None
                        if _pc is not None and bk.monitor_pick_check(_pc)[0]:
                            mon_pick.add((_pc["phy"], _pc.get("mac", "")))
                # a card back on another phy (re-plug / a switch) keeps its pick and pin when
                # exactly one card has its full identity; a pin of an absent card is parked
                bk.monitor_remap(_old_cards, mon_cards, mon_pick, mon_pin_mode, mon_pin_key, mon_pin_parked,
                                 mon_pick_bound)
                _byphy = {c["phy"]: c for c in mon_cards}
                if not bk.monitor_active():    # keep only picks that are still pickable now
                    _ok_now = {(c["phy"], c.get("mac", "")) for c in mon_cards
                               if bk.monitor_pick_check(c)[0]}
                    mon_pick.intersection_update(_ok_now)
                for _ph in [p for p in mon_pin_mode if not _mon_pin_nums(_byphy[p], mon_pin_mode[p])]:
                    mon_pin_mode.pop(_ph, None); mon_pin_key.pop(_ph, None)
                    mon_msg = "pin on %s cleared - that band has no tunable channel now" % _ph
                    mon_msg_t = t; mon_msg_col = WARN; mon_msg_dur = 4.0
            _now_active = bk.monitor_active()  # test just finished -> re-read so LINK/list is current
            if mon_was_active and not _now_active:
                bk.monitor_refresh()
            mon_was_active = _now_active
            _swst = bk.monitor_switch_status()  # a finished card-switch: show its result once (~6 s)
            _sw_now = bool(_swst.get("step"))
            if mon_sw_active and not _sw_now and _swst.get("result"):
                mon_msg = _swst["result"]; mon_msg_t = t
                mon_msg_col = SUCCESS if _swst.get("ok") else WARN; mon_msg_dur = 6.0
            mon_sw_active = _sw_now
            _drv = bk.monitor_driver_result()  # a NEW driver-load result -> show it longer
            if _drv[0] != mon_drv_seq:
                mon_drv_seq = _drv[0]
                if _drv[2]:
                    mon_msg = _drv[2]; mon_msg_t = t
                    mon_msg_col = SUCCESS if _drv[1] else WARN; mon_msg_dur = 8.0
        if mon_screen and not confirm_quit and mon_confirm is None and not _esc_now:  # monitor TEST keys
            _mon_run = bk.monitor_active()         # test running/starting/restoring
            if mon_cards:                          # cursor moves with UP/DOWN (scroll follows in draw)
                mon_sel = max(0, min(mon_sel, len(mon_cards) - 1))
                if is_key_pressed(KEY_DOWN): mon_sel = min(len(mon_cards) - 1, mon_sel + 1)
                if is_key_pressed(KEY_UP):   mon_sel = max(0, mon_sel - 1)
            _cur = mon_cards[mon_sel] if 0 <= mon_sel < len(mon_cards) else None
            # the backend is the single rule for whether a card may be picked, and why not
            _pick_ok, _pick_why = bk.monitor_pick_check(_cur) if _cur is not None else (False, "")
            # [SPACE] pick and [P] pin edit the TARGET set - allowed even while a test
            # runs (the radios are untouched until [ENTER] switches to the new set)
            if is_key_pressed(KEY_SPACE) and _cur is not None:  # toggle the pick on the cursor card
                _pk = (_cur["phy"], _cur.get("mac", ""))
                if _pk in mon_pick:            # a picked card is ALWAYS un-pickable
                    mon_pick.discard(_pk); mon_pick_bound.discard(_pk)
                elif _pick_ok:
                    mon_pick.add(_pk)
                    if not _mon_unique_key(_cur):  # a twin shares its identity: bind to this plug
                        mon_pick_bound.add(_pk)
                else:                          # not pickable: show the card's own reason
                    mon_msg = _pick_why or "this card can't be picked"; mon_msg_t = t
                    mon_msg_col = WARN; mon_msg_dur = 4.0
            if is_key_pressed(KEY_P) and _cur is not None:  # pin the cursor card: auto -> 2.4 -> 5 -> auto
                _cyc = {None: "2.4", "2.4": "5", "5": None}
                _nm = _cyc.get(mon_pin_mode.get(_cur["phy"]))
                while _nm is not None and not _mon_pin_nums(_cur, _nm):
                    _nm = _cyc.get(_nm)        # a band this card cannot tune is never offered
                _grp = sum(1 for c in mon_cards if c["phy"] != _cur["phy"]
                           and (c["phy"], c.get("mac", "")) in mon_pick
                           and mon_pin_mode.get(c["phy"]) == _nm)
                if _nm is None and not (_mon_pin_nums(_cur, "2.4") or _mon_pin_nums(_cur, "5")):
                    mon_msg = "this card has no tunable channel to pin"; mon_msg_t = t
                    mon_msg_col = WARN; mon_msg_dur = 4.0
                elif _nm is not None and _grp >= chplan.MAX_PIN_GROUP:
                    mon_msg = "at most %d cards can share %s GHz" % (chplan.MAX_PIN_GROUP, _nm)
                    mon_msg_t = t; mon_msg_col = WARN; mon_msg_dur = 4.0
                elif _nm is None:
                    mon_pin_mode.pop(_cur["phy"], None)
                else:
                    mon_pin_mode[_cur["phy"]] = _nm
                    mon_pin_key[_cur["phy"]] = _mon_unique_key(_cur)   # None = bound to this plug
            if _mon_run:
                # while the test runs the radios are busy: band/dwell/[D]/[R]/[W] are locked
                # (the TARGET picks/pins can still be edited, then [ENTER] switches)
                if (is_key_pressed(KEY_B) or is_key_pressed(KEY_LEFT) or is_key_pressed(KEY_RIGHT)
                        or is_key_pressed(KEY_D) or is_key_pressed(KEY_W)):
                    mon_msg = "test running - edit the picked set, then [ENTER] to switch"; mon_msg_t = t
                    mon_msg_col = WARN; mon_msg_dur = 4.0
                if is_key_pressed(KEY_R):      # re-read the cards (read-only): a newly plugged
                    bk.monitor_refresh()       # card becomes pickable for a switch
            else:
                if is_key_pressed(KEY_B):          # cycle band 2.4 -> 5 -> both
                    _mb = (chplan.BAND_24, chplan.BAND_5, chplan.BAND_BOTH)
                    mon_band = _mb[(_mb.index(mon_band) + 1) % len(_mb)]
                # arrows only: +/- are the global map zoom and would act twice here
                if is_key_pressed(KEY_RIGHT): mon_dwell = chplan.clamp_dwell(mon_dwell + 50)
                if is_key_pressed(KEY_LEFT):  mon_dwell = chplan.clamp_dwell(mon_dwell - 50)
                if is_key_pressed(KEY_D):      # load a driver for a NO DRIVER card
                    _offer = bk.monitor_driver_offer(_cur) if _cur is not None else None
                    if _offer is not None:     # (model, module) -> shown in the confirm modal
                        mon_confirm = ("driver", (_cur.get("usb_port", ""), _cur.get("usb_id", "")), _offer)
                    else:
                        mon_msg = "[D] only loads a driver for a NO DRIVER card"; mon_msg_t = t
                        mon_msg_col = WARN; mon_msg_dur = 4.0
                if is_key_pressed(KEY_R):      # drop the last result + re-scan (background)
                    bk.monitor_clear_outcome(); bk.monitor_refresh()
                if is_key_pressed(KEY_W):      # choose whether the NEXT test writes APs to wardrive
                    _why = bk.monitor_set_rx(not bk.monitor_rx_wanted())
                    if _why:                   # refused (only while a test runs -> frozen)
                        mon_msg = _why; mon_msg_t = t
                        mon_msg_col = WARN; mon_msg_dur = 4.0
            if is_key_pressed(KEY_X):          # forget the preferred host card (asks first)
                if bk.monitor_preferred(mon_cards).get("set"):
                    mon_confirm = ("clearpref", None)
                else:
                    mon_msg = "no preferred card set"; mon_msg_t = t
                    mon_msg_col = WARN; mon_msg_dur = 4.0
            # cards/pins pickable now -> how many would really start, and does the TARGET
            # differ from the running set (-> a switch rather than a fresh start)
            _npick = sum(1 for c in mon_cards
                         if (c["phy"], c.get("mac", "")) in mon_pick and bk.monitor_pick_check(c)[0])
            _rk = bk.monitor_running_key()     # the set the RUNNING test really uses (backend)
            _differs = (_rk is not None and (_mon_target_key() != _rk or bk.monitor_running_degraded()))
            if is_key_pressed(KEY_S):          # start / stop the monitor test
                if _mon_run:
                    bk.monitor_stop()          # stop at once, no confirm
                elif mon_pick:                 # ask before touching radios; the dialog FREEZES the set
                    mon_confirm = ("start", bk.monitor_power_note(_npick), _mon_frozen())
                else:
                    mon_msg = "pick a card with [SPACE] first"; mon_msg_t = t
                    mon_msg_col = WARN; mon_msg_dur = 4.0
            elif is_key_pressed(KEY_ENTER):    # at rest = [S] start; while running = switch cards
                if _mon_run:
                    if _differs and mon_pick:
                        mon_confirm = ("switch", bk.monitor_power_note(_npick),
                                       sorted(bk.monitor_status().get("cards", {})),
                                       sorted(p for p, _m in mon_pick), _mon_frozen())
                    elif _differs:             # the target is empty
                        mon_msg = "pick a card with [SPACE] first"; mon_msg_t = t
                        mon_msg_col = WARN; mon_msg_dur = 4.0
                elif mon_pick:
                    mon_confirm = ("start", bk.monitor_power_note(_npick), _mon_frozen())
                else:
                    mon_msg = "pick a card with [SPACE] first"; mon_msg_t = t
                    mon_msg_col = WARN; mon_msg_dur = 4.0
        if wl_screen and not confirm_quit:         # whitelist editor keys
            wl_e = bk.wl_entries()
            if wl_scan:
                wl_n = bk.networks()
                if is_key_pressed(KEY_DOWN): wl_scan_sel = min(max(0, len(wl_n) - 1), wl_scan_sel + 1)
                if is_key_pressed(KEY_UP):   wl_scan_sel = max(0, wl_scan_sel - 1)
                if is_key_pressed(KEY_ENTER) and 0 <= wl_scan_sel < len(wl_n):
                    nn = wl_n[wl_scan_sel]; bk.wl_add("wifi", nn.bssid, nn.ssid or "<hidden>")
            else:
                if is_key_pressed(KEY_DOWN) and wl_e: wl_sel = min(len(wl_e) - 1, wl_sel + 1)
                if is_key_pressed(KEY_UP):   wl_sel = max(0, wl_sel - 1)
                if is_key_pressed(KEY_D) and wl_e:
                    bk.wl_remove(wl_sel); wl_sel = max(0, min(wl_sel, len(bk.wl_entries()) - 1))
                if is_key_pressed(KEY_S) or is_key_pressed(KEY_A):
                    wl_scan = True; wl_scan_sel = 0
        if mc_region_screen and not confirm_quit:  # MeshCore region picker keys
            regs = bk.mc_regions()
            if is_key_pressed(KEY_DOWN): mc_region_sel = min(len(regs) - 1, mc_region_sel + 1)
            if is_key_pressed(KEY_UP):   mc_region_sel = max(0, mc_region_sel - 1)
            if is_key_pressed(KEY_ENTER) and 0 <= mc_region_sel < len(regs):
                bk.mc_set_region(regs[mc_region_sel][0]); mc_region_screen = False
        if mesh_screen and not confirm_quit and mesh_name_edit:   # editing owner name
            _ch = get_char_pressed()
            while _ch > 0:
                if 32 <= _ch < 127 and len(mesh_name_buf) < 39: mesh_name_buf += chr(_ch)
                _ch = get_char_pressed()
            if is_key_pressed(KEY_BACKSPACE): mesh_name_buf = mesh_name_buf[:-1]
            if is_key_pressed(KEY_ENTER):
                bk.mt_set_name(mesh_name_buf.strip()); mesh_name_edit = False
        elif mesh_screen and not confirm_quit:      # LoRa Mesh picker keys
            _mt = (mesh_pick == "meshtastic")
            _rows = ["stack", "region"] + (["preset", "name"] if _mt else []) + ["start"]
            mesh_sel = max(0, min(mesh_sel, len(_rows) - 1))
            if is_key_pressed(KEY_DOWN): mesh_sel = min(len(_rows) - 1, mesh_sel + 1)
            if is_key_pressed(KEY_UP):   mesh_sel = max(0, mesh_sel - 1)
            _cur = _rows[mesh_sel]
            _step = 1 if is_key_pressed(KEY_RIGHT) else (-1 if is_key_pressed(KEY_LEFT) else 0)
            if _cur == "stack" and _step:
                mesh_pick = "meshcore" if mesh_pick == "meshtastic" else "meshtastic"
            elif _cur == "region" and _step:
                _ks = [r[0] for r in (bk.mt_regions() if _mt else bk.mc_regions())]
                _ck = bk.mt_region_current() if _mt else bk.mc_region_current()
                _i = (_ks.index(_ck) if _ck in _ks else 0)
                _nk = _ks[(_i + _step) % len(_ks)]
                (bk.mt_set_region if _mt else bk.mc_set_region)(_nk)
            elif _cur == "preset" and _step:
                _ks = [r[0] for r in bk.mt_presets()]; _ck = bk.mt_preset_current()
                _i = (_ks.index(_ck) if _ck in _ks else 0)
                bk.mt_set_preset(_ks[(_i + _step) % len(_ks)])
            elif _cur == "name" and is_key_pressed(KEY_ENTER):
                mesh_name_edit = True; mesh_name_buf = bk.mt_name() or ""
            elif _cur == "start" and is_key_pressed(KEY_ENTER):
                bk.start_mesh(mesh_pick)
                mesh_screen = False
                msg_screen = "mesh"; msg_buf = ""; msg_scroll = 0; mc_contacts_panel = False
                msg_sel = None; msg_reply_entry = None
        if comp_screen and not confirm_quit:       # companion screen keys
            fmenu = [("SubGHz Scan 433 MHz", lambda: bk.flipper_subghz(433920000)),
                     ("SubGHz Scan 868 MHz", lambda: bk.flipper_subghz(868350000)),
                     ("SubGHz RAW 433",      lambda: bk.flipper_subghz(433920000, True)),
                     ("Device Info",         lambda: bk.flipper_send("info device")),
                     ("NFC Detect",          lambda: bk.flipper_send("nfc detect"))]
            smenu = [("Read / Scan",     lambda: bk.subghz_cmd("scan")),
                     ("Record RAW",      lambda: bk.subghz_cmd("rx")),
                     ("Freq Analyzer",   lambda: bk.subghz_cmd("analyzer")),
                     ("Save to SD",      lambda: bk.subghz_cmd("save")),
                     ("Status",          lambda: bk.subghz_cmd("status")),
                     ("Stop",            lambda: bk.subghz_cmd("stop"))]
            wmenu = [("Status", "status"), ("Compass", "compass"), ("Haptic", "haptic"),
                     ("WiFi Recon", "wifi_scan"), ("BLE Recon", "ble_scan"),
                     ("NFC Scan", "nfc_scan"), ("LoRa Start", "lora_start"), ("Disconnect", "_disc")]
            if comp_screen == "flipper":
                if is_key_pressed(KEY_DOWN): comp_sel = min(len(fmenu) - 1, comp_sel + 1)
                if is_key_pressed(KEY_UP):   comp_sel = max(0, comp_sel - 1)
                if is_key_pressed(KEY_ENTER): fmenu[comp_sel][1]()
                if is_key_pressed(KEY_X): bk.flipper_stop()
            elif comp_screen == "subghz":
                if is_key_pressed(KEY_DOWN): comp_sel = min(len(smenu) - 1, comp_sel + 1)
                if is_key_pressed(KEY_UP):   comp_sel = max(0, comp_sel - 1)
                if is_key_pressed(KEY_ENTER): smenu[comp_sel][1]()
                if is_key_pressed(KEY_X): bk.subghz_cmd("stop")
            elif comp_screen == "mitm":
                ifs = bk.mitm_ifaces()
                sig = tuple(n for n, _ in ifs)
                comp_sel = max(0, min(comp_sel, len(ifs) - 1)) if ifs else 0
                if is_key_pressed(KEY_DOWN): comp_sel = min(max(0, len(ifs) - 1), comp_sel + 1)
                if is_key_pressed(KEY_UP):   comp_sel = max(0, comp_sel - 1)
                if is_key_pressed(KEY_S) and ifs and not bk.mitm_running():
                    # Interface vanished / list reshuffled -> never start on whatever row
                    # the index now lands on; make the player re-confirm the visible pick.
                    if sig != mitm_ifaces_sig:
                        bk.set_status("interface list changed - check the selection, press S again")
                    else:
                        bk.mitm_start(ifs[comp_sel][0])
                if is_key_pressed(KEY_X): bk.mitm_stop()
                mitm_ifaces_sig = sig
            elif comp_screen == "watch":
                if bk.watch_pin_requested():
                    c = get_char_pressed()
                    while c > 0:
                        if 48 <= c <= 57 and len(watch_pin) < 6: watch_pin += chr(c)
                        c = get_char_pressed()
                    if is_key_pressed(KEY_BACKSPACE): watch_pin = watch_pin[:-1]
                    if is_key_pressed(KEY_ENTER) and watch_pin:
                        bk.watch_provide_pin(int(watch_pin)); watch_pin = ""
                elif bk.watch_connected():
                    if is_key_pressed(KEY_DOWN): comp_sel = min(len(wmenu) - 1, comp_sel + 1)
                    if is_key_pressed(KEY_UP):   comp_sel = max(0, comp_sel - 1)
                    if is_key_pressed(KEY_ENTER):
                        wc = wmenu[comp_sel][1]
                        if wc == "_disc": bk._mgrs.get("watch") and bk._mgrs["watch"].disconnect()
                        else: bk.watch_send(wc)
                else:
                    res = bk.watch_results()
                    if is_key_pressed(KEY_R): bk.watch_scan()
                    if is_key_pressed(KEY_DOWN): comp_sel = min(max(0, len(res) - 1), comp_sel + 1)
                    if is_key_pressed(KEY_UP):   comp_sel = max(0, comp_sel - 1)
                    if is_key_pressed(KEY_ENTER) and 0 <= comp_sel < len(res):
                        addr = res[comp_sel][0] if isinstance(res[comp_sel], (list, tuple)) else res[comp_sel].get("address", "")
                        bk.watch_connect(addr)
            elif comp_screen == "devices":
                _air = bk.air_log()
                if menu_open:
                    pass                       # the keys belong to the menu
                elif air_wipe:
                    if is_key_pressed(KEY_Y):
                        air_wipe = False; air_rows = []; air_rows_t = 0.0
                        bk.set_status("device log is empty" if _air and _air.forget() else "device log: write error")
                    elif is_key_pressed(KEY_N): air_wipe = False
                elif air_addr is not None:
                    if _air: air_addr = _air.current(air_addr)   # it may have changed its address
                    _d = _air.live.get(air_addr) if _air else None
                    if is_key_pressed(KEY_H) and _d is not None: air_hunt = not air_hunt
                    if is_key_pressed(KEY_R): bk.air_ring(_d)
                    for _k, _w in ((KEY_W, "watch"), (KEY_I, "ignore")):
                        if is_key_pressed(_k) and _air:
                            _air.pick(air_addr, "" if _air.picks.get(air_addr) == _w else _w)
                else:
                    if is_key_pressed(KEY_RIGHT) or is_key_pressed(KEY_LEFT):
                        air_tab = (air_tab + (1 if is_key_pressed(KEY_RIGHT) else -1)) % 3
                        comp_sel = 0; air_rows = []; air_rows_t = 0.0
                    if is_key_pressed(KEY_O): bk.air_toggle()
                    if is_key_pressed(KEY_P): bk.air_popups_toggle()
                    if is_key_pressed(KEY_C) and air_tab == 2: air_wipe = True
                    if air_tab == 0:
                        # the cursor stays on its device while the order changes
                        _was = air_rows[comp_sel].addr if air_rows and comp_sel < len(air_rows) else None
                        air_rows = bk.air_devices()
                        if _was and comp_sel:
                            comp_sel = next((_i for _i, _d in enumerate(air_rows) if _d.addr == _was), comp_sel)
                    elif _air and (not air_rows_t or t - air_rows_t > (5.0 if air_tab == 1 else 30.0)):
                        air_rows_t = t
                        air_rows = _air.events() if air_tab == 1 else _air.history()
                    if is_key_pressed(KEY_DOWN): comp_sel += 1
                    if is_key_pressed(KEY_UP): comp_sel -= 1
                    comp_sel = max(0, min(comp_sel, len(air_rows) - 1))
                    if is_key_pressed(KEY_ENTER) and air_rows:
                        _r = air_rows[comp_sel]
                        air_addr = _r.addr if air_tab == 0 else _r[1] if air_tab == 1 else _r[0]
                        air_hunt = False
            elif comp_screen == "gameupd":
                gl = bk.game_update_info()
                if is_key_pressed(KEY_DOWN): comp_scroll += 1      # scroll changelog
                if is_key_pressed(KEY_UP):   comp_scroll = max(0, comp_scroll - 1)
                if is_key_pressed(KEY_ENTER) and not gl[1]:
                    if bk.game_update_available(): bk.game_update_run()
                    else: bk.check_game_update()
                if is_key_pressed(KEY_R) and not gl[1]:            # R = reinstall deps into the venv
                    bk.game_reinstall_run()
        if flash_screen and not confirm_quit:      # flash board picker keys
            fboards = bk.flash_boards()
            if not bk.flash_busy():
                if is_key_pressed(KEY_DOWN): flash_sel = min(len(fboards) - 1, flash_sel + 1)
                if is_key_pressed(KEY_UP):   flash_sel = max(0, flash_sel - 1)
                if is_key_pressed(KEY_ENTER) and 0 <= flash_sel < len(fboards):
                    bk.flash_start(fboards[flash_sel][0])
        # Tab toggles the menu, but NOT over a text field, the flash dialog, a
        # confirmation or the radio screens — opening the menu under them let B cut
        # USB power and R reboot the ESP32 while their own B/R keys were meant.
        if (is_key_pressed(KEY_TAB) and not et_screen and not msg_screen and not data_screen
                and not flash_screen and not radio_screen and not mon_screen and not maps_screen and not confirming):
            menu_open = not menu_open
        if cluster_drill and not confirm_quit and not menu_open and not _radio_top:
            _dp = clusters[cluster_sel]["points"] if 0 <= cluster_sel < len(clusters) else []
            if is_key_pressed(KEY_DOWN): cluster_scroll = min(max(0, len(_dp) - 1), cluster_scroll + 1)
            if is_key_pressed(KEY_UP):   cluster_scroll = max(0, cluster_scroll - 1)
        if data_screen and not confirm_quit:
            if is_key_pressed(KEY_TAB) or is_key_pressed(KEY_LEFT) or is_key_pressed(KEY_RIGHT):
                data_tab = 1 - data_tab; data_scroll = 0      # switch Evil Twin <-> WPA-sec
            if is_key_pressed(KEY_DOWN): data_scroll += 1
            if is_key_pressed(KEY_UP):   data_scroll = max(0, data_scroll - 1)
        if scan_modal and not confirm_quit:
            if is_key_pressed(KEY_DOWN): scan_modal_scroll += 1
            if is_key_pressed(KEY_UP):   scan_modal_scroll = max(0, scan_modal_scroll - 1)
        if is_key_pressed(KEY_ESCAPE):
            if dep_prompt is not None:        # cancel a module-enable prompt FIRST, don't quit
                dep_prompt = None
            elif cluster_overlay is not None:   # a fleet-screen modal (release/export) eats ESC first
                cluster_overlay = None
            elif mon_confirm is not None:     # cancel a monitor Y/N prompt before closing its screen
                mon_confirm = None
            elif confirm_del is not None:     # cancel a pending session delete first
                confirm_del = None
            elif scan_modal:
                if scan_modal == "airtag":   # fully end the continuous AirTag scan
                    bk.send("stop"); bk.set_mode("idle")
                    scanning = False; running_keys.discard("bt_airtag")
                    bk.set_status("AirTag scan stopped")
                scan_modal = None
            elif comp_screen == "devices" and (air_wipe or air_addr is not None):
                if air_wipe: air_wipe = False
                elif air_hunt: air_hunt = False
                else: air_addr = None
            elif comp_screen:
                if comp_screen == "extra" and active_extra is not None:
                    _hub_changed = bool(getattr(active_extra, "changed", False))
                    try:
                        active_extra.close()
                    except Exception:
                        pass
                    active_extra = None
                    if _hub_changed:      # the hub installed/removed something -> refresh EXTRAS
                        dispatch(("r", "Rescan", "_extra_rescan", "_extra_rescan", None))
                comp_screen = None
            elif mesh_screen:
                if mesh_name_edit: mesh_name_edit = False
                else: mesh_screen = False
            elif mc_region_screen:
                mc_region_screen = False
            elif data_screen:
                data_screen = False
            elif maps_screen:
                if maps_confirm is not None: maps_confirm = None
                else: maps_screen = False
            elif flash_screen and not bk.flash_busy():
                flash_screen = False
            elif radio_screen:
                radio_screen = False
            elif mon_screen:
                mon_screen = False
            elif wl_screen:
                if wl_scan: wl_scan = False
                else: wl_screen = False
            elif cluster_drill:
                cluster_drill = False
            elif cluster_sel >= 0:
                cluster_sel = -1; cluster_sel_key = None   # drop the pinned cell too
            elif prox_screen:
                prox_screen = False
            elif uvk5_screen:
                # ESC backs out of sub-states first (compose editor / edit / preset
                # list), then the screen itself. Closing does NOT change the radio mode.
                if uvk5_compose:
                    uvk5_compose = False   # save the draft (state persists), back to RX list
                elif uvk5_edit:
                    uvk5_edit = False
                elif uvk5_preset_focus:
                    uvk5_preset_focus = False
                else:
                    uvk5_screen = False
            elif cluster_screen:
                cluster_screen = False
                if bk.cluster_active():
                    bk.set_status("fleet still running in background - SNIFF > Cluster Wardrive to reopen, [X] or S to stop")
            elif pair_screen:
                pair_screen = False; bk.pair_cancel()
            elif loot_adsb is not None:
                loot_adsb = None
            elif loot_preview is not None:
                loot_preview = None
            elif loot_detail is not None:
                loot_detail = None
            elif loot_screen:
                loot_screen = False
            elif msg_screen:
                # #general: peel reply, then selection, then close the screen.
                # mesh/meshcore never set these, so they close in one Esc.
                if msg_screen not in ("meshcore", "mesh") and msg_reply_entry is not None:
                    msg_reply_entry = None
                elif msg_screen not in ("meshcore", "mesh") and msg_sel is not None:
                    msg_sel = None
                else:
                    msg_screen = None; bk.set_status("")
                    msg_sel = None; msg_reply_entry = None
            elif et_screen == "portal" and et_mode == "twin":
                et_screen = "net"                       # back to the net picker
            elif et_screen:
                et_screen = None; et_pending = False; bk.set_status("cancelled")
            elif confirm_restore: confirm_restore = False
            elif confirm_quit: confirm_quit = False
            elif input_mode: input_mode = None; input_item = None; input_buf = ""
            elif menu_open: menu_open = False
            else:
                confirm_quit = True
                quit_modules = bk.active_modules()          # snapshot for the prompt
                _qe = bk.entry_rails(); _qc = bk.rail_status()
                # only rails read as a real True/False on both sides count ("?" = unknown)
                quit_can_restore = bool(_qe and _qc and any(
                    isinstance(_qc.get(k), bool) and isinstance(_qe.get(k), bool)
                    and _qc.get(k) != _qe.get(k) for k in ("gps", "lora", "sdr")))
        if confirm_quit:
            if bk.flash_busy():
                if is_key_pressed(KEY_Y) or is_key_pressed(KEY_L) or is_key_pressed(KEY_R):
                    bk.set_status("flashing ESP32 - cannot quit until it finishes")
                if is_key_pressed(KEY_N): confirm_quit = False
            else:
                if is_key_pressed(KEY_Y):                    # turn modules off, then quit
                    quit_mode = "off"
                    if bk.quit_ok(): break
                    confirm_quit = False
                if quit_modules and is_key_pressed(KEY_L):   # leave modules running, quit
                    quit_mode = "leave"
                    if bk.quit_ok(): break
                    confirm_quit = False
                if quit_can_restore and is_key_pressed(KEY_R):  # restore pre-launch, quit
                    quit_mode = "restore"
                    if bk.quit_ok(): break
                    confirm_quit = False
                if is_key_pressed(KEY_N): confirm_quit = False
        if confirm_restore:
            if is_key_pressed(KEY_Y): confirm_restore = False; bk.import_userdata()
            if is_key_pressed(KEY_N): confirm_restore = False
        if confirm_del is not None:
            if is_key_pressed(KEY_Y):
                ok, msg = bk.delete_session(confirm_del)
                bk.set_status(msg)
                if ok and loot_detail is not None and loot_detail.get("name") == confirm_del:
                    loot_detail = None; loot_detail_files = []
                confirm_del = None
                _ss = bk.sessions() or []
                loot_log_sel = max(0, min(loot_log_sel, len(_ss) - 1))
            if is_key_pressed(KEY_N): confirm_del = None
        if mon_confirm is not None:           # multi-card monitor start / switch / driver / pref (Y/N)
            if is_key_pressed(KEY_Y):
                if mon_confirm[0] in ("start", "switch"):
                    # exactly the set the dialog showed (frozen when it opened); the
                    # power gate is decided by the backend NOW, not by the old reading
                    _fz = mon_confirm[-1]
                    if _fz != _mon_frozen():
                        mon_msg = "the card list changed meanwhile - check it and confirm again"
                        mon_msg_t = t; mon_msg_col = WARN; mon_msg_dur = 5.0
                    else:
                        _fp, _fpins, _fb, _fband, _fdw = _fz
                        if mon_confirm[0] == "start":
                            _why = bk.monitor_start(list(_fp), _fband, _fdw, pins=dict(_fpins), bound=set(_fb))
                        else:
                            _why = bk.monitor_switch(list(_fp), _fband, _fdw, pins=dict(_fpins), bound=set(_fb))
                        if _why:                   # non-empty = the reason (power, a card ...)
                            mon_msg = _why; mon_msg_t = t; mon_msg_col = WARN; mon_msg_dur = 5.0
                elif mon_confirm[0] == "clearpref":
                    bk.monitor_clear_pref()
                    mon_msg = "preferred host card forgotten"; mon_msg_t = t
                    mon_msg_col = SUCCESS; mon_msg_dur = 4.0
                elif mon_confirm[0] == "driver":
                    bk.monitor_load_driver(*mon_confirm[1])
                mon_confirm = None
            if is_key_pressed(KEY_N): mon_confirm = None
        if dep_prompt:
            if is_key_pressed(KEY_Y):
                _dp_item, _dp_kind = dep_prompt[0], dep_prompt[1]
                dep_prompt = None
                bk.enable_module(_dp_kind)
                if bk.module_ready(_dp_kind) or not bk.aio_present():   # no AIO: nothing to confirm
                    dispatch(_dp_item)      # module now powered -> open the addon
                else:
                    bk.set_status("%s did not power up - see the terminal" % _dp_kind.upper())
            if is_key_pressed(KEY_N):
                dep_prompt = None
        items = TABS[tab][2]

        # Evil Twin: auto-open the network picker once a scan returns targets
        if et_pending and bk.networks() and not (radio_screen or mon_screen):   # waits for ESC
            et_pending = False; et_screen = "net"; et_sel = 0; et_selected = set()
            scanning = False; bk.set_status("pick target network(s)")

        if msg_screen and not confirm_quit:
            _ctrl_down = is_key_down(KEY_LEFT_CONTROL) or is_key_down(KEY_RIGHT_CONTROL)
            ch = get_char_pressed()
            while ch > 0:
                # Skip printable chars while Ctrl is held so shortcut letters
                # (^T/^A/^O/^R) never leak into the message buffer.
                if 32 <= ch < 127 and len(msg_buf) < 120 and not _ctrl_down:
                    msg_buf += chr(ch)
                ch = get_char_pressed()
            if is_key_pressed(KEY_BACKSPACE): msg_buf = msg_buf[:-1]
            if msg_screen in ("meshcore", "mesh"):
                # mesh/meshcore keep the plain line-scroll model (UNCHANGED).
                if is_key_pressed(KEY_UP):   msg_scroll += 1
                if is_key_pressed(KEY_DOWN): msg_scroll = max(0, msg_scroll - 1)
            else:
                # #general: arrows move an ENTRY cursor (msg_sel) over wd_log.
                # None = live tail. UP from the tail grabs the newest entry;
                # DOWN past the newest drops back to the tail. The render block
                # derives msg_scroll so the selected entry stays visible.
                _wdn = len(bk.wd_log)
                if is_key_pressed(KEY_UP) and _wdn:
                    msg_sel = _wdn - 1 if msg_sel is None else max(0, msg_sel - 1)
                if is_key_pressed(KEY_DOWN) and msg_sel is not None:
                    msg_sel = None if msg_sel >= _wdn - 1 else msg_sel + 1
                # Ctrl+N: insert "@<real author> " of the selected entry (120 cap).
                if _ctrl_down and is_key_pressed(KEY_N) and msg_sel is not None:
                    _nlog = bk.wd_log                 # bind once (net thread may rebind)
                    if 0 <= msg_sel < len(_nlog):
                        _ne = _nlog[msg_sel]
                        if _ne[2] in ("in", "out"):   # mention channel entries only
                            _nauth = _wd_author(_ne)
                            if _nauth:
                                _nins = "@" + _nauth + " "
                                if len(msg_buf) + len(_nins) <= 120:
                                    msg_buf += _nins
            if msg_screen in ("meshcore", "mesh") and is_key_pressed(KEY_TAB):
                mc_contacts_panel = not mc_contacts_panel   # nodes/contacts panel
            if msg_screen == "mesh" and (is_key_pressed(KEY_LEFT) or is_key_pressed(KEY_RIGHT)):
                _mstep = 1 if is_key_pressed(KEY_RIGHT) else -1   # quick band switch
                _mmt = bk.mesh_stack() == "meshtastic"
                _mks = [r[0] for r in (bk.mt_regions() if _mmt else bk.mc_regions())]
                _mck = bk.mt_region_current() if _mmt else bk.mc_region_current()
                if _mks:
                    _mi = (_mks.index(_mck) if _mck in _mks else 0)
                    (bk.mt_set_region if _mmt else bk.mc_set_region)(
                        _mks[(_mi + _mstep) % len(_mks)])
            if (msg_screen == "mesh"
                    and (is_key_down(KEY_LEFT_CONTROL) or is_key_down(KEY_RIGHT_CONTROL))
                    and is_key_pressed(KEY_T)):        # quick stack toggle (shared SX1262)
                _other = "meshcore" if bk.mesh_stack() == "meshtastic" else "meshtastic"
                if _other == "meshtastic" and not bk.mt_available():
                    bk.set_status("Meshtastic niedostepny (brak meshtasticd)")
                else:
                    bk.start_mesh(_other)              # arbiter releases SPI + restarts
                    mc_contacts_panel = False; msg_scroll = 0
            if (msg_screen in ("meshcore", "mesh")
                    and (is_key_down(KEY_LEFT_CONTROL) or is_key_down(KEY_RIGHT_CONTROL))
                    and bk.mesh_stack() == "meshcore"):
                if is_key_pressed(KEY_A):
                    bk.mc_advert()                       # Ctrl+A: announce our node now
                elif is_key_pressed(KEY_O):
                    bk.mc_toggle_auto_advert()           # Ctrl+O: toggle auto-advert
            # Ctrl+R: reopen the FULL picker to reconfigure either stack
            # (region/preset/name/stack). The background radio keeps running;
            # we only switch which screen is shown.
            if (msg_screen in ("meshcore", "mesh")
                    and (is_key_down(KEY_LEFT_CONTROL) or is_key_down(KEY_RIGHT_CONTROL))
                    and is_key_pressed(KEY_R)):
                mesh_screen = True; mesh_sel = 0
                mesh_pick = bk.mesh_stack() or "meshcore"
                msg_screen = False
            if is_key_pressed(KEY_ENTER):
                _etxt = msg_buf.strip()
                if msg_screen == "mesh":
                    if _etxt:
                        (bk.mt_send if bk.mesh_stack() == "meshtastic"
                         else bk.mc_send)(_etxt)
                        msg_buf = ""; msg_scroll = 0
                elif msg_screen == "meshcore":
                    if _etxt:
                        bk.mc_send(_etxt); msg_buf = ""; msg_scroll = 0
                else:
                    # #general: Enter on an EMPTY buffer with a selection arms a
                    # reply to that entry; Enter with text sends (quoting the
                    # replied-to entry if one is armed). The (k/n) split happens
                    # inside reticulum_manager — send ONE string here.
                    if not _etxt:
                        # Snapshot the ENTRY (not its index): the net thread
                        # trims wd_log to [-300:], so an index can drift to a
                        # different message by send time. Bind the list ONCE so
                        # the kind-check and the snapshot see the same tuple, and
                        # only quote #general ('in'/'out') — never a private DM
                        # ('dm') or a 'sys' line.
                        _alog = bk.wd_log
                        if msg_sel is not None and 0 <= msg_sel < len(_alog):
                            _ae = _alog[msg_sel]
                            if _ae[2] in ("in", "out"):
                                msg_reply_entry = _ae
                    else:
                        if msg_reply_entry is not None:
                            _rentry = msg_reply_entry
                            _quoted = _flat(_wd_body(_rentry))
                            _q = _quoted[:40] + ("…" if len(_quoted) > 40 else "")
                            _ra = _wd_author(_rentry) or "?"
                            send_str = "↪ " + _ra + ": " + _q + "\n" + msg_buf
                        else:
                            send_str = msg_buf
                        bk.wd_send(send_str)
                        msg_buf = ""; msg_scroll = 0
                        msg_reply_entry = None; msg_sel = None
        elif et_screen == "net" and not confirm_quit:
            enets = bk.networks()
            if is_key_pressed(KEY_UP):   et_sel = max(0, et_sel - 1)
            if is_key_pressed(KEY_DOWN): et_sel = min(max(0, len(enets) - 1), et_sel + 1)
            if is_key_pressed(KEY_SPACE) and enets:
                if et_sel in et_selected: et_selected.discard(et_sel)
                else: et_selected.add(et_sel)
            if is_key_pressed(KEY_ENTER) and enets:
                portal_list = bk.get_portals(); portal_sel = 0; et_screen = "portal"
        elif et_screen == "portal" and not confirm_quit:
            if is_key_pressed(KEY_UP):   portal_sel = max(0, portal_sel - 1)
            if is_key_pressed(KEY_DOWN): portal_sel = min(max(0, len(portal_list) - 1), portal_sel + 1)
            if is_key_pressed(KEY_ENTER) and portal_list:
                pname, phtml = portal_list[portal_sel]
                if et_mode == "twin":
                    enets = bk.networks()
                    selrows = sorted(et_selected) if et_selected else [et_sel]
                    selrows = [i for i in selrows if i < len(enets)]
                    args = " ".join((getattr(enets[i], "index", "") or str(i)) for i in selrows)
                    essid = enets[selrows[0]].ssid if selrows else "<hidden>"
                    bk.run_evil_twin(args, phtml, essid or "<hidden>")
                    running_keys.add("evil_twin")
                else:
                    bk.run_evil_portal("FreeWiFi", phtml)
                    running_keys.add("portal")
                et_screen = None; menu_open = False; scanning = True
        elif input_mode == "fleetkey" and not confirm_quit:   # WDGFLEET1 line (type / paste / file)
            ch = get_char_pressed()
            while ch > 0:
                if 32 <= ch < 127 and len(input_buf) < 96:
                    input_buf += chr(ch)
                ch = get_char_pressed()
            if (is_key_down(KEY_LEFT_CONTROL) or is_key_down(KEY_RIGHT_CONTROL)) and is_key_pressed(KEY_V):
                try:
                    _clip = get_clipboard_text()
                    _clip = _clip.decode() if isinstance(_clip, bytes) else (_clip or "")
                    input_buf = (input_buf + _clip.strip())[:96]
                except Exception:
                    pass
            if is_key_pressed(KEY_BACKSPACE): input_buf = input_buf[:-1]
            if is_key_pressed(KEY_ESCAPE):
                input_mode = None; input_item = None; input_buf = ""; fleet_import_msg = ("", True)
            elif is_key_pressed(KEY_ENTER):
                _ok, _msg = bk.fleet_key_import(input_buf)
                fleet_import_msg = (_msg, _ok)
                bk.set_status("Fleet key: " + _msg)
                if _ok:
                    input_buf = ""
        elif input_mode and not confirm_quit:      # capturing a target (bssid/ch or mac)
            ch = get_char_pressed()
            while ch > 0:
                if 32 <= ch < 127 and len(input_buf) < 40:
                    input_buf += chr(ch)
                ch = get_char_pressed()
            if is_key_pressed(KEY_BACKSPACE): input_buf = input_buf[:-1]
            if is_key_pressed(KEY_ESCAPE): input_mode = None; input_item = None; input_buf = ""
            if is_key_pressed(KEY_ENTER) and input_buf.strip() and input_item:
                _fire(input_item[2], input_item[3], input_item[1], input_buf.strip())
                input_mode = None; input_item = None; input_buf = ""; menu_open = False
        elif menu_open and not confirm_quit:
            if is_key_pressed(KEY_RIGHT): tab = (tab + 1) % len(TABS); sel = 0
            if is_key_pressed(KEY_LEFT):  tab = (tab - 1) % len(TABS); sel = 0
            items = TABS[tab][2]
            if is_key_pressed(KEY_DOWN): sel = min(sel + 1, len(items) - 1)
            if is_key_pressed(KEY_UP):   sel = max(sel - 1, 0)
            # run an item: ENTER on the selected row, OR typing its hotkey letter/number
            run_idx = -1
            _hk = get_char_pressed()
            while _hk > 0:
                _c = chr(_hk).lower() if 32 <= _hk < 127 else ""
                for _i, _it in enumerate(items):
                    if _c and _it[0].lower() == _c:
                        run_idx = _i; break
                _hk = get_char_pressed()
            if is_key_pressed(KEY_ENTER):
                run_idx = sel
            if run_idx >= 0:
                sel = run_idx
                if items[sel][2] == "_backup_import":   # destructive -> confirm first
                    confirm_restore = True; menu_open = False
                else:
                    _icmd = items[sel][2]
                    _dep = ADDON_DEPS.get(_icmd)
                    if _dep and not bk.module_ready(_dep[0]):
                        # addon needs a hardware module that's OFF -> ask before enabling
                        dep_prompt = (items[sel], _dep[0], _dep[1], _dep[2]); menu_open = False
                    else:
                        # WiFi/BLE scans finish -> pop the results modal when done;
                        if tab == 0 and _icmd in ("scan_networks", "scan_bt"):
                            pending_scan = {"scan_networks": "wifi", "scan_bt": "ble"}[_icmd]
                            pending_scan_t = t
                        opened = dispatch(items[sel])
                        # AirTag is a CONTINUOUS scan (live counts, no end) -> open a live panel now
                        if tab == 0 and _icmd == "scan_airtag":
                            scan_modal = "airtag"; scan_modal_scroll = 0; menu_open = False
                        # keep the menu open only in SYSTEM (multi-toggle GPS/LoRa/SDR/USB…);
                        # every other tab closes the menu after running an item
                        elif ((opened or input_mode is not None or TABS[tab][0] != "SYSTEM")
                              and _icmd != "_extra_rescan"):   # Rescan keeps the menu open
                            menu_open = False
        tname, tcol, _ = TABS[tab]

        no_overlay = not (menu_open or confirm_quit or msg_screen or input_mode or et_screen
                          or loot_screen or prox_screen or wl_screen or flash_screen
                          or uvk5_screen
                          or cluster_screen or pair_screen
                          or data_screen or mc_region_screen or comp_screen or cluster_drill
                          or mesh_screen or confirm_restore or scan_modal or dep_prompt
                          or radio_screen or mon_screen)

        HUD, STA, TRM = 64, 38, 168
        by0, by1 = HUD, H - STA - TRM
        bh = by1 - by0
        mw = int(W * 0.63)
        mapx0 = mw if menu_open else 0
        mcx = mapx0 + int((W - mapx0) * (0.52 if menu_open else 0.5))
        mcy = by0 + int(bh * 0.5)

        # ---------- render scene into texture ----------
        begin_texture_mode(target)
        clear_background(VOID)
        draw_rectangle(0, 0, W, H, C(4, 7, 11, 255))       # black map background (WMP draws on it)

        # ---------- GEOGRAPHIC MAP: loot clusters placed by GPS ----------
        lootpts = bk.loot_points()
        # drop junk GPS reads (lat -94, null island, out-of-range). Loot only ever
        # grows, so recompute this (and the robust median) only when it changes —
        # per frame it was ~8% of the render thread over ~17k points.
        if len(lootpts) != _lc["n"]:
            _lc["n"] = len(lootpts)
            _lc["valid"] = [p for p in lootpts
                            if -90 <= p.get("lat", 0) <= 90 and -180 <= p.get("lon", 0) <= 180
                            and not (abs(p.get("lat", 0)) < 1e-6 and abs(p.get("lon", 0)) < 1e-6)]
            if _lc["valid"]:
                _slat = sorted(p["lat"] for p in _lc["valid"]); _slon = sorted(p["lon"] for p in _lc["valid"])
                _lc["med"] = (_slat[len(_slat) // 2], _slon[len(_slon) // 2])
            else:
                _lc["med"] = None
        valid = _lc["valid"]
        # center on the live GPS fix; if the fix is momentarily lost, hold the LAST-KNOWN
        # position (persisted across drops/restarts) so the avatar stays where you were,
        # instead of snapping to the loot-median (the street with the most captures).
        _has_fix = bool(bk.state and bk.state.gps_fix_valid)
        _last = bk.last_fix()
        if _has_fix:
            clat, clon = bk.state.gps_latitude, bk.state.gps_longitude
        elif _last:
            clat, clon = _last
        elif _lc["med"]:
            clat, clon = _lc["med"]
        else:
            clat = clon = 0.0
        _base_lat, _base_lon = clat, clon                 # your true position (avatar marker)
        _has_pos = _has_fix or (_last is not None) or (_lc["med"] is not None)   # SOME position to show
        clat = max(-85.0, min(85.0, clat + map_pan[0]))   # D-pad pan shifts the VIEW center
        clon = max(-180.0, min(180.0, clon + map_pan[1]))
        coslat = math.cos(math.radians(clat)) or 1.0
        _last_coslat = coslat
        mscale = 9000.0 * zoom                               # screen px per degree

        def geo2scr(lat, lon):
            return (mcx + (lon - clon) * mscale * coslat, mcy - (lat - clat) * mscale)

        def _ll_ok(lat, lon):
            # Portal/game-state records can carry lat=null with a numeric lng; projecting
            # those would raise TypeError and kill the whole map render. Skip them.
            return (isinstance(lat, (int, float)) and isinstance(lon, (int, float))
                    and math.isfinite(lat) and math.isfinite(lon))

        # [M] toggles the loot-balloon layer (AUTO <-> OFF). OFF also SKIPS the O(n)
        # clustering below (not just the draw), so a map with 17k+ captured points
        # stops lagging when the player just wants to drive without the markers.
        if no_overlay and is_key_pressed(KEY_M) and not is_key_pressed(KEY_ESCAPE):
            markers_on = not markers_on
            save_ui_pref("markers_on", markers_on)
            if markers_on:
                cl_cache_key = None          # force a rebuild this frame
            bk.set_status("Balony: AUTO" if markers_on else "Balony: WYL (M)")

        # Clusters come from an INCREMENTAL geo HEX index (honeycomb bins): every point
        # is bucketed ONCE into flat-top hex grids at each LOD (valid only grows -> we
        # just append the tail), and each frame we project ONLY the hexes in the view.
        # O(visible cells), never O(17k): panning / GPS drift no longer rebuild per frame.
        # Binning is in world coords (lon*coslat_ref, lat) so hexes stay regular on screen.
        # cl_cache_key/_t are left dead (kept for [M]).
        CL_HEX_BASE = 0.00028    # deg, finest hex circumradius (LOD level 0)
        CL_NLV = 17              # LOD levels, each 2x coarser than the one below
        CL_TPX = 26.0            # target on-screen hex radius in px (amCharts honeycomb)
        CL_CAP = 20000           # max hex cells scanned per frame (pole/zoom-out safety)
        if not markers_on:
            # layer OFF: no clustering, no selection, no hack target on a hidden layer
            clusters = []; cluster_sel = -1; cluster_drill = False
        else:
            clusters = []
            try:
                cref = _cl_idx["cref"]
                if cref is None:                              # fix the lon scale once (city-local)
                    _ml = _lc["med"][0] if _lc["med"] else (valid[0]["lat"] if valid else 0.0)
                    cref = math.cos(math.radians(_ml)) or 1.0
                    _cl_idx["cref"] = cref
                lv = _cl_idx["levels"]
                if lv is None or len(valid) < _cl_idx["n"]:
                    lv = [dict() for _ in range(CL_NLV)]      # (re)build from scratch
                    _cl_idx["levels"] = lv; _cl_idx["n"] = 0
                if len(valid) > _cl_idx["n"]:                 # index only the NEW tail
                    _sz = [CL_HEX_BASE * (1 << _L) for _L in range(CL_NLV)]
                    for _pi in range(_cl_idx["n"], len(valid)):
                        p = valid[_pi]
                        la = p.get("lat"); lo = p.get("lon")
                        if not _ll_ok(la, lo):
                            continue
                        wfi = 1 if p.get("type") == "wifi" else 0
                        wx = lo * cref; wy = la
                        for _L in range(CL_NLV):
                            s = _sz[_L]
                            fq = (2.0 / 3.0 * wx) / s          # flat-top pixel->hex
                            fr = (-1.0 / 3.0 * wx + _SQ3 / 3.0 * wy) / s
                            xx = fq; zz = fr; yy = -xx - zz    # cube round
                            rx = round(xx); ry = round(yy); rz = round(zz)
                            dx = abs(rx - xx); dy = abs(ry - yy); dz = abs(rz - zz)
                            if dx > dy and dx > dz:
                                rx = -ry - rz
                            elif dy > dz:
                                ry = -rx - rz
                            else:
                                rz = -rx - ry
                            k = (int(rx), int(rz))
                            a = lv[_L].get(k)
                            if a is None:
                                lv[_L][k] = [1, wfi, [p]]      # n, wifi, pts
                            else:
                                a[0] += 1; a[1] += wfi; a[2].append(p)
                    _cl_idx["n"] = len(valid)
                # pick LOD so the projected hex radius ~ CL_TPX; hysteresis stops flicker
                msc = mscale if mscale > 1e-9 else 1e-9
                raw = math.log2((CL_TPX / msc) / CL_HEX_BASE)
                cur = _cl_idx["lvl"]
                if raw > cur + 0.6 or raw < cur - 0.6:
                    cur = max(0, min(CL_NLV - 1, int(math.floor(raw + 0.5))))
                _cl_idx["lvl"] = cur
                s = CL_HEX_BASE * (1 << cur)
                _mw = msc * coslat
                _R = s * msc                                  # projected hex circumradius (px)
                # visible hex range: convert the 4 view corners to fractional axial (+margin)
                lon_a = clon + (mapx0 - mcx) / _mw
                lon_b = clon + (W - mcx) / _mw
                lat_a = clat - (by0 - mcy) / msc
                lat_b = clat - (by1 - mcy) / msc
                _qs = []; _rs = []
                for _lo2 in (lon_a, lon_b):
                    for _la2 in (lat_a, lat_b):
                        wx = _lo2 * cref; wy = _la2
                        _qs.append((2.0 / 3.0 * wx) / s)
                        _rs.append((-1.0 / 3.0 * wx + _SQ3 / 3.0 * wy) / s)
                q_lo = int(math.floor(min(_qs))) - 1; q_hi = int(math.ceil(max(_qs))) + 1
                r_lo = int(math.floor(min(_rs))) - 1; r_hi = int(math.ceil(max(_rs))) + 1
                _ld = lv[cur]
                if _ld and (q_hi - q_lo + 1) * (r_hi - r_lo + 1) <= CL_CAP:
                    for q in range(q_lo, q_hi + 1):
                        for r in range(r_lo, r_hi + 1):
                            a = _ld.get((q, r))
                            if a is None:
                                continue
                            n = a[0]; wf = a[1]
                            wxc = s * (1.5 * q)                # flat-top hex->pixel (cell centre)
                            wyc = s * (_SQ3 / 2.0 * q + _SQ3 * r)
                            sx = mcx + (wxc / cref - clon) * _mw
                            sy = mcy - (wyc - clat) * msc
                            clusters.append({
                                "x": sx, "y": sy, "count": n, "points": a[2],
                                "color": SUCCESS if wf >= (n - wf) else ICE,  # wifi=green bt=cyan
                                "radius": (min(7 + n // 4, 18) if n > 1 else 3),
                                "_R": _R, "_key": (cur, q, r)})
            except Exception:
                clusters = []          # a broken index must never kill the frame
            # pin the selection to its CELL, not to a list index: the view rebuilds
            # clusters every frame, so a stored index would jump to a random cluster.
            if cluster_sel_key is not None:
                cluster_sel = -1
                for _i, _cc in enumerate(clusters):
                    if _cc["_key"] == cluster_sel_key:
                        cluster_sel = _i; break
                if cluster_sel < 0:
                    cluster_drill = False   # selected cluster vanished -> close details
            elif 0 <= cluster_sel < len(clusters):
                cluster_sel_key = clusters[cluster_sel]["_key"]   # adopt externally-set sel (test hook)
            else:
                cluster_sel = -1

        # ---- WMP vector map: under the game's grid / territory / markers ----
        _wmp_m = _wmp_state["map"]
        if _wmp_m is not None and not field:
            try:
                _wmp_m.draw_cached(target, mcx, mcy, clon, clat, coslat, mscale, (mapx0, by0, W, by1), (W, H))
            except Exception as _wmp_ex:              # a broken map never takes the game down
                _wmp_state["err"] = "%s: %s" % (type(_wmp_ex).__name__, _wmp_ex)
                _wmp_state["map"] = None

        # map grid backdrop (only without a vector map)
        gcol = C(27, 39, 54, 140 if not field else 80)
        if _wmp_m is None or field:
            for x in range(0, W, 92): draw_line(x, by0, x, by1, gcol)
            for y in range(by0, by1, 92): draw_line(0, y, W, y, gcol)

        # WDGWars territory: your team's held tiles (game-state decay_nearby) as
        # real map cells like the portal — a 0.01deg grid, ~20% team-colour fill +
        # a brighter border, drawn as a BACKDROP (under clusters/markers) and
        # clipped to the map. critical -> amber, vulnerable -> red.
        if not field:
            _tiles = bk.gs_decay()
            if _tiles:
                _tm = (bk.gs_me().get("team") or {}).get("color") or ""
                try:
                    _teamcol = (C(int(_tm[1:3], 16), int(_tm[3:5], 16), int(_tm[5:7], 16))
                                if _tm.startswith("#") and len(_tm) >= 7 else TEAL)
                except Exception:
                    _teamcol = TEAL
                begin_scissor_mode(mapx0, by0, W - mapx0, by1 - by0)
                for _dt in _tiles:
                    la = _dt.get("lat", 0.0); lo = _dt.get("lng", _dt.get("lon", 0.0))
                    if not _ll_ok(la, lo):
                        continue
                    ax, ay = geo2scr(la, lo)                      # SW corner
                    nx, ny = geo2scr(la + 0.01, lo + 0.01)        # NE corner
                    rx, ry = int(min(ax, nx)), int(min(ay, ny))
                    rw, rh = int(abs(nx - ax)), int(abs(ny - ay))
                    if rw < 1 or rh < 1 or rx + rw < mapx0 or rx > W or ry + rh < by0 or ry > by1:
                        continue
                    _dc = DANGER if _dt.get("vulnerable") else (WARN if _dt.get("critical") else _teamcol)
                    draw_rectangle(rx, ry, rw, rh, C(_dc.r, _dc.g, _dc.b, 48))        # ~20% fill
                    draw_rectangle_lines_ex(Rectangle(rx, ry, rw, rh), 1, C(_dc.r, _dc.g, _dc.b, 170))
                end_scissor_mode()

        # ---- cluster navigation: [C] select, arrows move, ENTER drill ----
        def nearest_cluster(dx, dy, frm):
            fx = clusters[frm]["x"] if 0 <= frm < len(clusters) else mcx
            fy = clusters[frm]["y"] if 0 <= frm < len(clusters) else mcy
            best, bd = -1, 1e18
            for i, cc in enumerate(clusters):
                if i == frm:
                    continue
                vx, vy = cc["x"] - fx, cc["y"] - fy
                if (dx or dy) and (vx * dx + vy * dy) <= 0:
                    continue                                 # wrong direction
                d = vx * vx + vy * vy
                if d < bd:
                    bd, best = d, i
            return best
        if no_overlay and clusters and not is_key_pressed(KEY_ESCAPE):   # ESC closed a screen this frame
            if is_key_pressed(KEY_C):
                cluster_sel = -1 if cluster_sel >= 0 else nearest_cluster(0, 0, -1)
                # remember the chosen cell so GPS drift can't reassign the selection
                cluster_sel_key = (clusters[cluster_sel]["_key"]
                                   if 0 <= cluster_sel < len(clusters) else None)
                cluster_drill = False
            if cluster_sel >= 0 and not cluster_drill:
                if is_key_pressed(KEY_ENTER):
                    cluster_drill = True; cluster_scroll = 0
                for _k, _dx, _dy in ((KEY_LEFT, -1, 0), (KEY_RIGHT, 1, 0),
                                     (KEY_UP, 0, -1), (KEY_DOWN, 0, 1)):
                    if is_key_pressed(_k):
                        _nn = nearest_cluster(_dx, _dy, cluster_sel)
                        if _nn >= 0:
                            cluster_sel = _nn
                            cluster_sel_key = clusters[_nn]["_key"]
        # SPACE = hack the selected cluster (pwn its nodes)
        hack_tgt = -1
        if no_overlay and clusters and is_key_down(KEY_SPACE) and not is_key_pressed(KEY_ESCAPE):
            hack_tgt = cluster_sel if 0 <= cluster_sel < len(clusters) else nearest_cluster(0, 0, -1)
            if hack_tgt >= 0:
                hack_prog = min(1.0, hack_prog + min(3.0, get_frame_time() * 60.0) / 42.0)   # 0.7 s
                if hack_prog >= 1.0:
                    for p in clusters[hack_tgt]["points"]:
                        hacked.add(p.get("label", ""))
                    bk.gain_xp(50)
                    bk.set_status("PWNED cluster (%d nodes)" % clusters[hack_tgt]["count"])
                    hack_prog = 0.0
        else:
            hack_prog = 0.0

        # ---- draw clusters: AUTO honeycomb (dense) or balloons (sparse) ----
        # A dense balloon field on this small screen reads as noise, so above a density
        # threshold we show the hex bins as a translucent HONEYCOMB (amCharts style:
        # flat-top hexes, a ~2.5px gap, the count centred). Hysteresis stops flicker.
        _maxc = 0; _totap = 0
        for cc in clusters:
            _cn = cc["count"]; _totap += _cn
            if _cn > _maxc:
                _maxc = _cn
        if _cl_view["tiles"]:
            if _maxc < 2 and _totap <= 32:
                _cl_view["tiles"] = False
        elif _maxc >= 2 or _totap >= 48:
            _cl_view["tiles"] = True
        _tiles = _cl_view["tiles"] and bool(clusters) and not field

        if _tiles:
            # HONEYCOMB. Vertices are computed on the shared integer axial grid so
            # neighbours share corners bit-exactly; fills via triangle fans and each wall
            # drawn exactly once -> a clean comb, no doubled edges, no gaps. No per-hex
            # numbers (info shows only on selection). See draw_loot_tiles() at module scope.
            draw_loot_tiles(clusters, cluster_sel, hack_tgt, hack_prog, coslat, _cl_idx["cref"])
        else:
            # SPARSE: additive halo glow + balloons (unchanged original marker look).
            if not field and clusters:
                begin_blend_mode(BLEND_ADDITIVE)
                for cc in clusters:
                    _hb_cx = int(cc["x"]); _hb_cy = int(cc["y"]); _hb_cc = cc["color"]
                    if cc["count"] == 1:
                        halo(_hb_cx, _hb_cy, _hb_cc, ((10, 20), (6, 28)), batched=True)
                    else:
                        _hb_cr = cc["radius"]
                        halo(_hb_cx, _hb_cy, _hb_cc, ((_hb_cr + 10, 20), (_hb_cr + 4, 28)), batched=True)
                end_blend_mode()
            for idx, cc in enumerate(clusters):
                x, y = int(cc["x"]), int(cc["y"]); c = cc["color"]; cl_on = (idx == cluster_sel)
                rr = cc["radius"] if cc["count"] > 1 else 5
                if map_view == 1:                                # RADAR: small blips, balloons would bury the scope
                    rr = 2 + min(3, cc["count"] // 8)
                    draw_poly(Vector2(x, y), 8, rr, 0, C(c.r, c.g, c.b, 170))
                elif cc["count"] == 1:
                    draw_circle(x, y, 3, c)
                else:
                    r = cc["radius"]
                    draw_circle(x, y, r, C(c.r, c.g, c.b, 210))
                    draw_circle_lines(x, y, r, c)
                    lbl = str(cc["count"])
                    text(monoB, lbl, x - tw(monoB, lbl, 15) / 2, y - 9, 15, VOID)
                    pp = (t * 1.6 + idx * 0.4) % 2.0             # breathing pulse
                    if pp < 0.7:
                        draw_circle_lines(x, y, int(r + 2 + pp * 10), C(c.r, c.g, c.b, int(120 * (1 - pp / 0.7))))
                if cl_on:
                    draw_circle_lines(x, y, rr + 5, HI)
                    if int(t * 3) % 2 == 0:
                        draw_circle_lines(x, y, rr + 8, ICE)
                if idx == hack_tgt and hack_prog > 0:
                    draw_ring(Vector2(x, y), rr + 4, rr + 7, -90, -90 + 360 * hack_prog, 24, DANGER)

        # ---- live module overlays on the map (ADS-B aircraft, MeshCore nodes) ----
        def _onmap(sx, sy):
            return mapx0 - 10 < sx < W + 10 and by0 - 10 < sy < by1 + 10
        # ADS-B: when the 1090 MHz scanner is live, the map doubles as a flight-radar
        # scope centred on you — range rings, compass, a rotating sweep, and each
        # aircraft a blip with a breadcrumb trail + heading/speed vector + tag.
        _adsb_live = bk.sdr_on() and "adsb" in bk.sdr_mode().lower()
        _acs = bk.aircraft()
        # The RADAR view ([G]) shows the same scope with the map off, scanner or not.
        if (map_view == 1 or (_adsb_live and not field)) and mapx0 < W:
            begin_scissor_mode(mapx0, by0, W - mapx0, by1 - by0)
            _rc = TEAL
            _solo = map_view == 1                                # no map under it: draw it brighter
            _scx, _scy = mcx, mcy                                # the receiver (you), also when the map is panned
            if _has_pos:
                _scx, _scy = geo2scr(_base_lat, _base_lon)
            _ppk = mscale / 111.32                               # screen px per km
            _edge = max(W - _scx, _scx - mapx0, _scy - by0, by1 - _scy)
            _mkm = _edge / max(0.001, _ppk)
            _rkm = next((s for s in (0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000)
                         if _mkm / s <= 5), 2000)
            _nr = min(6, int(_mkm / _rkm) + 1)
            _maxr = _nr * _rkm * _ppk
            for _ang, _lab in ((0, "N"), (90, "E"), (180, "S"), (270, "W")):   # compass radials
                _a = math.radians(_ang)
                draw_line_ex(Vector2(_scx, _scy),
                             Vector2(_scx + math.sin(_a) * _maxr, _scy - math.cos(_a) * _maxr),
                             1, C(_rc.r, _rc.g, _rc.b, 55 if _solo else 22))
                _lx = int(_scx + math.sin(_a) * (_maxr - 18)) - 4
                _ly = int(_scy - math.cos(_a) * (_maxr - 18)) - 7
                if _ang in (0, 180): _ly = max(by0 + 6, min(by1 - 20, _ly))   # keep the letter on the pane
                else:                _lx = max(mapx0 + 8, min(W - 18, _lx))
                text(mono, _lab, _lx, _ly, 13, C(_rc.r, _rc.g, _rc.b, 210 if _solo else 120))
            for _ri in range(1, _nr + 1):                        # range rings
                _rpx = _ri * _rkm * _ppk
                draw_poly_lines(Vector2(_scx, _scy), 96, _rpx, 0,   # draw_circle_lines looks angular this big
                                C(_rc.r, _rc.g, _rc.b, 95 if _solo else 38))
                _rd = _ri * _rkm
                text(mono, "%gkm" % _rd if _rkm >= 1 else "%dm" % round(_rd * 1000), int(_scx) + 5, int(_scy - _rpx) - 7, 12,
                     C(_rc.r, _rc.g, _rc.b, 190 if _solo else 110))
            _sw = (t * 55) % 360                                 # rotating sweep + fade trail
            if _solo:                                            # one smooth wedge
                for _i in range(24):
                    draw_circle_sector(Vector2(_scx, _scy), _maxr, _sw - 90 - (_i + 1) * 2, _sw - 90 - _i * 2,
                                       2, C(_rc.r, _rc.g, _rc.b, int(70 * (1 - _i / 24))))
            for _i in range(1 if _solo else 20):
                _a = math.radians(_sw - _i * 2.2)
                draw_line_ex(Vector2(_scx, _scy),
                             Vector2(_scx + math.sin(_a) * _maxr, _scy - math.cos(_a) * _maxr),
                             2, C(_rc.r, _rc.g, _rc.b, int((170 if _solo else 95) * (1 - _i / 20))))
            draw_circle(int(_scx), int(_scy), 3, _rc)
            end_scissor_mode()
        # breadcrumb trails: remember where each aircraft has been
        _seen_ic = set()
        for ac in _acs:
            _ic = ac.get("icao") or ac.get("cs")
            _seen_ic.add(_ic)
            _tl = adsb_trails.setdefault(_ic, [])
            if not _tl or _tl[-1] != (ac["lat"], ac["lon"]):
                _tl.append((ac["lat"], ac["lon"]))
                if len(_tl) > 40:
                    _tl.pop(0)
        for _ic in list(adsb_trails):
            if _ic not in _seen_ic:
                adsb_trails.pop(_ic, None)
        # aircraft blips: altitude colour + trail + heading/speed vector + tag
        for ac in _acs:
            sx, sy = geo2scr(ac["lat"], ac["lon"])
            if not _onmap(sx, sy):
                continue
            x, y = int(sx), int(sy)
            alt = ac["alt"]
            ac_c = SUCCESS if alt < 10000 else (WARN if alt < 30000 else ICE)
            _tl = adsb_trails.get(ac.get("icao") or ac.get("cs"), [])
            for _j in range(1, len(_tl)):                        # fading breadcrumb trail
                _p0 = geo2scr(*_tl[_j - 1]); _p1 = geo2scr(*_tl[_j])
                draw_line_ex(Vector2(*_p0), Vector2(*_p1), 1,
                             C(ac_c.r, ac_c.g, ac_c.b, int(110 * _j / len(_tl))))
            if _adsb_live:                                       # heading/speed vector
                _tr = math.radians(ac.get("track", 0))
                _vl = 10 + min(46, ac.get("spd", 0) * 0.07)
                draw_line_ex(Vector2(x, y),
                             Vector2(x + math.sin(_tr) * _vl, y - math.cos(_tr) * _vl), 2, ac_c)
            draw_circle(x, y, 3, ac_c)
            draw_circle_lines(x, y, int(7 + 2 * math.sin(t * 4)), C(ac_c.r, ac_c.g, ac_c.b, 150))
            text(mono, str(ac["cs"])[:8], x + 10, y - 15, 13, ac_c)
            if _adsb_live or zoom >= 1.4:
                text(mono, "FL%03d %dkt" % (max(0, alt) // 100, ac.get("spd", 0)),
                     x + 10, y - 1, 11, C(ac_c.r, ac_c.g, ac_c.b, 210))
        # radar header readout (top-left of the map pane). Sits BELOW the [TAB]/status
        # overlay rows and carries its own dark backing panel so the dark-on-map text
        # stays readable and never overlaps the header hint row.
        if _adsb_live and map_view != 2 and mapx0 < W:
            _hx = mapx0 + 14; _ay = by0 + 60
            _astat = "%d on scope / %d tracked   BRG %03d" % (len(_acs), bk.aircraft_total(), int((t * 55) % 360))
            _aw = int(max(tw(mono, "ADS-B RADAR", 16),
                          tw(mono, "%d on scope / %d tracked   BRG 000" % (len(_acs), bk.aircraft_total()), 13))) + 42
            draw_rectangle(_hx - 6, _ay - 5, _aw, 46, C(5, 8, 13, 210))
            draw_rectangle(_hx - 6, _ay - 5, 3, 46, TEAL)
            draw_circle(_hx + 4, _ay + 8, 4, C(TEAL.r, TEAL.g, TEAL.b, 150 + int(90 * math.sin(t * 3))))
            text(mono, "ADS-B RADAR", _hx + 16, _ay, 16, TEAL)
            text(mono, _astat, _hx + 16, _ay + 20, 13, C(TEAL.r, TEAL.g, TEAL.b, 200))
        # ---- UV-K5 APRS stations overlay (heard stations: blip + callsign) ----
        if bk.uvk5_on() and not field and mapx0 < W:
            _ag = C(120, 230, 170, 255)                       # APRS green
            _now_m = time.monotonic()
            _shown = 0
            begin_scissor_mode(mapx0, by0, W - mapx0, by1 - by0)
            for _s in bk.uvk5_stations():
                if _s.lat is None or _s.lon is None or getattr(_s, "approximate", False):
                    continue
                _age = _now_m - _s.last_mono
                if _age > 1800:                               # >30 min: off the map
                    continue
                _sx, _sy = geo2scr(_s.lat, _s.lon)
                if not _onmap(_sx, _sy):
                    continue
                _x, _y = int(_sx), int(_sy)
                _al = 255 if _age <= 600 else max(60, int(255 * (1 - (_age - 600) / 1200.0)))
                _col = C(_ag.r, _ag.g, _ag.b, _al)
                if _s.course is not None and _s.speed_kn:      # heading/speed vector
                    _tr = math.radians(_s.course)
                    _vl = 8 + min(30, float(_s.speed_kn) * 0.5)
                    draw_line_ex(Vector2(_x, _y),
                                 Vector2(_x + math.sin(_tr) * _vl, _y - math.cos(_tr) * _vl), 2, _col)
                draw_circle(_x, _y, 3, _col)
                draw_circle_lines(_x, _y, 6, C(_ag.r, _ag.g, _ag.b, min(_al, 150)))
                text(mono, str(_s.call)[:9], _x + 9, _y - 7, 13, _col)
                _shown += 1
            end_scissor_mode()
            _st = bk.uvk5_status()
            _rssi = _st.get("rssi")
            _mode = (_st.get("radio_mode") or "").upper()
            _line = "%d stacji%s%s" % (
                _shown,
                ("  RSSI %d dBm" % _rssi) if isinstance(_rssi, int) else "",
                ("  " + _mode) if _mode else "")
            _hx = mapx0 + 14
            _ay = by0 + 60 + (52 if _adsb_live else 0)         # sit below the ADS-B header
            _aw = int(max(tw(mono, "UV-K5 APRS", 16), tw(mono, _line, 13))) + 42
            draw_rectangle(_hx - 6, _ay - 5, _aw, 46, C(5, 13, 10, 210))
            draw_rectangle(_hx - 6, _ay - 5, 3, 46, _ag)
            draw_circle(_hx + 4, _ay + 8, 4, C(_ag.r, _ag.g, _ag.b, 150 + int(90 * math.sin(t * 3))))
            text(mono, "UV-K5 APRS", _hx + 16, _ay, 16, _ag)
            text(mono, _line, _hx + 16, _ay + 20, 13, C(_ag.r, _ag.g, _ag.b, 200))
        # MeshCore nodes that advertised a position: node glyph + name
        _hb_mc = list(bk.mc_nodes())
        if not field and _hb_mc:                            # all node glows in one additive batch
            begin_blend_mode(BLEND_ADDITIVE)
            for nd in _hb_mc:
                _hb_msx, _hb_msy = geo2scr(nd["lat"], nd["lon"])
                if _onmap(_hb_msx, _hb_msy):
                    halo(int(_hb_msx), int(_hb_msy), PURPLE, ((8, 20), (5, 28)), batched=True)
            end_blend_mode()
        for nd in _hb_mc:
            sx, sy = geo2scr(nd["lat"], nd["lon"])
            if not _onmap(sx, sy):
                continue
            x, y = int(sx), int(sy)
            draw_poly(Vector2(x, y), 4, 6, t * 40, PURPLE)      # diamond node
            draw_poly_lines_ex(Vector2(x, y), 4, 9, t * 40, 2, C(178, 59, 214, 150))
            text(mono, str(nd["name"])[:14], x + 11, y - 7, 13, PURPLE)
        # Meshtastic nodes: green hexagon (distinct from the MeshCore diamond)
        _mtcol = C(45, 220, 130)
        _hb_mt = list(bk.mt_nodes())
        if not field and _hb_mt:                            # all node glows in one additive batch
            begin_blend_mode(BLEND_ADDITIVE)
            for nd in _hb_mt:
                _hb_tsx, _hb_tsy = geo2scr(nd["lat"], nd["lon"])
                if _onmap(_hb_tsx, _hb_tsy):
                    halo(int(_hb_tsx), int(_hb_tsy), _mtcol, ((8, 20), (5, 28)), batched=True)
            end_blend_mode()
        for nd in _hb_mt:
            sx, sy = geo2scr(nd["lat"], nd["lon"])
            if not _onmap(sx, sy):
                continue
            x, y = int(sx), int(sy)
            draw_poly(Vector2(x, y), 6, 5, t * 30, _mtcol)       # hexagon node
            draw_poly_lines_ex(Vector2(x, y), 6, 9, t * 30, 2, C(45, 220, 130, 150))
            text(mono, str(nd["name"])[:14], x + 11, y - 7, 13, _mtcol)
        # 433 MHz sensors (weather / TPMS / remotes): small blinking square + model
        for sn in bk.sensors_433():
            sx, sy = geo2scr(sn["lat"], sn["lon"])
            if not _onmap(sx, sy):
                continue
            x, y = int(sx), int(sy)
            blink = math.sin(t * 5 + (hash(str(sn["sid"])) % 100)) > 0
            sc = C(120, 220, 120) if blink else C(60, 120, 60)
            draw_rectangle(x - 2, y - 2, 4, 4, sc)
            draw_line_ex(Vector2(x, y - 2), Vector2(x, y - 6), 1, sc)     # antenna
            if zoom >= 1.9 and sn["model"]:
                text(mono, str(sn["model"])[:14], x + 7, y - 6, 12, C(120, 220, 120))

        # WDGWars "Chase the White Rabbit": portal targets as objectives on the
        # map. White = open, dim = already caught. Distance/compass are from OUR
        # GPS (backend recomputes them, not the server's area).
        for rb in bk.rabbits():
            if not _ll_ok(rb.get("lat"), rb.get("lon")):
                continue
            sx, sy = geo2scr(rb["lat"], rb["lon"])
            if not _onmap(sx, sy):
                continue
            x, y = int(sx), int(sy)
            caught = rb.get("state") not in (None, "open")
            rc = C(120, 130, 140) if caught else C(240, 240, 245)
            if not caught:                                   # pulsing objective beacon
                pr = (t * 1.2) % 1.0
                draw_circle_lines(x, y, int(10 + pr * 22),
                                  C(rc.r, rc.g, rc.b, int(150 * (1 - pr))))
            draw_circle(x, y, 4, rc)                          # head
            draw_line_ex(Vector2(x - 2, y - 3), Vector2(x - 4, y - 11), 2, rc)   # ear L
            draw_line_ex(Vector2(x + 2, y - 3), Vector2(x + 4, y - 11), 2, rc)   # ear R
            lbl = "RABBIT"
            if rb.get("need"):
                lbl += " +%d" % rb["need"]
            dk = rb.get("dist_km")
            if dk is not None:
                lbl += "  %.1fkm %s" % (dk, rb.get("compass") or "")
            text(mono, lbl, x + 9, y - 7, 13, rc)

        # WPA-sec "pwned" APs: wardrive points whose BSSID is in our cracked list.
        # Gold pulsing key = we already have this network's password. Only at BLOCK
        # zoom (>=1.65) so they don't pile up / overlap on the wider views.
        if zoom >= 1.65:
            for pp in bk.pwned_points():
                if not _ll_ok(pp.get("lat"), pp.get("lon")):
                    continue
                sx, sy = geo2scr(pp["lat"], pp["lon"])
                if not _onmap(sx, sy):
                    continue
                x, y = int(sx), int(sy)
                gold = C(255, 196, 0)
                pr = (t * 1.1) % 1.0
                draw_circle_lines(x, y, int(8 + pr * 18),
                                  C(gold.r, gold.g, gold.b, int(170 * (1 - pr))))
                draw_circle_lines(x - 4, y, 4, gold)                              # key head
                draw_line_ex(Vector2(x, y), Vector2(x + 9, y), 2, gold)          # shaft
                draw_line_ex(Vector2(x + 9, y), Vector2(x + 9, y + 4), 2, gold)  # tooth
                draw_line_ex(Vector2(x + 6, y), Vector2(x + 6, y + 3), 2, gold)  # tooth

        # DEVICE WATCH finds: a diamond where the device was heard best (a drone: where it
        # says it is). Finds that would cover each other share one, named after the newest.
        _spots = {}
        for ap in bk.air_points():
            if not _ll_ok(ap["lat"], ap["lon"]):
                continue
            sx, sy = geo2scr(ap["lat"], ap["lon"])
            if _onmap(sx, sy):
                _spots.setdefault((int(sx) // 16, int(sy) // 16), []).append((int(sx), int(sy), ap))
        for _grp in _spots.values():
            x, y, ap = _grp[-1]
            _knd = air_id.KINDS.get(ap["kind"], "DEVICE")
            rc = {"CAMERA": DANGER, "GLASSES": DANGER, "DRONE": MAGENTA, "HACK TOOL": MAGENTA}.get(_knd, WARN)
            if ap["here"]:                                   # heard right now
                pr = (t * 1.1) % 1.0
                draw_circle_lines(x, y, int(9 + pr * 16), C(rc.r, rc.g, rc.b, int(170 * (1 - pr))))
            draw_poly(Vector2(x, y), 4, 9, 0, C(6, 9, 14, 220))
            draw_poly_lines_ex(Vector2(x, y), 4, 9, 0, 2, rc)
            text(monoB, _knd[0], x - tw(monoB, _knd[0], 11) / 2, y - 6, 11, rc)
            if zoom >= 1.65 or len(_grp) > 1:
                _lb = ("%s: %s" % (_knd, ap["name"][:20]) if zoom >= 1.65 else "") + (
                    " +%d" % (len(_grp) - 1) if len(_grp) > 1 else "")
                text(mono, _lb.strip(), x + 13, y - 7, 13, rc)

        # Edge pointer to the NEAREST off-screen rabbit, so a far target stays
        # navigable (bk.rabbits() is nearest-first; the first off-map open one is
        # the nearest you can't see). Clamp the ray center->target to the map
        # border and draw a pulsing arrow + distance there.
        if not field:
            for rb in bk.rabbits():
                if rb.get("state") not in (None, "open"):
                    continue
                if not _ll_ok(rb.get("lat"), rb.get("lon")):
                    continue
                sx, sy = geo2scr(rb["lat"], rb["lon"])
                if _onmap(sx, sy):
                    continue                        # already drawn on the map
                dx, dy = sx - mcx, sy - mcy
                if dx == 0 and dy == 0:
                    break
                m = 30
                edges = []
                if dx > 0:   edges.append((W - m - mcx) / dx)
                elif dx < 0: edges.append((mapx0 + m - mcx) / dx)
                if dy > 0:   edges.append((by1 - m - mcy) / dy)
                elif dy < 0: edges.append((by0 + m - mcy) / dy)
                f = min([c for c in edges if c > 0] or [1.0])
                ex, ey = mcx + dx * f, mcy + dy * f
                # dodge the bottom-left service tray (PROX etc.): slide the border
                # endpoint — and, below, its distance label — clear of it so the arrow
                # never sits on top of a tray marker. Still points the right way.
                _tr = _tray_rect[0]
                _rx0 = _ry0 = _rx1 = _ry1 = None
                if _tr is not None:
                    _ar = 18                        # arrow head + pulse-ring radius
                    _rx0, _ry0 = _tr[0] - 6, _tr[1] - 6
                    _rx1, _ry1 = _tr[0] + _tr[2] + 6, _tr[1] + _tr[3] + 6
                    # hit-test padded by the arrow radius so a near-miss head still dodges,
                    # then lift the whole arrow clear ABOVE the tray (not just to its edge).
                    if _rx0 - _ar <= ex <= _rx1 + _ar and _ry0 - _ar <= ey <= _ry1 + _ar:
                        ey = _ry0 - _ar
                ang = math.degrees(math.atan2(dy, dx))
                pr = (t * 1.5) % 1.0
                rc = C(240, 240, 245)
                draw_circle_lines(int(ex), int(ey), int(7 + pr * 9),
                                  C(rc.r, rc.g, rc.b, int(150 * (1 - pr))))
                draw_poly(Vector2(ex, ey), 3, 12, ang, rc)           # arrow head
                draw_poly_lines_ex(Vector2(ex, ey), 3, 13, ang, 2, C(rc.r, rc.g, rc.b, 150))
                dk = rb.get("dist_km")
                if dk is not None:
                    d_lbl = ("%.0fkm %s" % (dk, rb.get("compass") or "")
                             if dk >= 1 else "%.0fm %s" % (dk * 1000, rb.get("compass") or ""))
                    lw = tw(mono, d_lbl, 13)
                    # Step the label back along the ray far enough that its box clears the
                    # arrow and its pulse ring (radius up to 16). A fixed 26 px was too little
                    # for a wide label pointing W or E: the arrow covered its first or last
                    # digits ("410km W" read as "10km W").
                    ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
                    back = 22 + abs(ux) * lw / 2 + abs(uy) * 7
                    lx = min(W - lw - 6, max(mapx0 + 6, ex - ux * back - lw / 2))
                    ly = min(by1 - 16, max(by0 + 4, ey - uy * back - 7))
                    if (_rx0 is not None and lx < _rx1 and lx + lw > _rx0
                            and ly < _ry1 and ly + 13 > _ry0):
                        ly = max(by0 + 4, _ry0 - 15)     # lift the label above the tray too
                    text(mono, d_lbl, lx, ly, 13, rc)
                break

        # WDGWars game-state overlays: contracts (objectives). The territory tiles
        # (decay_nearby) are drawn earlier as a map backdrop. Server uses 'lng'.
        if not field:
            for _ct in bk.gs_contracts():
                _cla = _ct.get("lat", 0); _clo = _ct.get("lng", _ct.get("lon", 0))
                if not _ll_ok(_cla, _clo):
                    continue
                sx, sy = geo2scr(_cla, _clo)
                if not _onmap(sx, sy):
                    continue
                x, y = int(sx), int(sy)
                _cc = HI if _ct.get("mine") else ICE
                _rm = _ct.get("radius_m") or 0
                _rpx = int((_rm / 111000.0) * mscale) if _rm else 0
                if 4 < _rpx < 400:
                    draw_circle_lines(x, y, _rpx, C(_cc.r, _cc.g, _cc.b, 70))
                draw_poly(Vector2(x, y), 6, 5, t * 30, _cc)
                draw_poly_lines_ex(Vector2(x, y), 6, 8, t * 30, 2, C(_cc.r, _cc.g, _cc.b, 150))
                _lbl = "%s %s/%s" % (str(_ct.get("title", "CONTRACT"))[:16],
                                     _ct.get("progress", 0), _ct.get("need", 0))
                text(mono, _lbl, x + 10, y - 7, 13, _cc)

        # radar sweep while a scan is running
        if scanning and not field:
            a = (t * 110) % 360
            begin_blend_mode(BLEND_ADDITIVE)
            for i in range(14):
                al = int(42 * (1 - i / 14))
                draw_circle_sector(Vector2(mcx, mcy), 300, a - i * 3.5, a - i * 3.5 + 5, 10, C(34, 211, 219, al))
            end_blend_mode()

        # player avatar — at YOUR true world position. With no D-pad pan that IS the
        # screen centre; once you pan to explore, the avatar stays anchored on the
        # world and scrolls off the pane (scissor-clipped to the map), so [HOME] / 0
        # snap you back. Drawn whenever we have a position to show: a live fix, or the
        # last-known median of captured points (the gorilla never vanishes mid-session).
        if _has_pos:
            _pax, _pay = geo2scr(_base_lat, _base_lon)
            pax, pay = int(_pax), int(_pay)
            _av_on = (mapx0 <= _pax <= W and by0 <= _pay <= by1)
            begin_scissor_mode(mapx0, by0, W - mapx0, by1 - by0)
            # avatar off the pane: a thin teal "you are here, off this way" line from
            # the pane centre to the border, clipped to the border via ray-box, with a
            # small open arrowhead. Constant pixel size regardless of zoom.
            if not _av_on:
                _dx, _dy = _pax - mcx, _pay - mcy
                if _dx or _dy:
                    _L, _R, _T, _B = mapx0 + 4, W - 4, by0 + 4, by1 - 4
                    _inf = float("inf")
                    _tx = (_R - mcx) / _dx if _dx > 0 else (_L - mcx) / _dx if _dx < 0 else _inf
                    _ty = (_B - mcy) / _dy if _dy > 0 else (_T - mcy) / _dy if _dy < 0 else _inf
                    _tt = min(_tx, _ty)
                    _bx, _by = mcx + _tt * _dx, mcy + _tt * _dy
                    _bang = math.degrees(math.atan2(_dy, _dx))
                    _llen = math.hypot(_bx - mcx, _by - mcy) or 1.0
                    _ux, _uy = (_bx - mcx) / _llen, (_by - mcy) / _llen
                    # faint guide + "flowing protons" streaming toward the fix, like a
                    # mobile-app cluster-link animation; a small arrow at the centre names
                    # the direction of your last-known position / live fix.
                    draw_line_ex(Vector2(mcx, mcy), Vector2(_bx, _by), 1, C(34, 211, 219, 60))
                    for _i in range(6):
                        _f = (t * 0.5 + _i / 6.0) % 1.0
                        _pa = int(240 * (1.0 - abs(_f - 0.5) * 1.2))
                        if _pa > 0:
                            _pxp = int(mcx + _ux * _f * _llen); _pyp = int(mcy + _uy * _f * _llen)
                            draw_circle(_pxp, _pyp, 3.0, C(130, 240, 255, min(70, _pa)))   # soft glow
                            draw_circle(_pxp, _pyp, 1.6, C(190, 250, 255, _pa))            # bright core
                    # small arrow at the pane centre, pointing at the fix
                    draw_poly(Vector2(mcx + _ux * 9, mcy + _uy * 9), 3, 7, _bang, C(150, 245, 255, 240))
                    # ground-truth distance from the pane centre to the fix, above the
                    # proton line. Real great-circle metres (haversine) from the geo
                    # coordinates, NOT the on-screen pixel length scaled by zoom.
                    _R = 6371000.0
                    _p1 = math.radians(_base_lat); _p2 = math.radians(clat)
                    _dp = math.radians(clat - _base_lat); _dl = math.radians(clon - _base_lon)
                    _ha = math.sin(_dp / 2) ** 2 + math.cos(_p1) * math.cos(_p2) * math.sin(_dl / 2) ** 2
                    _dm = 2 * _R * math.asin(min(1.0, math.sqrt(max(0.0, _ha))))
                    _ds = ("%.0f m" % _dm if _dm < 1000 else
                           "%.1f km" % (_dm / 1000.0) if _dm < 100000 else
                           "%.0f km" % (_dm / 1000.0))
                    _dsw = tw(mono, _ds, 13)
                    gtext(mono, _ds, int(mcx - _dsw / 2), int(mcy - 26), 13, C(150, 245, 255, 240))
            if not field: halo(pax, pay, TEAL, ((22, 24), (14, 34)))
            draw_ring(Vector2(pax, pay), 15, 17, 0, 360, 40, C(34, 211, 219, 150))  # ground locus
            if player_tex is not None:
                ph = max(42.0, min(205.0, 70.0 * zoom))        # grows as you zoom in (~+20% at CLOSE)
                pw = ph * player_tex.width / player_tex.height
                draw_texture_pro(player_tex, Rectangle(0, 0, player_tex.width, player_tex.height),
                                 Rectangle(pax - pw / 2, pay - ph * 0.66, pw, ph), Vector2(0, 0), 0.0,
                                 WHITE if not field else C(210, 225, 235, 255))
            else:
                draw_ring(Vector2(pax, pay), 22, 25, 0, 360, 48, C(220, 247, 255, 230))
                draw_circle(pax - 7, pay - 2, 4, TEAL); draw_circle(pax + 7, pay - 2, 4, TEAL)
                draw_rectangle(pax - 1, pay + 3, 2, 5, C(220, 247, 255, 200))
                for dx in (-6, -2, 2, 6): draw_rectangle(pax + dx - 1, pay + 9, 2, 4, C(220, 247, 255, 200))
            end_scissor_mode()

        # ---- police lightbar (Emergency RF): left edge, between [TAB]MENU and the
        #      proximity pager. Grey while scanning; red/blue strobe on a detection. ----
        if bk.sdr_on() and "emerg" in bk.sdr_mode().lower():
            eactive, eband, erssi = bk.emergency_active()
            if eactive and not emerg_was and not bk.is_muted():      # siren on a fresh detection
                _es = sounds.get({"STRAZ-VHF": "fire", "EMS-VHF": "ems",
                                  "POL-VHF": "police"}.get(eband, "emergency"))
                if _es is not None:
                    try: play_sound(_es)
                    except Exception: pass
            emerg_was = eactive
            lx, ly = mapx0 + 12, by0 + 70
            WB, HB, LAMP = 42, 16, 18
            _flip = int(t / 0.12) % 2 == 0
            draw_rectangle(lx, ly, WB, HB, C(12, 16, 24, 255))
            if eactive:
                _lc = C(60, 120, 255, 255) if _flip else C(16, 22, 42, 255)       # blue lamp
                _rc = DANGER if not _flip else C(52, 18, 22, 255)                 # red lamp
            else:
                _lc = _rc = C(46, 52, 60, 255)                                    # grey (idle scan)
            draw_rectangle(lx + 2, ly + 2, LAMP, HB - 4, _lc)
            draw_rectangle(lx + WB - 2 - LAMP, ly + 2, LAMP, HB - 4, _rc)
            draw_rectangle_lines_ex(Rectangle(lx, ly, WB, HB), 1,
                                    (DANGER if _flip else C(60, 120, 255, 255)) if eactive else DIM)
            if eactive:
                svc = {"STRAZ-VHF": "STRAZ", "EMS-VHF": "EMS", "POL-VHF": "POLICJA",
                       "SM-VHF": "SM", "TETRA-UL": "TETRA"}.get(eband, eband or "SVC")
                text(monoB, "%s! %ddB" % (svc, erssi), lx + WB + 10, ly, 16,
                     C(60, 120, 255, 255) if _flip else DANGER)
                if int(t * 4) % 2 == 0:                               # screen-edge flash
                    draw_rectangle_lines_ex(Rectangle(mapx0 + 2, by0 + 2, (W - mapx0) - 4, bh - 4),
                                            3, DANGER if _flip else C(60, 120, 255, 255))
            else:
                text(mono, "EMERGENCY RF", lx + WB + 10, ly + 1, 14, C(120, 130, 140, 255))

        # ---- 433 Hunter / 433 Capture panels. Small = corner overlay (drawn here);
        #      full-screen (hunt_full, toggled by [H]) is drawn LAST in the frame so
        #      it sits on top of all map HUD (no overlap chaos). ----
        def _draw_hunt_panel(big):
            kh = bk.keyhunt_state()
            if big:
                px0, py0 = mapx0, by0                 # cover the whole map pane (no bleed)
                pw = W - mapx0; ph = by1 - by0
            else:
                px0, py0 = mapx0 + 12, by0 + 64
                pw = int(min(360, (W - mapx0) - 24)); ph = 150
            pad = 16 if big else 10
            draw_rectangle(px0, py0, pw, ph, C(8, 12, 20, 255 if big else 225))
            hot = float(kh.get("hot", 0.0) or 0.0)
            burst = bool(kh.get("burst"))
            jump = float(kh.get("jump", 0.0) or 0.0)
            sweeps = int(kh.get("sweeps", 0) or 0)

            def _hotcol(h):   # cold blue -> cyan -> green -> amber -> red-hot
                h = max(0.0, min(1.0, h))
                stops = [(0.0, (60, 120, 255)), (0.35, (40, 210, 220)),
                         (0.6, (120, 220, 120)), (0.8, (240, 190, 70)),
                         (1.0, (255, 70, 60))]
                for i in range(len(stops) - 1):
                    a, ca = stops[i]; b, cb = stops[i + 1]
                    if h <= b:
                        f = 0 if b == a else (h - a) / (b - a)
                        return C(int(ca[0] + (cb[0] - ca[0]) * f),
                                 int(ca[1] + (cb[1] - ca[1]) * f),
                                 int(ca[2] + (cb[2] - ca[2]) * f), 255)
                return C(255, 70, 60, 255)
            hc = _hotcol(hot)

            ts = 40 if big else 18
            text(monoB, "433 HUNTER", px0 + pad, py0 + (14 if big else 8), ts, hc)
            _tgt = float(kh.get("target_mhz", 0.0) or 0.0)
            _tl = ("LEARNING - press the remote" if kh.get("learning") else "%.3f MHz" % _tgt)
            text(mono, _tl, px0 + pad + int(tw(monoB, "433 HUNTER", ts)) + 16,
                 py0 + (26 if big else 11), 22 if big else 14,
                 WARN if kh.get("learning") else C(150, 165, 180, 255))
            _alive = int(t * 2) % 2 == 0 if sweeps else False
            draw_circle(px0 + pw - (26 if big else 16), py0 + (24 if big else 16),
                        6 if big else 4, SUCCESS if _alive else C(40, 60, 50, 255))
            text(mono, "hits %d" % int(kh.get("hits", 0) or 0),
                 px0 + pw - (160 if big else 86), py0 + (18 if big else 9),
                 20 if big else 13, C(150, 165, 180, 255))
            _blvl = bk.keyhunt_beep_level()
            _bw = ("beep off" if _blvl == 0 else "beep low" if _blvl == 1 else "beep loud")
            text(mono, _bw, px0 + pw - (130 if big else 78), py0 + ph - (24 if big else 15),
                 16 if big else 12, DIM if _blvl == 0 else C(120, 160, 140, 255))
            text(mono, "[H] " + ("okno" if big else "pelny ekran") + "  [K] learn remote  [J] car key",
                 px0 + pad, py0 + ph - (24 if big else 15), 16 if big else 12,
                 C(90, 110, 130, 255))
            if big:                                   # what else is on the air (not beeping)
                _om, _od = float(kh.get("other_mhz", 0) or 0), float(kh.get("other_db", 0) or 0)
                _ov = "RIGHT NEXT TO YOU (receiver overloaded)" if kh.get("overload") else ""
                if _ov:
                    text(monoB, _ov, px0 + pad, py0 + ph - 52, 18, DANGER)
                elif _od > 15:
                    text(mono, "other signal: %.3f MHz +%.0f dB (not your remote)" % (_om, _od),
                         px0 + pad, py0 + ph - 52, 16, DIM)

            bx, by_ = px0 + pad, py0 + ts + (24 if big else 18)
            bw, bh2 = pw - 2 * pad, (48 if big else 20)
            draw_rectangle(bx, by_, bw, bh2, C(16, 22, 32, 255))
            fillw = int(bw * max(0.0, min(1.0, hot)))
            if fillw > 0:
                draw_rectangle(bx, by_, fillw, bh2, hc)
            draw_rectangle_lines_ex(Rectangle(bx, by_, bw, bh2), 1, C(60, 72, 86, 255))
            word = ("RED HOT" if hot >= 0.8 else "HOT" if hot >= 0.6 else
                    "WARM" if hot >= 0.35 else "COLD" if hot > 0.02 else
                    ("SEARCHING" if sweeps else "WARMING UP"))
            text(monoB, word, bx + (12 if big else 6), by_ + (10 if big else 2),
                 34 if big else 16, C(10, 14, 20, 255) if hot >= 0.35 else C(180, 195, 210, 255))
            text(mono, "+%.0f dB" % jump if burst else "-- dB",
                 bx + bw - (150 if big else 64), by_ + (12 if big else 3),
                 26 if big else 14, C(10, 14, 20, 255) if hot >= 0.6 else C(170, 185, 200, 255))

            rows, axis = bk.keyhunt_waterfall()
            sx, sy = px0 + pad, by_ + bh2 + (24 if big else 10)
            sw = pw - 2 * pad; sh = (py0 + ph) - sy - (34 if big else 14)
            draw_rectangle(sx, sy, sw, sh, C(5, 8, 14, 255))
            lthick = 2 if big else 1
            if rows and axis and len(axis) >= 2 and sh > 4:
                row = rows[-1]
                fl = float(kh.get("floor", min(row)) or min(row))
                span = 42.0
                n = min(len(row), len(axis))
                prevx = prevy = None
                pkx = None; pkval = -1e9
                for i in range(n):
                    nx = sx + int(sw * i / (n - 1))
                    nv = max(0.0, min(1.0, (row[i] - fl) / span))
                    ny = sy + sh - 1 - int((sh - 2) * nv)
                    if prevx is not None:
                        draw_line_ex(Vector2(prevx, prevy), Vector2(nx, ny), lthick, C(40, 210, 220, 200))
                    prevx, prevy = nx, ny
                    if row[i] > pkval:
                        pkval = row[i]; pkx = nx
                if pkx is not None and burst:
                    draw_line_ex(Vector2(pkx, sy), Vector2(pkx, sy + sh), lthick, C(255, 70, 60, 180))
                    text(mono, "%.3f" % float(kh.get("peak_freq", 0.0) or 0.0),
                         min(pkx + 4, sx + sw - (70 if big else 42)), sy + 2,
                         22 if big else 13, DANGER)
            else:
                text(mono, "waiting for sweep...", sx + 8, sy + sh // 2 - 7,
                     20 if big else 14, DIM)
            draw_rectangle_lines_ex(Rectangle(sx, sy, sw, sh), 1, C(40, 50, 62, 255))
            draw_rectangle_lines_ex(Rectangle(px0, py0, pw, ph), 2 if big else 1,
                                    hc if burst else C(50, 62, 76, 255))

        def _draw_grab_panel(gbig):
            gs = bk.grab_state()
            if gbig:
                gx, gy = mapx0, by0                   # cover the whole map pane (no bleed)
                gw = W - mapx0; gh = by1 - by0
            else:
                gx, gy = mapx0 + 12, by0 + 64
                gw = int(min(360, (W - mapx0) - 24)); gh = 58
            gpad = 16 if gbig else 12
            draw_rectangle(gx, gy, gw, gh, C(8, 12, 20, 255 if gbig else 225))
            _rec = int(t * 2) % 2 == 0
            draw_circle(gx + (26 if gbig else 18), gy + (26 if gbig else 18),
                        8 if gbig else 5, DANGER if _rec else C(60, 24, 28, 255))  # REC blink
            text(monoB, "433 CAPTURE", gx + (46 if gbig else 32), gy + (14 if gbig else 9),
                 34 if gbig else 18, C(230, 120, 110, 255))
            text(mono, "%d sig" % int(gs.get("count", 0) or 0),
                 gx + gw - (150 if gbig else 70), gy + (18 if gbig else 11),
                 24 if gbig else 15, C(150, 165, 180, 255))
            _last = str(gs.get("last", "") or "listening... (.cu8 + .sub + decoded log)")
            text(mono, _last[:90 if gbig else 52], gx + gpad, gy + (64 if gbig else 34),
                 20 if gbig else 13, C(120, 200, 150, 255))
            if gbig:
                text(mono, "saving: raw .cu8 (URH)  +  decoded log  +  Flipper RAW .sub",
                     gx + gpad, gy + 100, 18, C(120, 140, 160, 255))
                text(mono, "with a Flipper connected -> replay the saved .sub (TX fixed-code)",
                     gx + gpad, gy + 128, 18, C(120, 200, 150, 255))
                _gd = str(gs.get("dir", "") or "")
                if _gd:
                    text(mono, "-> " + _gd[-80:], gx + gpad, gy + 156, 16, DIM)
                text(mono, "[H] okno", gx + gpad, gy + gh - 28, 16, C(90, 110, 130, 255))
            draw_rectangle_lines_ex(Rectangle(gx, gy, gw, gh), 2 if gbig else 1,
                                    C(120, 50, 50, 200) if _rec else C(50, 62, 76, 255))

        if bk.sdr_on() and "keyhunt" in bk.sdr_mode().lower() and not field:
            if not hunt_full:
                _draw_hunt_panel(False)
            # fox-hunt beep — rate rises with 'hot'; silent when cold (fob not pressed).
            # Volume: _blvl 0=off / 1=low / 2=loud (433 Beep menu), gated by global Mute.
            _khs = bk.keyhunt_state()
            _hot = float(_khs.get("hot", 0.0) or 0.0)
            _blvl = bk.keyhunt_beep_level()
            if _hot > 0.03 and not bk.is_muted() and _blvl > 0 and sounds.get("pip") is not None:
                if t >= keyhunt_next_beep:
                    try:
                        set_sound_volume(sounds["pip"], 0.3 if _blvl == 1 else 1.0)
                        set_sound_pitch(sounds["pip"], 0.85 + _hot * 0.9)
                    except Exception:
                        pass
                    try:
                        play_sound(sounds["pip"])
                    except Exception:
                        pass
                    keyhunt_next_beep = t + (1.1 - _hot * 0.98)   # 1.1s cold .. ~0.12s red-hot
            else:
                keyhunt_next_beep = t

        if bk.sdr_on() and "grab433" in bk.sdr_mode().lower() and not field:
            if not hunt_full:
                _draw_grab_panel(False)

        # ---- WDGWars proximity pager (left edge): colour + info of the nearest player ----
        if bk.prox_on() and not field:
            prows = bk.prox_rows()
            unk = bk.prox_unknown()
            inrange = bool(prows) or unk > 0
            mutual = any(r.get("mutual") for r in prows)
            close = any((r.get("state") or 0) >= 4 for r in prows)
            meeting = bk.prox_meeting() is not None
            # colour by relationship: green met/mutual, cyan resolved, amber seen-but-unknown
            if meeting:   pcol, rate, ring = SUCCESS, 0.09, True
            elif mutual:  pcol, rate, ring = SUCCESS, 0.18, close
            elif prows:   pcol, rate, ring = ICE, (0.2 if close else 0.4), False
            elif unk > 0: pcol, rate, ring = WARN, 0.35, False
            else:         pcol, rate, ring = DIM, 0.0, False
            lit = True if rate == 0 else (int(t / rate) % 2 == 0)
            pxp, pyp = mapx0 + 12, by0 + 104
            scr = pcol if (inrange and lit) else C(20, 30, 40, 255)
            draw_line_ex(Vector2(pxp + 4, pyp), Vector2(pxp + 4, pyp - 5), 1, pcol)
            draw_rectangle_lines_ex(Rectangle(pxp, pyp, 18, 22), 1, pcol)
            draw_rectangle(pxp + 3, pyp + 3, 12, 7, scr)
            draw_rectangle(pxp + 3, pyp + 13, 12, 1, pcol)
            if ring and lit:
                draw_circle_lines(pxp + 9, pyp + 7, int(11 + (t * 6) % 4), pcol)
            # info panel: the strongest device found
            if inrange:
                _STN = ("UNKNOWN", "WEAK", "NEAR", "CLOSE", "VERY CLOSE", "LOST")
                ix2, iy2 = pxp + 28, pyp - 7
                if prows:
                    top = max(prows, key=lambda r: ((r.get("state") or 0), (r.get("ema") or -999)))
                    nm = str(top.get("label") or "WDG")[:16]
                    st = _STN[max(0, min(5, top.get("state") or 0))]
                    tr = top.get("trend") or 0
                    arrow = "vv" if tr <= -2 else ("v" if tr == -1 else ("^^" if tr >= 2 else ("^" if tr == 1 else "=")))
                    bar = int(top.get("bar") or 0); ema = top.get("ema")
                    text(monoB, nm, ix2, iy2, 15, pcol)
                    text(mono, "%s  %s" % (st, arrow), ix2, iy2 + 17, 13, pcol)
                    draw_rectangle(ix2, iy2 + 34, 72, 5, C(30, 40, 55, 255))          # signal bar
                    draw_rectangle(ix2, iy2 + 34, int(72 * bar / 20.0), 5, pcol)
                    if ema is not None:
                        text(mono, "%d dBm" % int(ema), ix2 + 80, iy2 + 31, 12, DIM)
                    extra = (len(prows) - 1) + unk
                    if extra > 0:
                        text(mono, "+%d more" % extra, ix2, iy2 + 46, 12, DIM)
                else:
                    text(monoB, "WDG x%d" % unk, ix2, iy2, 15, WARN)
                    text(mono, "nearby - UNKNOWN", ix2, iy2 + 17, 13, WARN)
                    text(mono, "(no resolution key)", ix2, iy2 + 33, 12, DIM)

        # top-right readouts: right-aligned (measured) so they never run off the
        # screen edge, and stacked by the scaled line height so they never overlap.
        _rm = 18                                           # right margin
        zlab = min(ZOOM_LABELS, key=lambda zl: abs(zl[0] - zoom))[1]
        _ry = by0 + 12
        for _rt, _rc in (("Z:" + zlab, TEAL), ("NODES:%d" % len(valid), DIM),
                         ("CL:%d" % len(clusters), DIM)):
            text(mono, _rt, W - _rm - tw(mono, _rt, 16), _ry, 16, _rc)
            _ry += line_h(16)
        # bottom-right map hints get a dark backing + brighter colour so they are not
        # dark-on-dark over the map / a big map label. Both are bottom-anchored and
        # stacked with a scaled gap so the zoom hint never clips the cluster pill.
        if cluster_sel >= 0 and cluster_sel < len(clusters):
            _hc = clusters[cluster_sel]
            chint = "CLUSTER %d/%d  %d nodes  [ENTER] open  [<>^v] move  [C] off" % (
                cluster_sel + 1, len(clusters), _hc["count"])
            _cfs, _ccol = 15, ICE
        else:
            chint = "[C] Cluster Select  (%d)" % len(clusters)
            _cfs, _ccol = 16, TEAL
        _cbh = line_h(_cfs) + 4
        _cby = by1 - 6 - _cbh                              # cluster pill at the bottom
        _chw = tw(mono, chint, _cfs); _chx = W - _rm - _chw
        draw_rectangle(int(_chx) - 6, _cby, int(_chw) + 12, _cbh, C(5, 8, 13, 205))
        text(mono, chint, _chx, _cby + 3, _cfs, _ccol)
        _zh = "[+/-] zoom"; _zw = tw(mono, _zh, 14); _zx = W - _rm - _zw
        _zbh = line_h(14) + 2
        _zby = _cby - _zbh - 4                             # zoom hint stacked above it
        draw_rectangle(int(_zx) - 6, _zby, int(_zw) + 12, _zbh, C(5, 8, 13, 205))
        text(mono, _zh, _zx, _zby + 2, 14, ICE)
        # "loading map..." hint: only while the WMP map still has blocks to build
        # (resident < wanted, or a build queued). Bottom-LEFT of the map pane is taken
        # by the service tray + PROX badges, so this sits bottom-RIGHT, stacked just
        # above the zoom/cluster hints. Cheap dot spinner off `t`. Hidden otherwise;
        # nothing drawn when there is no map.
        if _wmp_m is not None and not field:
            _hb_res = _wmp_m.stats.get("res", 0)
            _hb_want = _wmp_m.stats.get("want", 0)
            _hb_q = _wmp_m.stats.get("q", 0)
            if _hb_res < _hb_want or _hb_q > 0:
                _hb_txt = "loading map" + "." * (1 + int(t * 3) % 3)
                _hb_lw = tw(mono, "loading map...", 16)     # fixed width so dots don't jiggle it
                _hb_lx = W - _rm - _hb_lw
                _hb_lh = line_h(16) + 2
                _hb_ly = _zby - _hb_lh - 4
                draw_rectangle(int(_hb_lx) - 6, _hb_ly, int(_hb_lw) + 12, _hb_lh, C(5, 8, 13, 205))
                text(mono, _hb_txt, _hb_lx, _hb_ly + 2, 16, ICE)
        # Map engine not loaded (its Python libraries aren't installed yet — the usual
        # case right after a [U] update that added them). The pane is otherwise just an
        # empty grid, so point the player straight at [R] instead of leaving them lost.
        elif _wmp_m is None and not field and bk.deps_stale():
            _me1 = "MAP ENGINE OFF - map libraries not installed"
            _me2 = "SYSTEM > Update Game > [R] to install them, then restart"
            _me1w = tw(monoB, _me1, 18); _me2w = tw(mono, _me2, 15)
            _meb = max(_me1w, _me2w) + 44
            _mex = mcx - _meb // 2; _mey = mcy - 36
            draw_rectangle(int(_mex), int(_mey), int(_meb), 72, C(22, 10, 10, 225))
            draw_rectangle_lines_ex(Rectangle(int(_mex), int(_mey), int(_meb), 72), 1, WARN)
            text(monoB, _me1, int(mcx - _me1w / 2), _mey + 15, 18, WARN)
            text(mono, _me2, int(mcx - _me2w / 2), _mey + 44, 15, HI)
        # (the "[TAB] MENU" overlay was removed here: it duplicated the "TAB=menu"
        # hint in the header hint row below and was drawn dark-on-dark over the map.)
        # last-action readout (top-left of map, so the bottom is free for badges) —
        # on its own dark backing so a bright map label can't swallow it.
        stx = bk.status()
        if stx:
            scol = SUCCESS if any(k in stx.lower() for k in ("found", "ready", "started", "live", "done")) else ICE
            _stx = _disp("> " + stx[:56])   # status may carry backend text (em-dash, control chars)
            draw_rectangle(mapx0 + 16, by0 + 30, int(tw(monoB, _stx, 16)) + 12, 26, C(5, 8, 13, 200))
            text(monoB, _stx, mapx0 + 20, by0 + 34, 16, scol)
        if not field and bk.scan_count() > 0:
            nc = "NETS: %d" % bk.scan_count()
            text(monoB, nc, mapx0 + (W - mapx0) // 2 - tw(monoB, nc, 17) / 2, by0 + 12, 17, TEAL)

        # earned badge chips — bottom of the map, just above the console line,
        # each coloured by its loot category (bigger so they're readable)
        _badges = bk.badges()
        if _badges and not field:
            BLAB = {"flipper": "FLP", "wardriver": "WDR", "meshcore": "MSH",
                    "handshake_hunter": "HS", "wpasec_uploader": "WPA", "evil_twin": "ET",
                    "skywatch": "ADB", "iot_hunter": "433", "emergency": "SVC"}
            BCOL = {"wardriver": TEAL, "meshcore": PURPLE, "handshake_hunter": MAGENTA,
                    "evil_twin": DANGER, "wpasec_uploader": SUCCESS, "flipper": WARN,
                    "skywatch": ICE, "iot_hunter": C(120, 220, 120), "emergency": C(255, 80, 80)}
            bch = 26
            _bsorted = sorted(_badges)
            bx = mapx0 + 16; byb = by1 - bch - 4
            # one opaque dark strip behind the whole tag row so the tags stay
            # readable even over a big map region label (e.g. "NETHERLANDS")
            _btot = sum(int(tw(monoB, BLAB.get(b, b[:3].upper()), 18)) + 18 + 8 for b in _bsorted) - 8
            draw_rectangle(bx - 6, byb - 4, int(_btot) + 12, bch + 8, C(5, 8, 13, 218))
            for bid in _bsorted:
                lab = BLAB.get(bid, bid[:3].upper()); col = BCOL.get(bid, WARN)
                bwc = int(tw(monoB, lab, 18)) + 18
                draw_rectangle(bx, byb, bwc, bch, C(col.r, col.g, col.b, 70))
                draw_rectangle(bx, byb, 3, bch, col)
                draw_rectangle_lines_ex(Rectangle(bx, byb, bwc, bch), 1, col)
                text(monoB, lab, bx + 9, byb + 5, 18, col)
                bx += bwc + 8

        # ACTIVE SERVICES TRAY — a compact bottom-left column of small vector
        # glyphs, one per running background service, each with a bold label and
        # a gentle "live" pulse. Grows UPWARD from just above the badge row so it
        # never collides with the top-left status/ADS-B/prox panels, the top-right
        # Z: readouts, or the bottom-right zoom/cluster hints. Folds in the old
        # purple RADIO sprite (LoRa / unknown-SDR fall back to a radio glyph).
        def _draw_service_tray():
            sc = _scale_box[0]
            items = []            # (kind, label, colour, sub)
            if bk.sdr_on():
                parts = bk.sdr_mode().lower().split("+")
                had_sdr = False
                if _adsb_live:
                    items.append(("plane", "ADS-B", TEAL,
                                  "%d/%d" % (len(_acs), bk.aircraft_total())))
                    had_sdr = True
                if "433" in parts:
                    items.append(("wave", "433", C(120, 220, 120), None)); had_sdr = True
                if "grab433" in parts:
                    items.append(("wave", "CAP", WARN, None)); had_sdr = True
                if "keyhunt" in parts:
                    items.append(("hunt", "HUNT", WARN, None)); had_sdr = True
                if "emergency" in parts:
                    items.append(("siren", "SVC", DANGER, None)); had_sdr = True
                if not had_sdr:                               # SDR up, unknown mode
                    items.append(("radio", "RADIO", ICE, None))
            if bk.mesh_running():
                items.append(("mesh", "MESH", PURPLE, None))
            if bk.cluster_active():
                items.append(("nodes", "CLUSTER", TEAL, None))
            if bk.monitor_active():
                items.append(("cards", "MONITOR", ICE, None))
            if "wardriving" in running_keys:
                items.append(("pin", "WARDRIVE", TEAL, None))
            elif "bt_scanning" in running_keys:
                items.append(("pin", "BT SCAN", ICE, None))
            if bk.dragon_running():
                items.append(("bolt", "DRAGON", DANGER, None))
            if bk.mitm_running():
                items.append(("bolt", "MITM", DANGER, None))
            if bk.prox_on():
                items.append(("prox", "PROX", MAGENTA, None))
            if bk.watch_connected():
                items.append(("watch", "WATCH", SUCCESS, None))
            if bk.flipper_connected():
                items.append(("flip", "FLIPPER", WARN, None))
            if bk.subghz_connected():
                items.append(("rf", "RF", MAGENTA, None))
            if not items:
                _tray_rect[0] = None
                return

            lsz = 14                                  # label size (>= HUD sizes)
            lh = int(lsz * sc)                        # scaled label pixel height
            rh = max(int(20 * sc), lh + int(6 * sc))  # row height
            rgap = int(3 * sc); pad = int(6 * sc)
            gs = int(20 * sc)                         # glyph cell width
            r = max(5, int(7 * sc))                   # glyph radius
            th = max(1, int(round(1.4 * sc)))         # stroke thickness
            x0 = mapx0 + 16
            n = len(items)

            # widest labelled row -> one labelled column's content width
            maxw = 0.0
            for _k, lab, _c, sub in items:
                w = tw(monoB, lab, lsz)
                if sub:
                    w += int(5 * sc) + tw(mono, sub, 12)
                if w > maxw:
                    maxw = w
            colw = gs + int(6 * sc) + int(maxw)

            # --- VERTICAL ENVELOPE ---------------------------------------------
            # Never rise above the real bottom of whatever top-left map panels are
            # drawn right now (so a short stack keeps the clean single column but a
            # tall 433-HUNTER panel is respected), and never under the HUD. Never
            # drop under the badge strip / console line at the bottom.
            _parts = bk.sdr_mode().lower().split("+") if bk.sdr_on() else []
            panel_bottom = by0 + 56                       # status readout
            if _adsb_live:
                panel_bottom = max(panel_bottom, by0 + 101)   # ADS-B RADAR panel
            if not hunt_full:
                if "grab433" in _parts:
                    panel_bottom = max(panel_bottom, by0 + 122)   # 433 CAPTURE panel
                if "keyhunt" in _parts:
                    panel_bottom = max(panel_bottom, by0 + 214)   # 433 HUNTER panel
            if bk.prox_on():
                panel_bottom = max(panel_bottom, by0 + 150)   # proximity pager
            top_limit = panel_bottom + int(8 * sc)

            badges_present = bool(bk.badges())            # badges draw regardless of menu
            bottom = (by1 - 40) if badges_present else (by1 - 10)
            avail_h = bottom - top_limit

            # --- HORIZONTAL ENVELOPE -------------------------------------------
            # Menu open narrows the map and the [+/-] zoom / [C] Cluster Select
            # pills sit bottom-right, so a multi-column / grid tray must stay in the
            # left strip. Single labelled column is always narrow enough.
            right_limit = (mapx0 + int((W - mapx0) * 0.30)) if menu_open else (W - 24)
            avail_w = right_limit - x0
            col_gap = int(10 * sc)

            def _fit_rows(rows):
                return rows * rh + (rows - 1) * rgap

            # Pick a layout: single column -> two labelled columns -> icon grid.
            mode = "col"; ncols = 1; rows_per = n
            if _fit_rows(n) + pad > avail_h:
                rows2 = (n + 1) // 2
                if (_fit_rows(rows2) + pad <= avail_h
                        and (2 * colw + col_gap) <= avail_w):
                    ncols = 2; rows_per = rows2
                else:
                    mode = "grid"

            def _glyph(kind, cx, cy, col):
                rf = float(r); ix, iy = int(cx), int(cy)
                if kind == "plane":
                    draw_line_ex(Vector2(cx, cy - rf), Vector2(cx, cy + rf), th, col)
                    draw_line_ex(Vector2(cx - rf, cy - rf * 0.2),
                                 Vector2(cx + rf, cy - rf * 0.2), th, col)
                    draw_line_ex(Vector2(cx - rf * 0.45, cy + rf * 0.7),
                                 Vector2(cx + rf * 0.45, cy + rf * 0.7), th, col)
                    draw_circle(ix, int(cy - rf), max(1, th), col)
                elif kind in ("wave", "rf"):
                    bx = cx - rf * 0.1
                    draw_line_ex(Vector2(bx, cy + rf), Vector2(bx, cy - rf * 0.3), th, col)
                    draw_circle(int(bx), int(cy + rf), max(1, th), col)
                    top = Vector2(bx, cy - rf * 0.3)
                    for kk in range(2):
                        rr = rf * (0.5 + kk * 0.45)
                        draw_ring(top, rr, rr + th, -55, 55, 14,
                                  C(col.r, col.g, col.b, 220 - kk * 70))
                elif kind == "hunt":
                    draw_circle_lines(ix, iy, int(rf), col)
                    draw_line_ex(Vector2(cx - rf, cy), Vector2(cx + rf, cy), 1, col)
                    draw_line_ex(Vector2(cx, cy - rf), Vector2(cx, cy + rf), 1, col)
                    draw_circle(ix, iy, max(1, int(rf * 0.25)), col)
                elif kind == "siren":
                    c2 = DANGER if int(t * 2) % 2 else ICE
                    draw_circle(ix, iy, int(rf * 0.75), c2)
                    draw_rectangle(int(cx - rf * 0.8), iy, int(rf * 1.6), int(rf * 0.5), col)
                elif kind == "mesh":
                    p1 = (cx, cy - rf); p2 = (cx - rf * 0.9, cy + rf * 0.65)
                    p3 = (cx + rf * 0.9, cy + rf * 0.65)
                    for a, b in ((p1, p2), (p2, p3), (p3, p1)):
                        draw_line_ex(Vector2(*a), Vector2(*b), 1,
                                     C(col.r, col.g, col.b, 160))
                    for p in (p1, p2, p3):
                        draw_circle(int(p[0]), int(p[1]), max(2, int(rf * 0.35)), col)
                elif kind == "nodes":
                    draw_circle(ix, iy, max(2, int(rf * 0.4)), col)
                    for ang in (0, 120, 240):
                        a = math.radians(ang + t * 40)
                        sxp = cx + math.cos(a) * rf; syp = cy + math.sin(a) * rf
                        draw_line_ex(Vector2(cx, cy), Vector2(sxp, syp), 1,
                                     C(col.r, col.g, col.b, 150))
                        draw_circle(int(sxp), int(syp), max(1, int(rf * 0.28)), col)
                elif kind == "cards":
                    draw_rectangle_rounded(Rectangle(cx - rf * 0.7, cy - rf * 0.2,
                                                     rf * 1.4, rf * 1.0), 0.3, 4,
                                           C(col.r, col.g, col.b, 120))
                    draw_rectangle_rounded(Rectangle(cx - rf * 0.9, cy - rf * 0.6,
                                                     rf * 1.4, rf * 1.0), 0.3, 4,
                                           C(col.r, col.g, col.b, 70))
                    draw_rectangle_lines_ex(Rectangle(cx - rf * 0.9, cy - rf * 0.6,
                                                      rf * 1.4, rf * 1.0), 1, col)
                elif kind == "bolt":
                    draw_line_ex(Vector2(cx - rf * 0.2, cy - rf),
                                 Vector2(cx + rf * 0.25, cy - rf * 0.1), th + 1, col)
                    draw_line_ex(Vector2(cx + rf * 0.25, cy - rf * 0.1),
                                 Vector2(cx - rf * 0.25, cy + rf * 0.1), th + 1, col)
                    draw_line_ex(Vector2(cx - rf * 0.25, cy + rf * 0.1),
                                 Vector2(cx + rf * 0.2, cy + rf), th + 1, col)
                elif kind == "prox":
                    pr = (t * 1.3) % 1.0
                    draw_circle_lines(ix, iy, int(rf * (0.4 + pr * 0.9)),
                                      C(col.r, col.g, col.b, int(200 * (1 - pr))))
                    draw_circle_lines(ix, iy, int(rf * 0.4), col)
                    draw_circle(ix, iy, max(1, int(rf * 0.2)), col)
                elif kind == "watch":
                    draw_rectangle_rounded(Rectangle(cx - rf * 0.55, cy - rf * 0.55,
                                                     rf * 1.1, rf * 1.1), 0.35, 5,
                                           C(col.r, col.g, col.b, 90))
                    draw_rectangle_lines_ex(Rectangle(cx - rf * 0.55, cy - rf * 0.55,
                                                      rf * 1.1, rf * 1.1), 1, col)
                    draw_line_ex(Vector2(cx - rf * 0.3, cy - rf),
                                 Vector2(cx + rf * 0.3, cy - rf), th, col)
                    draw_line_ex(Vector2(cx - rf * 0.3, cy + rf),
                                 Vector2(cx + rf * 0.3, cy + rf), th, col)
                    draw_circle(ix, iy, max(1, int(rf * 0.18)), col)
                elif kind == "flip":
                    draw_rectangle_rounded(Rectangle(cx - rf * 0.7, cy - rf * 0.6,
                                                     rf * 1.4, rf * 1.2), 0.3, 5,
                                           C(col.r, col.g, col.b, 110))
                    draw_rectangle_lines_ex(Rectangle(cx - rf * 0.7, cy - rf * 0.6,
                                                      rf * 1.4, rf * 1.2), 1, col)
                    draw_circle(int(cx - rf * 0.25), int(cy - rf * 0.1),
                                max(1, int(rf * 0.18)), col)
                    draw_circle(int(cx + rf * 0.25), int(cy - rf * 0.1),
                                max(1, int(rf * 0.18)), col)
                elif kind == "pin":
                    draw_circle(ix, int(cy - rf * 0.25), int(rf * 0.55),
                                C(col.r, col.g, col.b, 120))
                    draw_circle_lines(ix, int(cy - rf * 0.25), int(rf * 0.55), col)
                    draw_triangle(Vector2(cx - rf * 0.4, cy + rf * 0.05),
                                  Vector2(cx, cy + rf),
                                  Vector2(cx + rf * 0.4, cy + rf * 0.05), col)
                    draw_circle(ix, int(cy - rf * 0.25), max(1, int(rf * 0.2)), HI)
                else:                                          # "radio"
                    draw_rectangle(int(cx - rf * 0.7), iy, int(rf * 1.4),
                                   int(rf * 0.9), col)
                    draw_line_ex(Vector2(cx + rf * 0.4, cy),
                                 Vector2(cx + rf * 0.9, cy - rf), th, col)
                    draw_ring(Vector2(cx + rf * 0.9, cy - rf), rf * 0.4,
                              rf * 0.4 + th, -55, 55, 12, col)

            def _row(i, gx, cy, show_label, phase="all"):
                kind, lab, col, sub = items[i]
                if phase != "body":                         # halo phase (batched by caller)
                    pa = int(26 + 20 * math.sin(t * 3 + i * 0.7))   # gentle live pulse
                    halo(gx, cy, col, ((int(r * 1.6), max(0, pa)),
                                       (int(r * 1.0), max(0, pa // 2))), batched=(phase == "halo"))
                    if phase == "halo":
                        return
                _glyph(kind, gx, cy, col)
                if show_label:
                    lx = gx - gs // 2 + gs + int(6 * sc)
                    ly = cy - lh // 2
                    text(monoB, lab, lx, ly, lsz, col)
                    if sub:
                        text(mono, sub, lx + tw(monoB, lab, lsz) + int(5 * sc),
                             ly + int(2 * sc), 12, DIM)

            if mode == "grid":
                # icon-only cells, no labels: densest fall-back. Row-major, the
                # whole block bottom-anchored and clamped inside both envelopes.
                # Smaller cells than the labelled rows so the full set still fits
                # the narrow left strip when the menu is open.
                ggap = int(4 * sc)
                gcs = max(int(16 * sc), 2 * r + ggap)   # cell holds the glyph
                gstep = gcs + ggap
                max_rows = max(1, int((avail_h - pad) // gstep))
                max_cols = max(1, int(avail_w // gstep))
                cols_g = max(1, min(max_cols, (n + max_rows - 1) // max_rows))
                rows_g = min(max_rows, (n + cols_g - 1) // cols_g)
                shown = min(n, cols_g * rows_g)
                grid_w = cols_g * gcs + (cols_g - 1) * ggap
                grid_h = rows_g * gcs + (rows_g - 1) * ggap
                ctop = bottom - grid_h
                _tray_rect[0] = (x0 - pad, ctop - pad, grid_w + pad * 2, grid_h + pad)
                draw_rectangle_rounded(Rectangle(float(x0 - pad), float(ctop - pad),
                                                 float(grid_w + pad * 2),
                                                 float(grid_h + pad)), 0.16, 6,
                                       C(5, 8, 13, 205))
                begin_blend_mode(BLEND_ADDITIVE)            # all tray halos in one batch
                for i in range(shown):
                    c = i % cols_g; rr = i // cols_g
                    _row(i, x0 + c * gstep + gcs // 2, ctop + rr * gstep + gcs // 2, False, "halo")
                end_blend_mode()
                for i in range(shown):
                    c = i % cols_g; rr = i // cols_g
                    _row(i, x0 + c * gstep + gcs // 2, ctop + rr * gstep + gcs // 2, False, "body")
            else:
                # 1 or 2 labelled columns, each bottom-anchored, filling top->bottom
                block_h = rows_per * rh + (rows_per - 1) * rgap
                back_w = ncols * colw + (ncols - 1) * col_gap
                _tray_rect[0] = (x0 - pad, bottom - block_h - pad, back_w + pad * 2, block_h + pad)
                draw_rectangle_rounded(Rectangle(float(x0 - pad),
                                                 float(bottom - block_h - pad),
                                                 float(back_w + pad * 2),
                                                 float(block_h + pad)), 0.16, 6,
                                       C(5, 8, 13, 205))
                begin_blend_mode(BLEND_ADDITIVE)            # all tray halos in one batch
                for i in range(n):
                    c = i // rows_per; k = i % rows_per
                    rows_in_col = min(rows_per, n - c * rows_per)
                    ctop = bottom - (rows_in_col * rh + (rows_in_col - 1) * rgap)
                    gx = x0 + c * (colw + col_gap) + gs // 2
                    _row(i, gx, ctop + k * (rh + rgap) + rh // 2, True, "halo")
                end_blend_mode()
                for i in range(n):
                    c = i // rows_per; k = i % rows_per
                    rows_in_col = min(rows_per, n - c * rows_per)
                    ctop = bottom - (rows_in_col * rh + (rows_in_col - 1) * rgap)
                    gx = x0 + c * (colw + col_gap) + gs // 2
                    _row(i, gx, ctop + k * (rh + rgap) + rh // 2, True, "body")

        if not field:
            _draw_service_tray()

        # selected-cluster info chip (near the cluster, before drilling in)
        if 0 <= cluster_sel < len(clusters) and not cluster_drill:
            cc = clusters[cluster_sel]
            x, y = int(cc["x"]), int(cc["y"])
            wf = sum(1 for p in cc["points"] if p.get("type") == "wifi")
            bt = cc["count"] - wf
            bw, bhh = 214, 48
            bx = min(max(x + 16, 8), W - bw - 8); byv = min(max(y - 24, by0 + 4), by1 - bhh - 4)
            draw_rectangle(bx, byv, bw, bhh, C(7, 11, 17, 242))
            draw_rectangle_lines_ex(Rectangle(bx, byv, bw, bhh), 1, cc["color"])
            draw_rectangle(bx, byv, 4, bhh, cc["color"])
            text(monoB, "%d nodes here" % cc["count"], bx + 12, byv + 6, 16, HI)
            text(mono, "WiFi:%d  BLE:%d   [ENTER]" % (wf, bt), bx + 12, byv + 27, 14, TXT)

        # ---- DRILL-DOWN popup: individual nodes (APs / BLE) of the cluster ----
        if cluster_drill and 0 <= cluster_sel < len(clusters) and not menu_open:
            cc = clusters[cluster_sel]; pts = cc["points"]
            maxrows = 11; pw = 720
            rows_shown = min(len(pts), maxrows) if pts else 1
            ph = 96 + rows_shown * 28 + 16
            px0 = mapx0 + (W - mapx0) // 2 - pw // 2; pyy = by0 + 16
            cyber_panel(px0, pyy, pw, ph, cc["color"])
            nbt = sum(1 for p in pts if p.get("type") == "bt")
            nsec = sum(1 for p in pts if p.get("type") == "wifi"
                       and any(s in (p.get("auth", "") or "").upper() for s in ("WPA", "WEP", "PSK", "SAE")))
            nopen = (len(pts) - nbt) - nsec
            gtext(dispB, "CLUSTER NODES  //  %d" % len(pts), px0 + 18, pyy + 12, 22, HI, 1)
            text(mono, "Open:%d  Secured:%d  BLE:%d" % (nopen, nsec, nbt), px0 + 18, pyy + 44, 15, DIM)
            closehint = "[UP/DOWN] scroll   [C/ESC] close"
            text(mono, closehint, px0 + pw - 18 - tw(mono, closehint, 13), pyy + 18, 13, GHOST)
            hy = pyy + 70
            for cx, lab2 in ((px0 + 44, "SSID / NAME"), (px0 + 392, "TYPE"), (px0 + 500, "RSSI"), (px0 + 596, "CH")):
                text(mono, lab2, cx, hy, 14, DIM)
            draw_line(px0 + 16, hy + 20, px0 + pw - 16, hy + 20, EDGE)
            cluster_scroll = max(0, min(cluster_scroll, max(0, len(pts) - maxrows)))
            for i in range(cluster_scroll, min(len(pts), cluster_scroll + maxrows)):
                p = pts[i]
                ry = hy + 30 + (i - cluster_scroll) * 28
                is_bt = p.get("type") == "bt"
                tcol2 = ICE if is_bt else SUCCESS
                auth = (p.get("auth", "") or "").upper()
                secured = (not is_bt) and any(s in auth for s in ("WPA", "WEP", "PSK", "SAE"))
                draw_circle(px0 + 30, ry + 8, 4, tcol2)
                text(monoB, "L" if secured else "o", px0 + 16, ry, 15, DANGER if secured else WARN)
                text(monoB, str(p.get("label", "?"))[:42], px0 + 44, ry, 16, TXT)
                text(mono, "BLE" if is_bt else "WiFi", px0 + 392, ry, 15, tcol2)
                text(mono, str(p.get("rssi", ""))[:5], px0 + 500, ry, 15, DIM)
                text(mono, str(p.get("channel", ""))[:4], px0 + 596, ry, 15, DIM)
            if len(pts) > maxrows:
                text(mono, "%d-%d / %d" % (cluster_scroll + 1, min(len(pts), cluster_scroll + maxrows), len(pts)),
                     px0 + pw - 96, pyy + ph - 24, 13, DIM)

        if menu_open:
            # dwell timer: show the item's description tooltip after TIP_DELAY seconds
            if (tab, sel) != tip_last:
                tip_last = (tab, sel); tip_since = t
            show_tip = (t - tip_since) >= TIP_DELAY
            draw_rectangle(0, by0, mw, bh, C(5, 8, 13, 238))
            draw_rectangle_gradient_h(mw - 120, by0, 120, bh, C(5, 8, 13, 238), C(5, 8, 13, 0))
            _rw, _rh, _step, _cham = 116, 46, 56, 10   # flat tech buttons: width, height, pitch, corner cut
            railw = _rw
            _y0 = by0 + 18
            _bgcut = C(5, 8, 13, 255)                   # panel-bg colour, used to chamfer a corner
            for i, (nm, cc, _) in enumerate(TABS):
                # Technical flat-HUD tab style (sci-fi UI ref): low dark bars with white
                # labels, a chamfered top-right corner, and category-colour accents —
                # left spine, ▸ arrow, index number, a little hatch block and an under-
                # tick. Selected = tinted fill + bright frame/spine; unselected = dark
                # with dim colour accents. Triangle winding matches the tooltip arrow.
                ty = _y0 + i * _step; on = i == tab
                _acc = cc if on else C(cc.r, cc.g, cc.b, 150)
                draw_rectangle(0, ty, _rw, _rh, C(17, 23, 33, 255) if on else C(12, 16, 24, 255))
                if on:                                  # active bar: category tint + bright frame
                    draw_rectangle(0, ty, _rw, _rh, C(cc.r, cc.g, cc.b, 40))
                    draw_rectangle_lines_ex(Rectangle(0, ty, _rw, _rh), 1, cc)
                draw_triangle(Vector2(float(_rw - _cham), float(ty)),      # chamfer the top-right corner
                              Vector2(float(_rw), float(ty + _cham)), Vector2(float(_rw), float(ty)), _bgcut)
                draw_rectangle(0, ty, 3, _rh, cc if on else C(cc.r, cc.g, cc.b, 170))   # left spine
                text(dispB, nm, 14, ty + (_rh - 24) / 2, 20, HI if on else C(190, 205, 220, 255), 1)
                # decorative index: raw (unscaled) and only drawn when the scaled tab
                # name leaves room for it, so it never overlaps the name at LARGE / XL
                _numx = _rw - 34
                if 14 + tw(dispB, nm, 20, 1) + 6 <= _numx:
                    text(mono, "%03d" % ((i + 1) * 2), _numx, ty + 3, 11, C(cc.r, cc.g, cc.b, 150), 1, raw=True)
                _ax, _ay = float(_rw - 17), ty + _rh / 2 + 1    # right-pointing arrow
                draw_triangle(Vector2(_ax, _ay - 5), Vector2(_ax, _ay + 5), Vector2(_ax + 7, _ay), _acc)
                for _h in range(0, 18, 5):              # hatch block to the right of the bar
                    draw_line_ex(Vector2(float(_rw + 8 + _h), float(ty + _rh - 6)),
                                 Vector2(float(_rw + 16 + _h), float(ty + 6)), 1.5,
                                 C(cc.r, cc.g, cc.b, 150 if on else 90))
                draw_rectangle(6, ty + _rh + 2, 22, 2, C(cc.r, cc.g, cc.b, 120))   # under-tick
            ix = railw + 48
            text(dispB, "// " + tname, ix, by0 + 20, 34, tcol if tname == "ATTACK" else HI, 2)
            draw_rectangle(ix, by0 + 58, 3, 24, tcol)
            _nets = bk.networks()
            if 0 <= msel < len(_nets):
                _tn = _nets[msel]; tgt = "target > %s - ch%s" % (_tn.ssid or "<hidden>", _tn.channel or "?")
            elif _nets:
                tgt = "%d networks - [C] select target" % len(_nets)
            else:
                tgt = "no target - run a scan first"
            text(mono, tgt, ix + 10, by0 + 60, 18, DIM)
            iy = by0 + 96
            # row height + item font grow together; everything below (visible-row
            # count, scrollbar, tooltip anchor) is derived from rowh, so enlarging
            # here keeps the scroll math correct with no hard-coded old height.
            rowh = max(26, min(34, (by1 - iy - 10) // max(1, len(items))))
            fsz = 21 if rowh >= 32 else (19 if rowh >= 28 else 17)
            # Scroll window: when the list is taller than the panel even at the
            # minimum row height (e.g. ADDONS), show only a window of rows that
            # follows the cursor, so the selected item is never off-screen.
            avail = by1 - iy - 10
            max_vis = max(1, avail // rowh)
            first = (max(0, min(sel - max_vis // 2, len(items) - max_vis))
                     if len(items) > max_vis else 0)
            last = min(len(items), first + max_vis)
            for i in range(first, last):
                it = items[i]
                k, label, icmd, iskey = it[0], it[1], it[2], it[3]
                on = i == sel; rowy = iy + (i - first) * rowh
                run, _badge = _item_state(iskey, iskey in running_keys)
                if on:
                    draw_rectangle(ix, rowy - 3, mw - ix - 300, rowh - 2, C(tcol.r, tcol.g, tcol.b, 36))
                    draw_rectangle(ix, rowy - 3, 3, rowh - 2, tcol)
                kc = tcol if on else C(54, 80, 106)
                kbh = min(22, rowh - 4)
                draw_rectangle(ix + 8, rowy, 30, kbh, kc)
                text(monoB, k, ix + 8 + (30 - tw(monoB, k, 18)) / 2, rowy + 1, 18, VOID if on else HI)
                lcol = (DANGER if tname == "ATTACK" else SUCCESS) if run else (HI if on else TXT)
                text(mono, label, ix + 50, rowy, fsz, lcol)
                if run or _badge:                # lit dot + "ON" (old version), or a setting's value
                    _ox = ix + 50 + int(tw(mono, label, fsz)) + 12
                    if run:
                        draw_circle(_ox, rowy + rowh // 2, 4, SUCCESS)
                    text(monoB, _badge, _ox + (10 if run else -2), rowy + 1, 15, SUCCESS if run else DIM)
            # scrollbar on the right of the list when it overflows the panel
            if len(items) > max_vis:
                trk_x = mw - 306; trk_y = iy - 2; trk_h = max_vis * rowh
                draw_rectangle(trk_x, trk_y, 3, trk_h, C(40, 56, 74, 170))
                thm_h = max(16, int(trk_h * max_vis / len(items)))
                thm_y = trk_y + int((trk_h - thm_h) * first / max(1, len(items) - max_vis))
                draw_rectangle(trk_x, thm_y, 3, thm_h, tcol)
            # dwell tooltip bubble (right of the panel, over the map, pointing left).
            # The box is clamped to the space between the header and the terminal; a
            # description taller than that scrolls (slow auto-scroll + [ / ] or PgUp/Dn).
            if show_tip and 0 <= sel < len(items):
                desc = MENU_DESC.get(items[sel][1], "")
                if desc:
                    tfs = 19; maxw = 360; pad = 12
                    lines = wrap_px(mono, desc, tfs, maxw)
                    _lh = line_h(tfs)
                    _slot = (by1 - 8) - (by0 + 8)            # vertical room between header + terminal
                    _tip_fit = max(1, (_slot - (pad * 2 - 6)) // _lh)   # lines that fit with no footer
                    _overflow = len(lines) > _tip_fit
                    # restart at the top whenever the selected item changes
                    _tk = items[sel][1]
                    if _tk != tip_key:
                        tip_key = _tk; tip_scroll = 0; tip_auto_t = t
                    if _overflow:
                        _vis = max(1, _tip_fit - 1)              # reserve one line for the footer hint
                        _maxs = max(0, len(lines) - _vis)
                        _moved = False
                        if is_key_pressed(KEY_RIGHT_BRACKET) or is_key_pressed(KEY_PAGE_DOWN):
                            tip_scroll = min(_maxs, tip_scroll + 1); _moved = True
                        if is_key_pressed(KEY_LEFT_BRACKET) or is_key_pressed(KEY_PAGE_UP):
                            tip_scroll = max(0, tip_scroll - 1); _moved = True
                        tip_scroll = max(0, min(tip_scroll, _maxs))
                        if _moved:
                            tip_auto_t = t                  # manual input restarts the dwell
                        else:                               # slow auto-scroll with pauses
                            _dw = 2.0 if tip_scroll == 0 else (2.5 if tip_scroll >= _maxs else 1.2)
                            if t - tip_auto_t >= _dw:
                                tip_auto_t = t
                                tip_scroll = 0 if tip_scroll >= _maxs else tip_scroll + 1
                        _show = lines[tip_scroll:tip_scroll + _vis]
                        _foot = "[ / ] PgUp/Dn  %d-%d/%d" % (
                            tip_scroll + 1, min(len(lines), tip_scroll + _vis), len(lines))
                        _wsrc = _show + [_foot]
                        _nrows = _vis + 1
                    else:
                        tip_scroll = 0
                        _show = lines; _foot = None; _wsrc = lines; _nrows = len(lines)
                    bwid = int(min(maxw, max(tw(mono, ln, tfs) for ln in _wsrc)) + pad * 2)
                    bhei = _lh * _nrows + pad * 2 - 6
                    rowy_sel = iy + (sel - first) * rowh
                    bxx = mw + 18
                    byy = int(min(max(rowy_sel - 8, by0 + 8), by1 - bhei - 8))
                    byy = max(by0 + 8, byy)                 # never push the top above the header
                    ay = int(min(byy + bhei - 10, max(byy + 10, rowy_sel + rowh // 2)))
                    draw_triangle(Vector2(bxx - 11, ay), Vector2(bxx, ay + 8),
                                  Vector2(bxx, ay - 8), C(12, 18, 27, 248))
                    draw_rectangle(bxx, byy, bwid, bhei, C(12, 18, 27, 248))
                    draw_rectangle_lines_ex(Rectangle(bxx, byy, bwid, bhei), 1, tcol)
                    draw_rectangle(bxx, byy, 3, bhei, tcol)
                    for li, ln in enumerate(_show):
                        text(mono, ln, bxx + pad, byy + pad + li * _lh, tfs, ICE)
                    if _foot is not None:
                        text(mono, _foot, bxx + pad, byy + pad + _vis * _lh, tfs, C(90, 150, 180, 255))
            # own clip if present, else fall back to the SYSTEM gorilla (not the human
            # char) so EXTRAS/CRISIS keep a gorilla until their own clips are added
            frames = (gchar_by_name.get(TABS[tab][0].lower())
                      or gchar_by_name.get("system") or [])
            spr = frames[int(t * GFPS) % len(frames)] if frames else char
            if spr:
                chh = bh * 0.74; scale = chh / spr.height; cww = spr.width * scale
                maxw = (mw - ix - 30) * 0.9
                if cww > maxw: scale = maxw / spr.width; cww = maxw; chh = spr.height * scale
                cxc = mw - 150; cx = cxc - cww / 2; cy = by1 - chh
                draw_texture_pro(spr, Rectangle(0, 0, spr.width, spr.height),
                                 Rectangle(cx, cy, cww, chh), Vector2(0, 0), 0.0,
                                 WHITE if not field else C(210, 225, 235, 255))
                lblw = tw(monoB, "OPERATOR", 17)
                text(monoB, "OPERATOR", cxc - lblw / 2, by0 + 36, 17, TEAL)
                q = "// " + QUIPS[int(t / 3) % len(QUIPS)]
                text(mono, q, cxc - tw(mono, q, 15) / 2, by0 + 58, 15, DIM)

        # HUD
        draw_rectangle(0, 0, W, HUD, C(10, 16, 24, 230)); draw_line(0, HUD, W, HUD, EDGE)
        lx = 20
        _brand = (("Watch", MAGENTA), ("Dogs", TEAL), ("Go", MAGENTA))
        if not field:                                   # all three glows in ONE additive batch...
            begin_blend_mode(BLEND_ADDITIVE)
            _blx = lx
            for part, pc in _brand:
                gtext(dispB, part, _blx, 15, 26, pc, 1, batched=True); _blx += tw(dispB, part, 26, 1)
            end_blend_mode()
        for part, pc in _brand:                         # ...then the solid letters over them
            text(dispB, part, lx, 15, 26, pc, 1)
            lx += tw(dispB, part, 26, 1)
        cx0 = int(lx) + 28
        # Right limit for the status chips: the left edge of the @name badge (or of
        # the IDLE/SCANNING pill when there is no name). On a narrow window this can
        # move left, so chips that would run under the badge drop their status suffix
        # instead of being overdrawn/cut (fixes "RADIO" clipped by @name).
        _sptxt_h = "SCANNING" if scanning else "IDLE"
        _spx_h = W - 360 - (tw(dispB, _sptxt_h, 22, 1) + 54)
        _chips_lim = (_spx_h - 168 if bk.wdg_username() else _spx_h) - 12
        esp_lbl = "ESP32" if bk.connected else ("ESP32 off" if bk.ok else "DEMO")
        gps_lbl = ("GPS %dsat" % bk.gps_sats()) if (bk.state and bk.state.gps_fix_valid) else ("GPS ..." if bk.gps_on else "GPS off")
        lora_run = bk.lora_on(); sdr_run = bk.sdr_on(); sdr_rail = bk.sdr_enabled()
        # LoRa: green when a mesh stack runs, amber when only the rail is powered
        # (SYSTEM > LoRa on, no stack picked yet), grey when off - like RADIO below.
        lora_run = bk.mesh_running()            # MeshCore or Meshtastic
        _lora_pwr = lora_run or bk.lora_rail()
        # RADIO: green when a mode is live (ADSB/433/SVC), amber when the rail is
        # powered but idle, grey when off — mirrors the OG ('SDR', _sdr_enabled) light.
        radio_lbl = ("RADIO " + (bk.sdr_mode().upper().replace("EMERGENCY", "SVC").replace("KEYHUNT", "433").replace("GRAB433", "CAP"))) if sdr_run \
            else ("RADIO rdy" if sdr_rail else "RADIO off")
        # Each chip: (full label, short label, on, warn). The coloured dot already
        # shows on/off/warn state, so when the full row would reach under the @name
        # badge / IDLE pill we fall back to short labels for ALL chips at once (a
        # per-chip fallback would let early chips hog the space and still clip RADIO).
        _chips = [
            (esp_lbl, esp_lbl.split(" ")[0], bk.connected, False),
            (gps_lbl, "GPS", bool(bk.state and bk.state.gps_fix_valid), bk.gps_on),
            ("LoRa" + (" ON" if lora_run else (" idle" if _lora_pwr else " off")), "LoRa", lora_run, _lora_pwr),
            (radio_lbl, "RADIO", sdr_run, sdr_rail),
        ]
        _full_end = cx0 + sum(26 + tw(mono, _f, 16) for _f, _, _, _ in _chips) + 16 * (len(_chips) - 1)
        _chips_short = _full_end > _chips_lim
        _hxx = cx0
        for _full, _sh, _on, _warn in _chips:
            _lb = _sh if _chips_short else _full
            _ccol = SUCCESS if _on else (WARN if _warn else DIM)
            draw_circle(int(_hxx), 28, 5, _ccol); text(mono, _lb, _hxx + 12, 20, 16, TXT)
            _hxx += 26 + tw(mono, _lb, 16) + 16
        # Update banners — centered just BELOW the top bar so they never overlap the
        # HUD widgets (LV/XP/scan all live inside the bar). If both are present they
        # stack one under the other instead of colliding.
        _bny = HUD + 10
        if bk.game_update_available():
            umsg = "GAME UPDATE AVAILABLE  [U]"
            uw = int(tw(monoB, umsg, 16)) + 26
            ux = (W - uw) // 2
            pulse = 120 + int(100 * abs(math.sin(t * 3)))
            draw_rectangle(ux, _bny, uw, 32, C(255, 46, 136, 46))
            draw_rectangle_lines_ex(Rectangle(ux, _bny, uw, 32), 2, C(255, 46, 136, pulse))
            text(monoB, umsg, ux + 13, _bny + 6, 16, MAGENTA)
            _bny += 38
        if bk.fw_update_available():
            fmsg = "FW UPDATE v%s  -  SYSTEM > Flash ESP32" % bk.fw_latest()
            fww = int(tw(monoB, fmsg, 16)) + 30
            fx = (W - fww) // 2
            fpulse = 120 + int(100 * abs(math.sin(t * 3)))
            draw_rectangle(fx, _bny, fww, 32, C(255, 176, 32, 54))
            draw_rectangle_lines_ex(Rectangle(fx, _bny, fww, 32), 2, C(255, 176, 32, fpulse))
            text(monoB, fmsg, fx + 15, _bny + 6, 16, WARN)
        sp_txt = "SCANNING" if scanning else "IDLE"
        spw = tw(dispB, sp_txt, 22, 1) + 54; spx = W - 360 - spw
        draw_rectangle_rounded(Rectangle(spx - 2, 10, spw + 4, 36), 0.35, 8, C(34, 211, 219, 120))
        draw_rectangle_rounded(Rectangle(spx, 12, spw, 32), 0.3, 8, C(12, 24, 30, 255))
        pr = 5 + (2 * abs(math.sin(t * 4)) if (scanning and not field) else 0)
        draw_circle(int(spx + 20), 28, pr, TEAL)
        (gtext if not field else text)(dispB, sp_txt, spx + 34, 17, 22, TEAL, 1)
        # WDGWars account name — matching pill just left of IDLE/SCANNING, with a
        # magenta->cyan gradient; fixed width so varying names don't shift the bar,
        # marquee-scrolls like an LED ticker when it's too long.
        _un = bk.wdg_username()
        if _un:
            _ut = "@" + _un
            unw = 152
            unx = int(spx - 16 - unw)   # int: scissor + gradient_h require int coords
            draw_rectangle_rounded(Rectangle(unx - 2, 10, unw + 4, 36), 0.35, 8, C(255, 46, 136, 110))
            draw_rectangle_rounded(Rectangle(unx, 12, unw, 32), 0.3, 8, C(10, 16, 24, 255))
            draw_rectangle_gradient_h(unx + 3, 14, unw - 6, 28, C(255, 46, 136, 55), C(34, 211, 219, 55))
            begin_blend_mode(BLEND_ADDITIVE)
            draw_circle(int(unx + 18), 28, 5 + abs(math.sin(t * 2.5)), MAGENTA)
            end_blend_mode()
            draw_circle(int(unx + 18), 28, 4, TEAL)
            _utw = tw(dispB, _ut, 18, 1)
            begin_scissor_mode(unx + 30, 12, unw - 36, 32)
            if _utw <= unw - 38:
                (gtext if not field else text)(dispB, _ut, unx + 30, 16, 18, HI, 1)
            else:
                _per = _utw + 36
                _o = (t * 42) % _per
                (gtext if not field else text)(dispB, _ut, int(unx + 30 - _o), 16, 18, HI, 1)
                (gtext if not field else text)(dispB, _ut, int(unx + 30 - _o + _per), 16, 18, HI, 1)
            end_scissor_mode()
        # level / rank title / XP bar (top-right)
        _xp = bk.xp(); _lvl = bk.level(); _title = bk.level_title()
        xp_txt = ("%.1fk" % (_xp / 1000.0)) if _xp >= 1000 else str(_xp)
        hdr = "LV %d  %s" % (_lvl, _title)
        hx2 = W - 20 - tw(monoB, hdr, 16)
        text(monoB, hdr, hx2, 9, 16, SUCCESS)
        cur, span = bk.xp_bar()
        xbw = 150; xbx = W - 20 - xbw; xby = 32
        draw_rectangle(xbx, xby, xbw, 7, C(20, 30, 44, 255))
        draw_rectangle(xbx, xby, int(xbw * max(0.0, min(1.0, cur / span))), 7, TEAL)
        # total XP left of the bar: bold and bright (was 13 px DIM - unreadable on the uConsole)
        text(monoB, xp_txt + " XP", xbx - 10 - tw(monoB, xp_txt + " XP", 17), xby - 5, 17, ICE)
        # hacker-hat identity chip (left of the LV header)
        hname, hrgb = bk.hat_profile(); hcol = C(hrgb[0], hrgb[1], hrgb[2])
        hcx = int(hx2 - 20 - tw(mono, hname, 14))
        begin_blend_mode(BLEND_ADDITIVE); draw_circle(hcx - 12, 17, 6 + abs(math.sin(t * 2)) * 2, C(hcol.r, hcol.g, hcol.b, 70)); end_blend_mode()
        draw_circle(hcx - 12, 17, 6, HI); draw_circle(hcx - 12, 17, 4, hcol)
        text(mono, hname, hcx, 10, 14, hcol if sum(hrgb) > 120 else HI)

        # TERMINAL (live ESP32 serial + backend events; demo when no backend)
        ty0 = H - STA - TRM
        draw_rectangle(0, ty0, W, TRM, C(8, 12, 18, 255)); draw_line(0, ty0, W, ty0, EDGE)
        text(mono, "TERMINAL", 20, ty0 + 8, 16, GHOST)
        _kcol = {"tx": TEAL, "ok": SUCCESS, "warn": WARN, "err": DANGER, "raw": TXT}
        # The terminal now scales with the Text size setting too. The visible line
        # count is derived from the scaled line height so the lines + caret always
        # fit the band, and the message column + clip follow the scaled timestamp.
        _tfs = 18
        _tstep = line_h(_tfs, 6)
        _ttop = ty0 + 32
        _tbot = ty0 + TRM - 6
        _tslots = max(2, (_tbot - _ttop) // _tstep)         # rows that fit incl. caret
        _tnlines = _tslots - 1
        _msgx = 20 + tw(mono, "00:00:00", _tfs) + 14        # msg column clears the timestamp
        _msgw = W - _msgx - 20
        tlines = ([(ts, msg, _kcol.get(k, TXT)) for (ts, msg, k) in bk.term[-_tnlines:]]
                  if (bk.ok and bk.term) else TERM[-_tnlines:])
        for i, (ts, msg, col) in enumerate(tlines):
            ly = _ttop + i * _tstep
            text(mono, ts, 20, ly, _tfs, GHOST)
            text(mono, clip_px(mono, msg, _tfs, _msgw), _msgx, ly, _tfs, col)
        cary = _ttop + len(tlines) * _tstep
        text(mono, "_", 20, cary, _tfs, TXT)
        if int(t * 2) % 2 == 0:
            draw_rectangle(20 + int(tw(mono, " ", _tfs)) + 2, cary + 3, 10, int(_tfs * _scale_box[0]) - 3, TEAL)


        # STATUS (real loot counters: all-time totals + live session)
        tot = bk.totals()
        fi = tot.get("wardriving", 0) + len(bk.networks())
        hs = tot.get("hc22000", 0) or tot.get("hccapx", 0) or tot.get("pcap", 0)
        pwd = tot.get("passwords", 0) + tot.get("et_captures", 0)
        pwn = tot.get("cracked", 0) + len(hacked)
        adsb = tot.get("adsb", 0)
        sy = H - STA
        draw_rectangle(0, sy, W, STA, VOID); draw_line(0, sy, W, sy, C(14, 20, 32, 255))
        text(mono, "Fi:", 20, sy + 10, 18, DIM)
        _fix = 20 + tw(mono, "Fi:", 18) + 6        # number sits just after the label at any text size
        text(monoB, str(fi), _fix, sy + 10, 18, TEAL)
        fx = _fix + tw(monoB, str(fi), 18) + 18
        # ("LoRa:IDLE" removed: it was a static label (always "IDLE") duplicating the
        # live LoRa state already shown by the header chip.)
        pre = "HS:%d PWD:%d PWN:%d" % (hs, pwd, pwn)
        text(mono, pre, fx, sy + 10, 18, DIM)
        _sx = fx + tw(mono, pre, 18) + 18            # next status segment
        if bk.sdr_on() and "adsb" in bk.sdr_mode():
            # ADS-B radar running: a lit, pulsing badge with the live aircraft count
            # (with a position / all heard) - the old version showed a dish + AC:n/m
            _al = "ADS-B ON"
            _act = "%d/%d AC" % (len(bk.aircraft()), bk.aircraft_total())
            _w1 = tw(monoB, _al, 18); _w2 = tw(mono, _act, 18)
            _bw = int(_w1 + _w2 + 44); _bh = min(int(18 * _scale_box[0]) + 8, STA - 6)
            _apulse = 90 + int(110 * abs(math.sin(t * 2.5)))
            # pulsing rim + dark fill, the same pill style as IDLE / @name in the HUD
            draw_rectangle_rounded(Rectangle(int(_sx) - 6, sy + 3, _bw + 4, _bh + 2), 0.4, 8,
                                   C(57, 255, 136, _apulse))
            draw_rectangle_rounded(Rectangle(int(_sx) - 4, sy + 4, _bw, _bh), 0.4, 8, C(8, 22, 16, 255))
            draw_circle(int(_sx) + 8, int(sy + 4 + _bh / 2), 4 + abs(math.sin(t * 3)), SUCCESS)
            text(monoB, _al, _sx + 20, sy + 10, 18, SUCCESS)
            text(mono, _act, _sx + 30 + _w1, sy + 10, 18, TXT)
            _sx += _bw + 14
        else:
            _al = "ADS-B:%d" % adsb                  # aircraft logged so far (all sessions)
            text(mono, _al, _sx, sy + 10, 18, DIM)
            _sx += tw(mono, _al, 18) + 24
        if bk.monitor_active():   # multi-card monitor test is live (SNIFF > Multi-Card Monitor)
            _mx = _sx
            text(mono, "MON:", _mx, sy + 10, 18, DIM)
            text(monoB, "TEST", _mx + tw(mono, "MON:", 18), sy + 10, 18, SUCCESS)
            _sx = _mx + tw(mono, "MON:", 18) + tw(monoB, "TEST", 18) + 18
        gps = bk.gps_text()
        gpsx = W - 20 - tw(monoB, gps, 18)
        text(monoB, gps, gpsx, sy + 10, 18, SUCCESS if (bk.state and bk.state.gps_fix_valid) else DIM)
        # battery indicator (left of the GPS coords)
        bpct = bk.read_battery()
        if bpct >= 0:
            bmv = bk.battery_mv()
            low_v = bool(bmv) and bmv < 3450          # AXP223 % lies under load; trust voltage
            bcol = DANGER if low_v else (SUCCESS if bpct > 25 else (WARN if bpct > 10 else DANGER))
            blink_b = (bpct > 10 and not low_v) or int(t * 3) % 2 == 0
            bxx = int(gpsx) - 90
            if blink_b:
                draw_rectangle_lines_ex(Rectangle(bxx, sy + 12, 26, 14), 1, bcol)
                draw_rectangle(bxx + 26, sy + 15, 2, 8, bcol)
                draw_rectangle(bxx + 2, sy + 14, int(22 * bpct / 100), 10, bcol)
            text(mono, ("%.2fV" % (bmv / 1000.0)) if low_v else ("%d%%" % bpct), bxx + 34, sy + 11, 16, bcol)
            # app version, tucked just left of the battery when the bar has room
            _vtxt = "v%s" % bk.game_version()
            _vx = bxx - 14 - tw(mono, _vtxt, 14)
            if _vx > max(340, _sx):                  # never under the ADS-B / MON segments
                text(mono, _vtxt, _vx, sy + 12, 14, DIM)

        # key hints — tucked UNDER the brand + module chips (not crammed above
        # them), in TXT so they actually read against the bar
        hint = ("MENU   <-/-> tab   UP/DOWN item   ENTER run   TAB/ESC close"
                if menu_open else ("MAP  TAB=menu  C=cluster  ENTER=open  SPACE=hack  `=loot  P=creds  M=balony%s  +/-=zoom  arrows=pan  0=home"
                                   % ("" if markers_on else ":WYL")))
        text(mono, hint, 20, 44, 15, TXT)
        # AC1200 nudge: both radios present but WiFi still routes to the ESP32 -> tell
        # the player where to switch. Goes quiet the moment scan/wardrive is on the host.
        if not menu_open and bk.radio_both() and not bk.radio_wifi_on_host():
            _ac = "AC1200 ready - SYSTEM>Radio routes WiFi scan/wardrive to it (no GPS needed)"
            text(monoB, clip_px(monoB, _ac, 16, W - 40), 20, 62, 16, TEAL)

        # fleet-key import dialog (no camera on the uConsole: type / paste / file)
        if input_mode == "fleetkey":
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 190))
            bw, bhh = 900, 250; bx = (W - bw) // 2; byv = (H - bhh) // 2
            cyber_panel(bx, byv, bw, bhh, TEAL)
            gtext(dispB, "IMPORT FLEET KEY", bx + 28, byv + 20, 24, HI, 1)
            text(mono, clip_px(mono, "WDGFLEET1:<32 hex>:<label>  from a Marauder / CardputerZero / phone QR.  Add ' force' to replace a different key.", 14, bw - 56),
                 bx + 28, byv + 54, 14, DIM)
            draw_rectangle(bx + 28, byv + 80, bw - 56, 34, C(5, 8, 13, 255))
            draw_rectangle_lines_ex(Rectangle(bx + 28, byv + 80, bw - 56, 34), 1, TEAL)
            _shown = input_buf + ("_" if int(t * 2) % 2 == 0 else " ")
            while len(_shown) > 1 and tw(monoB, _shown, 17) > bw - 76:   # scroll to keep the tail in the box
                _shown = _shown[1:]
            text(monoB, _shown, bx + 38, byv + 87, 17, HI)
            _fm, _fok = fleet_import_msg
            if _fm:
                text(monoB, clip_px(mono, _fm, 16, bw - 56), bx + 28, byv + 126, 16, SUCCESS if _fok else WARN)
            text(mono, clip_px(mono, "Empty + ENTER reads ~/.wdgo/fleet_import.txt.  Refused while the cluster runs (one core at a time).", 14, bw - 56),
                 bx + 28, byv + 160, 14, DIM)
            text(mono, "SECRET: this key controls the whole node fleet.", bx + 28, byv + 182, 14, WARN)
            text(mono, "[ENTER] import   [CTRL+V] paste   [ESC] close", bx + 28, byv + 214, 14, GHOST)

        # target-input dialog (Deauth/SAE bssid+ch, BT Tracker mac)
        if input_mode and input_mode != "fleetkey":
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 170))
            bw = 540
            _ebx = max(34, line_h(20, 10))                 # input box height (scaled)
            _y1 = 20; _y2 = _y1 + line_h(24, 6); _y3 = _y2 + line_h(15, 8)
            _y4 = _y3 + _ebx + 8
            bhh = _y4 + line_h(14, 10)
            bx = (W - bw) // 2; byv = (H - bhh) // 2
            cyber_panel(bx, byv, bw, bhh, tcol)
            ttl = "ENTER BSSID + CHANNEL" if input_mode == "bssid_ch" else "ENTER TARGET MAC"
            gtext(dispB, ttl, bx + 28, byv + _y1, 24, HI, 1)
            ex = "e.g.  AA:BB:CC:DD:EE:FF 6" if input_mode == "bssid_ch" else "e.g.  AA:BB:CC:DD:EE:FF"
            text(mono, ex, bx + 28, byv + _y2, 15, DIM)
            draw_rectangle(bx + 28, byv + _y3, bw - 56, _ebx, C(5, 8, 13, 255))
            draw_rectangle_lines_ex(Rectangle(bx + 28, byv + _y3, bw - 56, _ebx), 1, tcol)
            cur = input_buf + ("_" if int(t * 2) % 2 == 0 else " ")
            text(monoB, cur, bx + 38, byv + _y3 + 7, 20, HI)
            text(mono, "[ENTER] fire   [ESC] cancel", bx + 28, byv + _y4, 14, GHOST)

        # LOOT DATABASE / STATS screen
        if loot_screen:
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 255))
            for gx in range(0, W, 64): draw_line(gx, 46, gx, H, C(53, 230, 255, 7))
            draw_rectangle(0, 0, W, 46, C(9, 13, 20, 255)); draw_line(0, 46, W, 46, TEAL)
            gtext(dispB, "LOOT DATABASE", 24, 10, 26, HI, 1)
            text(mono, "// WatchDogsGo", 24 + tw(dispB, "LOOT DATABASE", 26, 1) + 16, 18, 16, DIM)
            text(mono, "[L] / [ESC] close", W - 20 - tw(mono, "[L] / [ESC] close", 14), 18, 14, DIM)
            tot = bk.totals()

            def col_header(cx, label):
                text(monoB, label, cx, 72, 15, TEAL, 3)
                draw_line(cx, 92, cx + 160, 92, C(53, 230, 255, 120))

            def stat(cx, yy, label, val, col):
                text(mono, label, cx, yy, 18, DIM)
                text(monoB, str(val), cx + 180 - tw(monoB, str(val), 18), yy, 18, col)

            def led(cx, yy, label, on, txt, col):
                text(mono, label, cx, yy, 18, DIM)
                c = col if on else C(90, 100, 110, 255)
                begin_blend_mode(BLEND_ADDITIVE); draw_circle(cx + 150, yy + 9, 6, C(c.r, c.g, c.b, 90)); end_blend_mode()
                draw_circle(cx + 150, yy + 9, 4, c)
                text(monoB, txt, cx + 162, yy, 16, c)

            # --- col 1: ALL-TIME TOTALS ---
            c1 = 60; col_header(c1, "ALL-TIME TOTALS"); yy = 108
            rows1 = [("Sessions", tot.get("sessions", 0), HI),
                     ("WiFi nets", tot.get("wardriving", 0), SUCCESS),
                     ("BT devices", tot.get("bt_devices", 0), TEAL),
                     ("Handshakes", tot.get("pcap", 0), DANGER),
                     ("HC22000", tot.get("hc22000", 0), DANGER),
                     ("Passwords", tot.get("passwords", 0) + tot.get("et_captures", 0), ICE),
                     ("Cracked", tot.get("cracked", 0), SUCCESS),
                     ("MC Nodes", tot.get("mc_nodes", 0), WARN),
                     ("MC Msgs", tot.get("mc_messages", 0), WARN),
                     ("ADS-B", tot.get("adsb", 0), ICE),
                     ("SVC alerts", tot.get("emergency", 0), DANGER),
                     ("Contacts", bk.contacts_count(), TEAL)]
            for lab, v, cc in rows1:
                stat(c1, yy, lab, v, cc); yy += 30

            # --- col 2: THIS SESSION + XP + badges ---
            c2 = 470; col_header(c2, "THIS SESSION"); yy = 108
            rows2 = [("WiFi", bk.scan_count(), SUCCESS),
                     ("Captures", len(bk.captures), ICE),
                     ("MC msgs", len(bk.mc_log), WARN)]
            for lab, v, cc in rows2:
                stat(c2, yy, lab, v, cc); yy += 30
            yy += 10
            text(monoB, "LV %d  %s" % (bk.level(), bk.level_title()), c2, yy, 20, SUCCESS); yy += 30
            cur, span = bk.xp_bar()
            draw_rectangle(c2, yy, 200, 10, C(20, 30, 44, 255))
            draw_rectangle(c2, yy, int(200 * max(0.0, min(1.0, cur / span))), 10, TEAL)
            text(mono, "%d XP" % bk.xp(), c2 + 210, yy - 3, 14, DIM); yy += 28
            text(monoB, "BADGES", c2, yy, 14, TEAL, 3); yy += 22
            BLAB = {"flipper": "FLP", "wardriver": "WDR", "meshcore": "MSH", "handshake_hunter": "HS",
                    "wpasec_uploader": "WPA", "evil_twin": "ET", "skywatch": "ADB",
                    "iot_hunter": "433", "emergency": "SVC"}
            BCOL = {"wardriver": TEAL, "meshcore": PURPLE, "handshake_hunter": MAGENTA,
                    "evil_twin": DANGER, "wpasec_uploader": SUCCESS, "flipper": WARN,
                    "skywatch": ICE, "iot_hunter": C(120, 220, 120), "emergency": C(255, 80, 80)}
            bx = c2; brow = 0
            for bid in sorted(bk.badges()):
                lab = BLAB.get(bid, bid[:3].upper()); col = BCOL.get(bid, WARN)
                bwc = int(tw(monoB, lab, 17)) + 16
                if bx + bwc > c2 + 360: bx = c2; brow += 1
                ry = yy + brow * 30
                draw_rectangle(bx, ry, bwc, 24, C(col.r, col.g, col.b, 34))
                draw_rectangle_lines_ex(Rectangle(bx, ry, bwc, 24), 1, col)
                text(monoB, lab, bx + 8, ry + 4, 17, col); bx += bwc + 8

            # --- col 3: STATUS ---
            c3 = 900; col_header(c3, "STATUS"); yy = 108
            led(c3, yy, "ESP32", bk.connected, "ONLINE" if bk.connected else "OFFLINE",
                SUCCESS if bk.connected else DANGER); yy += 30
            gfix = bool(bk.state and bk.state.gps_fix_valid)
            led(c3, yy, "GPS", gfix, ("FIX %dsat" % bk.gps_sats()) if gfix else ("SEARCH" if bk.gps_on else "N/A"),
                SUCCESS if gfix else (WARN if bk.gps_on else DANGER)); yy += 30
            led(c3, yy, "LoRa", bk.lora_on(), "ON" if bk.lora_on() else "OFF", SUCCESS if bk.lora_on() else DANGER); yy += 30
            led(c3, yy, "RADIO", bk.sdr_on(), (bk.sdr_mode().upper() or "ON") if bk.sdr_on() else "OFF",
                SUCCESS if bk.sdr_on() else DANGER); yy += 30
            _bmv = bk.battery_mv(); _bpct = bk.read_battery(); _blow = bool(_bmv) and _bmv < 3450
            led(c3, yy, "BATT", not _blow,
                ("%d%% %.2fV" % (_bpct, _bmv / 1000.0)) if _bmv else ("%d%%" % _bpct),
                DANGER if _blow else (SUCCESS if _bpct > 25 else WARN)); yy += 30
            ops = []
            if scanning: ops.append("SCAN")
            if bk.state and bk.state.evil_twin_running: ops.append("ET")
            if bk.state and bk.state.portal_running: ops.append("EP")
            if bk.lora_on(): ops.append("MESH")
            led(c3, yy, "Active", bool(ops), " ".join(ops) if ops else "idle", TEAL if ops else DIM); yy += 40
            text(mono, "REPO: %s" % (bk.app_dir.split("/")[-1] if bk.app_dir else "?"), c3, yy, 14, GHOST)

            # --- SESSION LOG (journal): per-session archive, like a case drawer ---
            jy = 474
            draw_line(40, jy, W - 40, jy, C(53, 230, 255, 70))
            if t - loot_log_refresh_t > 15.0:         # auto-refresh (background, no flicker)
                loot_log_refresh_t = t
                bk.sessions_refresh()
            _sess = bk.sessions()
            text(monoB, "SESSION LOG", 60, jy + 12, 15, TEAL, 3)
            if _sess is not None:
                _emp = bk.sessions_empty()
                _note = "%d events" % len(_sess) + ("   %d empty hidden" % _emp if _emp else "")
                text(mono, _note, 62 + tw(monoB, "SESSION LOG", 15, 3) + 16, jy + 14, 14, DIM)
            text(mono, "[UP/DOWN] select  [ENTER] open  [X] delete",
                 W - 60 - tw(mono, "[UP/DOWN] select  [ENTER] open  [X] delete", 13), jy + 14, 13, GHOST)
            _ly0 = jy + 40
            _rowh = 30
            _rows = max(1, (H - 28 - _ly0) // _rowh)
            if _sess is None:
                text(mono, "indexing session archive...", 60, _ly0 + 6, 16, DIM)
            elif not _sess:
                text(mono, "no sessions recorded yet", 60, _ly0 + 6, 16, DIM)
            else:
                loot_log_sel = max(0, min(loot_log_sel, len(_sess) - 1))
                if loot_log_sel < loot_log_scroll:
                    loot_log_scroll = loot_log_sel
                elif loot_log_sel >= loot_log_scroll + _rows:
                    loot_log_scroll = loot_log_sel - _rows + 1
                loot_log_scroll = max(0, min(loot_log_scroll, max(0, len(_sess) - _rows)))
                _upl = bk.uploaded_sessions()     # cached set of fully-uploaded names
                for _i, _s in enumerate(_sess[loot_log_scroll:loot_log_scroll + _rows]):
                    _ry = _ly0 + _i * _rowh
                    _abs = loot_log_scroll + _i
                    if _abs == loot_log_sel:                 # selection highlight
                        draw_rectangle(44, _ry - 2, W - 88, _rowh - 2, C(34, 211, 219, 30))
                        draw_rectangle(44, _ry - 2, 3, _rowh - 2, TEAL)
                    _fc = SUCCESS if _s["n"] else C(90, 100, 110, 255)
                    draw_rectangle(62, _ry + 1, 10, 4, _fc)                 # folder tab
                    draw_rectangle(60, _ry + 4, 24, 16, C(_fc.r, _fc.g, _fc.b, 45))
                    draw_rectangle_lines_ex(Rectangle(60, _ry + 4, 24, 16), 1, _fc)
                    _nm = _s["name"]
                    _dnm = _nm[:10] + "   " + _nm[11:].replace("-", ":")
                    text(monoB, _dnm, 98, _ry + 2, 17, HI if _abs == loot_log_sel else (TXT if _s["n"] else DIM))
                    _c = _s["counts"]
                    _parts = []
                    for _k, _lab in (("wifi", "wifi"), ("bt", "bt"), ("hs", "hs"),
                                     ("mc", "mc"), ("adsb", "adsb")):
                        if _c[_k]:
                            _parts.append("%d %s" % (_c[_k], _lab))
                    _summ = "   ".join(_parts) if _parts else "empty"
                    text(mono, _summ, 360, _ry + 3, 15,
                         ICE if _parts else C(90, 100, 110, 255))
                    # WDGWars upload state (only meaningful for sessions with data)
                    if _s["n"]:
                        _sent = _s["name"] in _upl
                        _bt = "SENT" if _sent else "PENDING"
                        _bc = SUCCESS if _sent else C(120, 150, 170, 255)
                        text(mono, _bt, W - 96 - tw(mono, _bt, 13), _ry + 3, 13, _bc)
                if len(_sess) > _rows:
                    _pg = "%d / %d" % (loot_log_sel + 1, len(_sess))
                    text(mono, _pg, W - 60 - tw(mono, _pg, 13), H - 22, 13, DIM)

        # SESSION drill-in: open a session folder like a case file
        if loot_detail is not None:
            _s = loot_detail
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 220))
            pw, ph = 880, 540; px0 = (W - pw) // 2; py0 = (H - ph) // 2
            cyber_panel(px0, py0, pw, ph, TEAL)
            _nm = _s["name"]
            gtext(dispB, "SESSION  " + _nm[:10] + "   " + _nm[11:].replace("-", ":"),
                  px0 + 28, py0 + 20, 24, HI, 1)
            _c = _s["counts"]; _cx = px0 + 28
            for _lab, _k, _col in (("WiFi", "wifi", SUCCESS), ("BT", "bt", TEAL),
                                   ("Handshakes", "hs", DANGER), ("MeshCore", "mc", PURPLE),
                                   ("ADS-B", "adsb", ICE)):
                _v = _c.get(_k, 0)
                text(mono, _lab, _cx, py0 + 60, 14, DIM)
                text(monoB, str(_v), _cx, py0 + 78, 20, _col if _v else C(90, 100, 110, 255))
                _cx += 158
            draw_line(px0 + 24, py0 + 112, px0 + pw - 24, py0 + 112, C(53, 230, 255, 120))
            text(mono, "FILES (%d)" % len(loot_detail_files), px0 + 28, py0 + 120, 14, TEAL)
            _fly = py0 + 146; _flh = 24; _fmax = max(1, (ph - 196) // _flh)
            if not loot_detail_files:
                text(mono, "no files in this session folder", px0 + 28, _fly + 6, 16, DIM)
            else:
                loot_detail_sel = max(0, min(loot_detail_sel, len(loot_detail_files) - 1))
                if loot_detail_sel < loot_detail_scroll:
                    loot_detail_scroll = loot_detail_sel
                elif loot_detail_sel >= loot_detail_scroll + _fmax:
                    loot_detail_scroll = loot_detail_sel - _fmax + 1
                loot_detail_scroll = max(0, min(loot_detail_scroll, max(0, len(loot_detail_files) - _fmax)))
                for _i, _f in enumerate(loot_detail_files[loot_detail_scroll:loot_detail_scroll + _fmax]):
                    _ry = _fly + _i * _flh
                    _fabs = loot_detail_scroll + _i
                    if _fabs == loot_detail_sel:
                        draw_rectangle(px0 + 28, _ry - 2, pw - 56, _flh - 2, C(34, 211, 219, 30))
                        draw_rectangle(px0 + 28, _ry - 2, 3, _flh - 2, TEAL)
                    _sz = _f["size"]
                    _szs = ("%d B" % _sz if _sz < 1024 else
                            ("%.1f KB" % (_sz / 1024) if _sz < 1048576 else "%.1f MB" % (_sz / 1048576)))
                    draw_circle(px0 + 40, _ry + 9, 2, TEAL)
                    text(mono, _f["name"][:78], px0 + 50, _ry, 16,
                         HI if _fabs == loot_detail_sel else TXT)
                    text(mono, _szs, px0 + pw - 36 - tw(mono, _szs, 15), _ry, 15, DIM)
                if len(loot_detail_files) > _fmax:
                    _fpg = "%d / %d" % (loot_detail_sel + 1, len(loot_detail_files))
                    text(mono, _fpg, px0 + pw - 28 - tw(mono, _fpg, 13), py0 + ph - 52, 13, DIM)
            _dh = "[UP/DOWN] select   [ENTER] preview   [X] delete session   [ESC] back"
            if _c.get("adsb"):
                _dh = "[A] aircraft tracks   " + _dh
            text(mono, _dh, px0 + 28, py0 + ph - 30, 14, TEAL if _c.get("adsb") else GHOST)

        # FILE preview inside a session (text lines or hex dump)
        if loot_preview is not None:
            _pv = loot_preview
            draw_rectangle(0, 0, W, H, C(2, 4, 7, 236))
            pw, ph = 1060, 604; px0 = (W - pw) // 2; py0 = (H - ph) // 2
            cyber_panel(px0, py0, pw, ph, ICE)
            _fn = (loot_detail_files[loot_detail_sel]["name"]
                   if loot_detail_files and 0 <= loot_detail_sel < len(loot_detail_files) else "")
            gtext(dispB, _fn[-52:] if len(_fn) > 52 else _fn, px0 + 28, py0 + 20, 22, HI, 1)
            _kind = _pv.get("kind", "text")
            _meta = "%s   %d B%s" % (_kind.upper(), _pv.get("size", 0),
                                     "   truncated" if _pv.get("truncated") else "")
            text(mono, _meta, px0 + pw - 28 - tw(mono, _meta, 14), py0 + 26, 14, DIM)
            draw_line(px0 + 24, py0 + 56, px0 + pw - 24, py0 + 56, C(130, 220, 255, 120))
            _lines = _pv.get("lines", [])
            _lh = 18; _ly = py0 + 70; _lmax = max(1, (ph - 108) // _lh)
            loot_preview_scroll = max(0, min(loot_preview_scroll, max(0, len(_lines) - _lmax)))
            if not _lines:
                text(mono, "(empty file)", px0 + 28, _ly, 16, DIM)
            for _i, _ln in enumerate(_lines[loot_preview_scroll:loot_preview_scroll + _lmax]):
                text(mono, _ln[:130], px0 + 28, _ly + _i * _lh, 15,
                     ICE if _kind == "binary" else TXT)
            if len(_lines) > _lmax:
                _ppg = "line %d-%d / %d" % (loot_preview_scroll + 1,
                                            min(loot_preview_scroll + _lmax, len(_lines)), len(_lines))
                text(mono, _ppg, px0 + pw - 28 - tw(mono, _ppg, 13), py0 + ph - 30, 13, DIM)
            text(mono, "[UP/DOWN] scroll   [PgUp/PgDn] page   [ESC] back",
                 px0 + 28, py0 + ph - 30, 14, GHOST)

        # ADS-B TRACKS of one session: tracks coloured by altitude + receiver coverage
        if loot_adsb is not None:
            import adsb_tracks as _at
            _ad = loot_adsb
            draw_rectangle(0, 0, W, H, C(2, 4, 7, 240))
            pw, ph = W - 60, H - 40; px0, py0 = 30, 20
            cyber_panel(px0, py0, pw, ph, ICE)
            _nm = loot_detail["name"] if loot_detail else ""
            gtext(dispB, "ADS-B TRACKS  " + _nm[:10] + "  " + _nm[11:].replace("-", ":"), px0 + 24, py0 + 16, 22, HI, 1)
            _ids = sorted(_ad["tracks"], key=lambda k: -len(_ad["tracks"][k]["pts"]))
            # map area (square, left) and list (right)
            ms = min(ph - 110, pw - 360); mx0, my0 = px0 + 24, py0 + 58
            mcx, mcy = mx0 + ms / 2.0, my0 + ms / 2.0
            draw_rectangle(int(mx0), int(my0), int(ms), int(ms), C(6, 10, 16, 255))
            draw_rectangle_lines_ex(Rectangle(mx0, my0, ms, ms), 1, C(53, 230, 255, 70))
            _rx = _ad["receiver"]
            if _ad["bounds"] and _rx:
                _lat0, _lon0 = _rx
                _kx = 111.32 * max(0.05, math.cos(math.radians(_lat0)))
                _far = 1.0
                for _tr in _ad["tracks"].values():
                    for _p in _tr["pts"]:
                        _far = max(_far, abs((_p[2] - _lon0) * _kx), abs((_p[1] - _lat0) * 111.32))
                _ppk = (ms / 2.0 - 14) / (_far * 1.05)             # pixels per km
                def _xy(lat, lon):
                    return (mcx + (lon - _lon0) * _kx * _ppk, mcy - (lat - _lat0) * 111.32 * _ppk)
                begin_scissor_mode(int(mx0), int(my0), int(ms), int(ms))
                if loot_adsb_cov and _ad["max_km"] > 0:
                    # coverage: one shaded wedge per 10 degrees out to the farthest aircraft
                    # heard in that direction (empty directions stay empty) - drawn UNDER
                    # everything, so it never reads as a track
                    _cv = _ad["coverage"]; _n = len(_cv); _sw = 360.0 / _n
                    for _si in range(_n):
                        if _cv[_si] > 0:
                            draw_circle_sector(Vector2(mcx, mcy), _cv[_si] * _ppk, _si * _sw - 90.0,
                                               (_si + 1) * _sw - 90.0, 4, C(130, 220, 255, 26))
                for _rk in (5, 10, 25, 50, 100, 200, 400):          # range rings, labelled on the
                    if _rk * _ppk < ms / 2.0 - 4 and _rk * _ppk > 22:   # right edge, off the tracks
                        draw_circle_lines(int(mcx), int(mcy), _rk * _ppk, C(53, 230, 255, 45))
                        text(mono, "%d km" % _rk, int(mcx + _rk * _ppk + 3), int(mcy - 6), 11, C(53, 230, 255, 120))
                _hl = _ids[loot_adsb_sel] if 0 <= loot_adsb_sel < len(_ids) else None
                for _ic in sorted(_ids, key=lambda k: k == _hl):    # highlighted one drawn last
                    _pp = _ad["tracks"][_ic]["pts"]
                    _al = 255 if (_hl is None or _ic == _hl) else 60
                    _th = 3 if _ic == _hl else 2
                    for _a, _b2 in zip(_pp, _pp[1:]):
                        if _b2[0] - _a[0] > 600:                    # gap > 10 min: do not join
                            continue
                        _r, _g, _bb = _at.alt_color(_b2[3])
                        draw_line_ex(Vector2(*_xy(_a[1], _a[2])), Vector2(*_xy(_b2[1], _b2[2])), _th, C(_r, _g, _bb, _al))
                    if _pp:
                        _ex, _ey = _xy(_pp[-1][1], _pp[-1][2])
                        _r, _g, _bb = _at.alt_color(_pp[-1][3])
                        draw_circle(int(_ex), int(_ey), 3 if _ic != _hl else 5, C(_r, _g, _bb, _al))
                        if _hl is None or _ic == _hl:                # keep the label inside the map
                            _lb = _ad["tracks"][_ic]["callsign"] or _ic
                            _lw = tw(mono, _lb, 12)
                            _lx = _ex + 6 if _ex + 6 + _lw < mx0 + ms - 4 else _ex - 6 - _lw
                            _ly = min(max(_ey - 7, my0 + 18), my0 + ms - 16)
                            text(mono, _lb, int(_lx), int(_ly), 12, C(232, 240, 248, _al))
                        if len(_pp) > 1:                              # start of the track: a small ring
                            _sx, _sy = _xy(_pp[0][1], _pp[0][2])
                            _r0, _g0, _b0 = _at.alt_color(_pp[0][3])
                            draw_circle_lines(int(_sx), int(_sy), 3, C(_r0, _g0, _b0, _al))
                draw_circle(int(mcx), int(mcy), 5, SUCCESS)                 # receiver
                draw_circle_lines(int(mcx), int(mcy), 9, SUCCESS)
                end_scissor_mode()
                text(monoB, "N", int(mcx - 4), int(my0 + 4), 14, ICE)
            else:
                text(mono, "no positions in this session", int(mx0 + 20), int(my0 + 20), 16, DIM)
            # right column: stats, legend, aircraft list
            lx = int(mx0 + ms + 24); ly = int(my0)
            _src = {"gps-log": "GPS during the session", "wardriving": "session wardriving fixes",
                    "gps-now": "current GPS (no fix saved in the session)",
                    "estimate": "ESTIMATED from the aircraft heard"}.get(_ad["rx_source"], "unknown")
            text(monoB, "%d aircraft   %d positions" % (_ad["n_aircraft"], _ad["n_points"]), lx, ly, 16, HI); ly += 24
            _mc = _ad["tracks"].get(_ad["max_icao"], {}).get("callsign") or _ad["max_icao"]
            text(mono, "max range  %.0f km  (%s)" % (_ad["max_km"], _mc), lx, ly, 15, ICE); ly += 22
            text(mono, "receiver: " + _src, lx, ly, 13, WARN if _ad["rx_source"] in ("estimate", "gps-now") else DIM); ly += 20
            text(mono, "o start  * last position   shaded = farthest heard per 10 deg", lx, ly, 12, DIM); ly += 22
            for _ai, (_alab, _aft) in enumerate((("0", 0), ("10k", 10000), ("20k", 20000), ("30k", 30000), ("40k ft", 40000))):
                _r, _g, _bb = _at.alt_color(_aft)
                draw_rectangle(lx + _ai * 52, ly, 46, 6, C(_r, _g, _bb, 255))
                text(mono, _alab, lx + _ai * 52, ly + 9, 12, DIM)
            ly += 34
            _lrows = max(1, (py0 + ph - 60 - ly) // 22)
            _top = max(0, min(loot_adsb_sel - _lrows // 2, max(0, len(_ids) - _lrows)))
            for _li, _ic in enumerate(_ids[_top:_top + _lrows]):
                _tr = _ad["tracks"][_ic]; _pp = _tr["pts"]
                _sel = (_top + _li) == loot_adsb_sel
                if _sel:
                    draw_rectangle(lx - 6, ly - 2, pw - (lx - px0) - 18, 21, C(34, 211, 219, 35))
                _r, _g, _bb = _at.alt_color(max(p[3] for p in _pp))
                draw_rectangle(lx, ly + 6, 8, 8, C(_r, _g, _bb, 255))
                _dur = (_pp[-1][0] - _pp[0][0]) // 60 if _pp else 0
                text(mono, "%-8s %s  %5d ft  %3d pts  %2d min" % ((_tr["callsign"] or "-")[:8], _ic,
                     max(p[3] for p in _pp), len(_pp), _dur), lx + 16, ly, 14, HI if _sel else TXT)
                ly += 22
            if loot_adsb_msg:
                text(mono, loot_adsb_msg[:110], px0 + 24, py0 + ph - 50, 13, SUCCESS)
            text(mono, "[UP/DOWN] highlight aircraft   [C] coverage %s   [K] export KML   [ESC] back"
                 % ("on" if loot_adsb_cov else "off"), px0 + 24, py0 + ph - 28, 14, TEAL)

        # MeshCore REGION picker
        if mesh_screen:
            _mt = (mesh_pick == "meshtastic")
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 215))
            pw, ph = 880, 420; px0 = (W - pw) // 2; py0 = (H - ph) // 2
            _acc = C(45, 220, 130) if _mt else PURPLE
            cyber_panel(px0, py0, pw, ph, _acc)
            gtext(dispB, "MESH MESSAGING", px0 + 28, py0 + 20, 26, HI, 1)
            _act = bk.mesh_stack()
            _am = ("active: " + _act) if _act else "active: none"
            text(mono, _am, px0 + pw - 28 - tw(mono, _am, 14), py0 + 28, 14, DIM)
            draw_line(px0 + 24, py0 + 58, px0 + pw - 24, py0 + 58,
                      C(_acc.r, _acc.g, _acc.b, 120))
            _rows = ["stack", "region"] + (["preset", "name"] if _mt else []) + ["start"]
            mesh_sel = max(0, min(mesh_sel, len(_rows) - 1))
            if _mt:
                _reg = next((l for k, l in bk.mt_regions() if k == bk.mt_region_current()),
                            bk.mt_region_current())
                _pre = next((l for k, l in bk.mt_presets() if k == bk.mt_preset_current()),
                            bk.mt_preset_current())
            else:
                _reg = next((r[1] for r in bk.mc_regions() if r[0] == bk.mc_region_current()),
                            bk.mc_region_current())
                _pre = ""
            if mesh_name_edit:
                _nm = mesh_name_buf + ("_" if int(t * 2) % 2 == 0 else " ")
            else:
                _nm = bk.mt_name() or "(auto: your identity)"
            _vals = {"stack": "Meshtastic" if _mt else "MeshCore",
                     "region": _reg, "preset": _pre, "name": _nm}
            _rlab = {"stack": "STACK", "region": "REGION / BAND",
                     "preset": "PRESET", "name": "NAME"}
            ry = py0 + 80
            for ri, rk in enumerate(_rows):
                row_selected = (ri == mesh_sel)   # local only: never touch the menu's `sel`
                if row_selected:
                    draw_rectangle(px0 + 20, ry - 4, pw - 40, 34, C(34, 211, 219, 30))
                    draw_rectangle(px0 + 20, ry - 4, 3, 34, TEAL)
                if rk == "start":
                    gtext(dispB, "[ENTER]  START & CHAT", px0 + 36, ry,
                          22, SUCCESS if row_selected else TEAL, 1)
                else:
                    text(monoB, _rlab[rk], px0 + 36, ry, 16, TEAL)
                    if rk == "name":
                        _vt = _vals[rk]            # arrows don't apply; ENTER edits
                    else:
                        _vt = ("< %s >" % _vals[rk]) if row_selected else _vals[rk]
                    text(mono, clip_px(mono, str(_vt), 18, px0 + pw - 28 - (px0 + 270)),
                         px0 + 270, ry, 18, HI if row_selected else TXT)
                ry += 42
            _hint = ("[TYPE] name   [ENTER] save   [ESC] cancel" if mesh_name_edit
                     else "[UP/DOWN] row   [LEFT/RIGHT] change   [ENTER] edit/start   [ESC] back")
            text(mono, _hint, px0 + 28, py0 + ph - 32, 15, TEAL)

        if mc_region_screen:
            regs = bk.mc_regions()
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 210))
            pw, ph = 620, min(560, 140 + len(regs) * 34); px0 = (W - pw) // 2; py0 = (H - int(ph)) // 2
            cyber_panel(px0, py0, pw, int(ph), PURPLE)
            gtext(dispB, "MESHCORE  //  SELECT REGION", px0 + 28, py0 + 20, 24, HI, 1)
            curk = bk.mc_region_current()
            curl = next((l for k, l, f in regs if k == curk), curk)
            text(mono, "current: " + curl, px0 + 28, py0 + 54, 15, TEAL)
            draw_line(px0 + 24, py0 + 78, px0 + pw - 24, py0 + 78, C(178, 59, 214, 120))
            yy = py0 + 92
            for i, (k, lab, freq) in enumerate(regs):
                on = i == mc_region_sel; ry = yy + i * 34
                if on:
                    draw_rectangle(px0 + 24, ry - 4, pw - 48, 30, C(178, 59, 214, 44)); draw_rectangle(px0 + 24, ry - 4, 3, 30, PURPLE)
                text(monoB, lab[:34], px0 + 36, ry, 18, HI if on else TXT)
                text(mono, "%.3f MHz" % (freq / 1e6) if freq else "", px0 + pw - 170, ry, 15, DIM)
            text(mono, "[UP/DOWN] select    [ENTER] set & retune    [ESC] cancel", px0 + 28, py0 + int(ph) - 30, 15, TEAL)

        # CAPTURED DATA viewer — two tabs: Evil Twin / portal creds + WPA-sec cracks
        if maps_screen:
            # re-merge once the background catalogue fetch publishes a new snapshot
            if maps_cat["snap"] is not _maps_snap_seen:
                maps_refresh()
            # poll active downloads: refresh the list when one finishes/errors
            _finished = [pid for pid, d in maps_dl.items() if not d.alive()]
            for pid in _finished:
                _p = maps_dl[pid].progress()
                if _p["state"] == "done": maps_msg = ("%s installed" % pid, True)
                elif _p["state"] == "error": maps_msg = ("%s: %s" % (pid, _p["err"]), False)
                elif _p["state"] == "canceled": maps_msg = ("%s canceled" % pid, False)
                del maps_dl[pid]; maps_refresh()

            def _gb(n):
                if n <= 0: return "-"
                if n >= 1 << 30: return "%.1f GB" % (n / (1 << 30))
                if n >= 1 << 20: return "%.0f MB" % (n / (1 << 20))
                return "%.0f KB" % (n / (1 << 10))
            _ST = {"installed": (SUCCESS, "INSTALLED"), "available": (ICE, "AVAILABLE"),
                   "downloading": (WARN, "DOWNLOADING"), "partial": (WARN, "PARTIAL"),
                   "soon": (DIM, "SOON")}
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 215))
            pw, ph = 960, 560; px0 = (W - pw) // 2; py0 = (H - ph) // 2
            cyber_panel(px0, py0, pw, ph, ICE)
            gtext(dispB, "OFFLINE MAPS", px0 + 28, py0 + 20, 24, HI, 1)
            _src = "catalog: %s" % (maps_info.get("source", "?"))
            if maps_info.get("source") == "live":
                _src += "  (%s)" % ("signed" if maps_info.get("signed") else "unsigned")
            elif maps_info.get("err"):
                _src += "  - " + maps_info["err"]
            text(mono, _src, px0 + 28, py0 + 56, 14, DIM)
            text(mono, "free disk: " + _gb(maps_free),
                 px0 + pw - 28 - tw(mono, "free disk: " + _gb(maps_free), 14), py0 + 56, 14, DIM)
            # the map renderer failed to load (usually its Python deps aren't
            # installed after a [U] that changed requirements) -> point at [R].
            if _wmp_state.get("map") is None and (bk.deps_stale() or "Error" in (_wmp_state.get("err") or "")):
                text(monoB, "map engine not loaded - run [R] reinstall deps in SYSTEM > Update Game",
                     px0 + 28, py0 + 72, 14, WARN)
                draw_line(px0 + 24, py0 + 94, px0 + pw - 24, py0 + 94, C(130, 220, 255, 120))
            else:
                draw_line(px0 + 24, py0 + 82, px0 + pw - 24, py0 + 82, C(130, 220, 255, 120))

            ly = py0 + 98; rh = 52; maxrows = (py0 + ph - 70 - ly) // rh
            maps_scroll = max(0, min(maps_scroll, max(0, len(maps_rows) - maxrows)))
            if maps_sel < maps_scroll: maps_scroll = maps_sel
            if maps_sel >= maps_scroll + maxrows: maps_scroll = maps_sel - maxrows + 1
            for i, r in enumerate(maps_rows[maps_scroll:maps_scroll + maxrows]):
                gi = maps_scroll + i; ry = ly + i * rh; on = gi == maps_sel
                col, lbl = _ST.get(r["status"], (DIM, r["status"].upper()))
                if on:
                    draw_rectangle(px0 + 24, ry - 4, pw - 48, rh - 4, C(col.r, col.g, col.b, 26))
                    draw_rectangle(px0 + 24, ry - 4, 3, rh - 4, col)
                draw_circle(px0 + 44, ry + 14, 4, col)
                text(monoB, r["name"], px0 + 62, ry, 20, HI if on else TXT)
                _sub = "release %s" % (r["release"] or "?")
                if r["status"] in ("installed", "partial"):
                    _sub += "   on disk %s" % _gb(r["bytes"])
                elif r["size"]:
                    _sub += "   ~%s" % _gb(r["size"])
                text(mono, _sub, px0 + 62, ry + 24, 14, DIM)
                # status / progress at the right
                d = maps_dl.get(r["id"])
                if d and d.alive():
                    p = d.progress()
                    _bw = 220; _bx = px0 + pw - 40 - _bw; _byy = ry + 10
                    draw_rectangle(_bx, _byy, _bw, 12, C(10, 16, 24, 255))
                    draw_rectangle(_bx, _byy, int(_bw * p["frac"]), 12, WARN)
                    draw_rectangle_lines_ex(Rectangle(_bx, _byy, _bw, 12), 1, C(col.r, col.g, col.b, 160))
                    _pt = "%d%%  %s" % (int(p["frac"] * 100), _gb(p["done_bytes"]))
                    text(mono, _pt, _bx + _bw - tw(mono, _pt, 13) + 0, ry - 2, 13, WARN)
                else:
                    _lw = int(tw(monoB, lbl, 14))
                    draw_rectangle(px0 + pw - 40 - _lw - 16, ry + 6, _lw + 16, 22, C(col.r, col.g, col.b, 40))
                    text(monoB, lbl, px0 + pw - 40 - _lw - 8, ry + 9, 14, col)

            # footer: contextual key hints + status line
            _fy = py0 + ph - 54
            draw_line(px0 + 24, _fy, px0 + pw - 24, _fy, C(130, 220, 255, 90))
            _row = maps_rows[maps_sel] if maps_rows else None
            if _row:
                _d = maps_dl.get(_row["id"])
                if _d and _d.alive(): _hint = "[ENTER] cancel   [R] refresh   [ESC] back"
                elif _row["status"] in ("available", "partial"): _hint = "[ENTER] download   [X] delete   [R] refresh   [ESC] back"
                elif _row["status"] == "installed": _hint = "[X] delete   [R] refresh   [ESC] back"
                else: _hint = "[R] refresh   [ESC] back"
            else:
                _hint = "[R] refresh   [ESC] back"
            text(mono, _hint, px0 + 28, _fy + 16, 15, TXT)
            if maps_msg[0]:
                _mc = SUCCESS if maps_msg[1] else WARN
                text(mono, clip_px(mono, maps_msg[0], 15, pw - 56), px0 + 28, _fy + 36, 15, _mc)
            # delete confirm overlay
            if maps_confirm is not None:
                draw_rectangle(0, 0, W, H, C(3, 5, 9, 160))
                bw, bhh = 560, 180; bx = (W - bw) // 2; byv = (H - bhh) // 2
                cyber_panel(bx, byv, bw, bhh, WARN)
                gtext(dispB, "DELETE MAP PACK?", bx + 30, byv + 22, 26, HI, 1)
                text(mono, "Remove '%s' from disk (frees %s)." % (maps_confirm, _gb(
                    next((r["bytes"] for r in maps_rows if r.get("dirname") == maps_confirm), 0))),
                    bx + 30, byv + 66, 16, TXT)
                text(monoB, "[Y] DELETE", bx + 30, byv + bhh - 44, 22, DANGER)
                text(monoB, "[N] KEEP", bx + bw - 30 - tw(monoB, "[N] KEEP", 22), byv + bhh - 44, 22, TEAL)

        if data_screen:
            caps = bk.captures_all()
            crk = bk.cracked_wifi()
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 215))
            pw, ph = 960, 560; px0 = (W - pw) // 2; py0 = (H - ph) // 2
            cyber_panel(px0, py0, pw, ph, ICE)
            gtext(dispB, "CAPTURED DATA", px0 + 28, py0 + 20, 24, HI, 1)
            # tab pills (TAB switches)
            _tabs = [("EVIL TWIN  %d" % len(caps), ICE), ("WPA-SEC  %d" % len(crk), SUCCESS)]
            _tx = px0 + 28
            for _ti, (_tlab, _tcol) in enumerate(_tabs):
                _twd = tw(mono, _tlab, 15) + 26
                _on = _ti == data_tab
                draw_rectangle(_tx, py0 + 52, int(_twd), 26,
                               C(_tcol.r, _tcol.g, _tcol.b, 48 if _on else 16))
                if _on:
                    draw_rectangle(_tx, py0 + 52, int(_twd), 3, _tcol)
                text(mono, _tlab, _tx + 13, py0 + 56, 15, _tcol if _on else DIM)
                _tx += int(_twd) + 12
            text(mono, "[TAB] switch", px0 + pw - 28 - tw(mono, "[TAB] switch", 14), py0 + 58, 14, DIM)
            draw_line(px0 + 24, py0 + 88, px0 + pw - 24, py0 + 88, C(130, 220, 255, 120))
            ly = py0 + 102; lh = max(26, line_h(18, 5)); maxrows = (py0 + ph - 60 - ly) // lh
            _rx = px0 + 48; _rr = px0 + pw - 28           # row text left / right bounds
            _c_pwd = _rx + max(300, int(tw(mono, "M" * 22, 18)))   # password column (scales)

            if data_tab == 0:                           # Evil Twin / portal credentials
                rows = caps
                if not rows:
                    text(mono, "no credentials captured yet - run Evil Twin / Portal",
                         px0 + 28, ly + 10, 18, DIM)
                data_scroll = max(0, min(data_scroll, max(0, len(rows) - maxrows)))
                for i, c in enumerate(rows[data_scroll:data_scroll + maxrows]):
                    ry = ly + i * lh
                    draw_circle(px0 + 34, ry + 9, 3, ICE)
                    text(mono, clip_px(mono, c, 18, _rr - _rx), _rx, ry, 18, ICE)
            else:                                       # WPA-sec cracked WiFi
                rows = crk
                if not rows:
                    text(mono, "no cracked passwords yet - SYSTEM > Download WPA-SEC",
                         px0 + 28, ly + 10, 18, DIM)
                data_scroll = max(0, min(data_scroll, max(0, len(rows) - maxrows)))
                for i, e in enumerate(rows[data_scroll:data_scroll + maxrows]):
                    ry = ly + i * lh
                    draw_circle(px0 + 34, ry + 9, 3, SUCCESS)
                    _nb = ("  x%d" % e["n"]) if e.get("n", 1) > 1 else ""
                    text(monoB, clip_px(mono, e["ssid"], 18, _c_pwd - _rx - 16 - tw(mono, _nb, 13)),
                         _rx, ry, 18, HI)
                    if _nb:
                        text(mono, _nb.strip(), _c_pwd - 12 - tw(mono, _nb.strip(), 13), ry + 2, 13, DIM)
                    _macw = (tw(mono, e["ap_mac"], 13) + 16) if e["ap_mac"] else 0
                    text(mono, clip_px(mono, e["password"], 18, _rr - _c_pwd - _macw), _c_pwd, ry, 18, SUCCESS)
                    if e["ap_mac"]:
                        text(mono, e["ap_mac"], _rr - tw(mono, e["ap_mac"], 13), ry + 2, 13, DIM)
                if rows:
                    text(mono, "SSID", _rx, py0 + 92, 12, DIM)
                    text(mono, "PASSWORD", _c_pwd, py0 + 92, 12, DIM)

            _n = len(caps) if data_tab == 0 else len(crk)
            if _n > maxrows:
                text(mono, "%d-%d / %d" % (data_scroll + 1, min(_n, data_scroll + maxrows), _n),
                     px0 + pw - 120, py0 + ph - 54, 13, DIM)
            text(mono, "[TAB] switch   [UP/DOWN] scroll   [P] / [ESC] close",
                 px0 + 28, py0 + ph - 30, 15, GHOST)

        # SCAN RESULTS modal — ordered, scrollable; pops after a SCAN-tab scan finishes
        if scan_modal:
            def sigcol(s):
                try:
                    v = int(str(s).replace("dBm", "").strip())
                except Exception:
                    return DIM
                return SUCCESS if v > -60 else (WARN if v > -75 else DANGER)
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 215))
            pw, ph = 960, 540; px0 = (W - pw) // 2; py0 = (H - ph) // 2
            accent = TEAL if scan_modal == "wifi" else (MAGENTA if scan_modal == "airtag" else ICE)
            cyber_panel(px0, py0, pw, ph, accent)
            if scan_modal == "airtag":
                # CONTINUOUS scan -> live counters (no device list from the firmware)
                atg, stg = bk.airtags, bk.smarttags
                gtext(dispB, "AIRTAG SCAN", px0 + 28, py0 + 20, 26, MAGENTA, 1)
                text(mono, "continuous - Apple AirTags & Samsung SmartTags in range", px0 + 28, py0 + 56, 15, DIM)
                if int(t * 2) % 2 == 0:
                    draw_circle(px0 + pw - 150, py0 + 30, 6, SUCCESS)
                text(mono, "SCANNING", px0 + pw - 134, py0 + 22, 15, SUCCESS)
                draw_line(px0 + 24, py0 + 58, px0 + pw - 24, py0 + 58, C(accent.r, accent.g, accent.b, 120))
                cy = py0 + 150
                gtext(dispB, str(atg), px0 + 230 - tw(dispB, str(atg), 120) / 2, cy, 120, MAGENTA if atg else DIM, 1)
                text(monoB, "AirTags", px0 + 230 - tw(monoB, "AirTags", 22) / 2, cy + 150, 22, HI)
                gtext(dispB, str(stg), px0 + 650 - tw(dispB, str(stg), 120) / 2, cy, 120, ICE if stg else DIM, 1)
                text(monoB, "SmartTags", px0 + 650 - tw(monoB, "SmartTags", 22) / 2, cy + 150, 22, HI)
                if atg == 0 and stg == 0:
                    text(mono, "none detected yet - move around to sweep the area", px0 + 28, py0 + ph - 66, 18, WARN)
                else:
                    text(monoB, "%d tracker(s) in range" % (atg + stg), px0 + 28, py0 + ph - 66, 18, SUCCESS)
                text(mono, "[ESC] stop scan & close", px0 + 28, py0 + ph - 30, 15, GHOST)
            else:
                if scan_modal == "wifi":
                    def _rssi(n):
                        try:
                            return int(str(getattr(n, "rssi", "") or "0").replace("dBm", "").strip() or "0")
                        except Exception:
                            return -999
                    rows = sorted(bk.networks(), key=_rssi, reverse=True)
                    title = "WIFI SCAN  //  %d networks" % len(rows)
                    cols = (("SSID", px0 + 48), ("BSSID", px0 + 372), ("CH", px0 + 580),
                            ("SIGNAL", px0 + 650), ("SECURITY", px0 + 760))
                else:
                    def _r2(d):
                        try:
                            return int(d[1])
                        except Exception:
                            return -999
                    rows = sorted(bk.ble_devices, key=_r2, reverse=True)
                    title = "BLE SCAN  //  %d devices" % len(rows)
                    cols = (("NAME", px0 + 48), ("MAC", px0 + 430), ("SIGNAL", px0 + 660), ("TAG", px0 + 800))
                gtext(dispB, title, px0 + 28, py0 + 20, 24, HI, 1)
                draw_line(px0 + 24, py0 + 58, px0 + pw - 24, py0 + 58, C(accent.r, accent.g, accent.b, 120))
                hy = py0 + 66
                for lab2, cx in cols:
                    text(mono, lab2, cx, hy, 14, DIM)
                draw_line(px0 + 24, hy + 20, px0 + pw - 24, hy + 20, EDGE)
                ly = hy + 30; lh = max(26, line_h(16, 5)); maxrows = (py0 + ph - 60 - ly) // lh
                _colx = [cx for _, cx in cols] + [px0 + pw - 24]   # column bounds for clipping
                if not rows:
                    text(mono, "no results yet - is the ESP32 connected / scan still running?", px0 + 48, ly + 10, 18, WARN)
                scan_modal_scroll = max(0, min(scan_modal_scroll, max(0, len(rows) - maxrows)))
                for i, r in enumerate(rows[scan_modal_scroll:scan_modal_scroll + maxrows]):
                    ry = ly + i * lh
                    if scan_modal == "wifi":
                        ssid = str(getattr(r, "ssid", "") or "<hidden>")
                        auth = str(getattr(r, "auth", "") or "")
                        secured = any(s in auth.upper() for s in ("WPA", "WEP", "PSK", "SAE"))
                        draw_circle(px0 + 34, ry + 9, 3, DANGER if secured else SUCCESS)
                        text(monoB, clip_px(mono, ssid, 16, _colx[1] - _colx[0] - 12), px0 + 48, ry, 16, HI)
                        text(mono, clip_px(mono, str(getattr(r, "bssid", "")), 14, _colx[2] - _colx[1] - 8), px0 + 372, ry, 14, DIM)
                        text(mono, str(getattr(r, "channel", ""))[:4], px0 + 580, ry, 15, TXT)
                        text(mono, str(getattr(r, "rssi", ""))[:6], px0 + 650, ry, 15, sigcol(getattr(r, "rssi", "")))
                        text(mono, ("OPEN" if not secured else clip_px(mono, auth, 14, _colx[5] - _colx[4])),
                             px0 + 760, ry, 14, WARN if not secured else TXT)
                    else:
                        mac, rssi, name, tag = (tuple(r) + ("", "", "", ""))[:4]
                        draw_circle(px0 + 34, ry + 9, 3, MAGENTA if tag else ICE)
                        text(monoB, clip_px(mono, (str(name) or "?"), 16, _colx[1] - _colx[0] - 12), px0 + 48, ry, 16, HI)
                        text(mono, clip_px(mono, str(mac), 14, _colx[2] - _colx[1] - 8), px0 + 430, ry, 14, DIM)
                        text(mono, str(rssi)[:6], px0 + 660, ry, 15, sigcol(rssi))
                        if tag:
                            text(monoB, clip_px(mono, str(tag), 14, _colx[4] - _colx[3]), px0 + 800, ry, 14, MAGENTA)
                if len(rows) > maxrows:
                    text(mono, "%d-%d / %d" % (scan_modal_scroll + 1, min(len(rows), scan_modal_scroll + maxrows), len(rows)),
                         px0 + pw - 130, py0 + ph - 54, 13, DIM)
                text(mono, "[UP/DOWN] scroll    [ESC] close", px0 + 28, py0 + ph - 30, 15, GHOST)

        # EXTRAS: a third-party mini-app owns a viewport; the host paints the chrome,
        # scissors the viewport, drives on_frame, and owns ESC. A faulted extra shows
        # its reason instead of drawing.
        if comp_screen == "extra" and active_extra is not None:
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 255))
            for gx in range(0, W, 64):
                draw_line(gx, 46, gx, H, C(178, 59, 214, 7))
            draw_rectangle(0, 0, W, 46, C(9, 13, 20, 255)); draw_line(0, 46, W, 46, PURPLE)
            gtext(dispB, active_extra.meta.name.upper(), 24, 10, 24, HI, 1)
            text(mono, "by " + (active_extra.meta.author or "?"), W - 340, 16, 15, DIM)
            if getattr(active_extra.meta, "id", "") == "hub":
                _hw = "INSTALL & RUN ONLY WHAT YOU KNOW AND TRUST"
                text(monoB, _hw, (W - tw(monoB, _hw, 15)) // 2, 16, 15, WARN)
            if getattr(active_extra, "builtin", False):
                pass                       # hub browser / consent card: the game's own screens
            elif getattr(active_extra, "sandboxed", False):
                text(monoB, "SANDBOXED", W - 520, 16, 15, SUCCESS)
            else:
                text(monoB, "TRUSTED (in-process)", W - 660, 16, 15, WARN)
            _vx, _vy, _vw, _vh = 24, 64, W - 48, H - 64 - 38
            if active_extra.state == "faulted":
                text(monoB, "EXTRA CRASHED", _vx, _vy + 24, 22, DANGER)
                text(mono, (active_extra.error or "")[:120], _vx, _vy + 58, 15, TXT)
                text(mono, "disabled for this session - fix it and relaunch", _vx, _vy + 84, 14, DIM)
            else:
                _extra_origin[0] = _vx; _extra_origin[1] = _vy
                _extra_view[0] = _vw; _extra_view[1] = _vh
                begin_scissor_mode(_vx, _vy, _vw, _vh)
                active_extra.frame(get_frame_time())
                end_scissor_mode()
                _nxt = getattr(active_extra, "next_host", None)
                if _nxt is not None:       # consent given -> swap in the real (sandboxed) host
                    active_extra = _nxt
                    active_extra.open()
            text(mono, "[ESC] back to EXTRAS", 24, H - 30, 14, GHOST)

        # DEVICE WATCH: Bluetooth devices around (NEARBY / ALERTS / LOG, a card, a fox hunt)
        if comp_screen == "devices":
            _air = bk.air_log(); _now = time.monotonic()
            _AC = {"TRACKER": WARN, "DRONE": MAGENTA, "GLASSES": DANGER, "CAMERA": DANGER,
                   "HACK TOOL": MAGENTA, "MODULE": WARN, "PLAYER": SUCCESS}
            _own = {"separated": ("AWAY FROM ITS OWNER", DANGER), "left": ("just left its owner", WARN),
                    "owner": ("with its owner", SUCCESS)}

            def _where(_p):
                if not _p or _p[0] is None: return "no GPS fix then"
                return "%.5f, %.5f%s" % (_p[0], _p[1], "  (+-%d m)" % max(1, round(_p[2])) if _p[2] else "")

            def _ago(_s):
                _s = max(0, int(_s))
                return ("%d s" % _s if _s < 90 else "%d min" % (_s // 60) if _s < 5400
                        else "%d h" % (_s // 3600) if _s < 172800 else "%d days" % (_s // 86400))
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 255))
            for gx in range(0, W, 64): draw_line(gx, 46, gx, H, C(53, 230, 255, 7))
            draw_rectangle(0, 0, W, 46, C(9, 13, 20, 255)); draw_line(0, 46, W, 46, TEAL)
            gtext(dispB, "DEVICE WATCH", 24, 8, 26, HI, 1)
            _aw, _ac = bk.air_state(); _ac = {"ok": SUCCESS, "warn": WARN}.get(_ac, DIM)
            text(monoB, _aw, W - 24 - tw(monoB, _aw, 18), 14, 18, _ac)
            _d = _air.live.get(air_addr) if _air and air_addr is not None else None
            _hint = "[ARROWS] tab/select   [ENTER] details   [O] on/off   [P] pop-ups %s   [ESC] back%s" % (
                "on" if bk.air_popups() else "OFF", "   [C] clear log" if air_tab == 2 else "")
            if air_addr is not None and air_hunt:
                _hint = "[H] stop the hunt   [ESC] back"
                _v, _df, _word = _air.trend(air_addr) if _air else (None, 0.0, "SILENT")
                _col = {"WARMER": WARN, "RIGHT HERE": SUCCESS, "COLDER": ICE, "SILENT": DIM}.get(_word, TXT)
                _nm = clip_px(monoB, _d.title() if _d else air_addr, 22, W - 80)
                text(monoB, _nm, W / 2 - tw(monoB, _nm, 22) / 2, 74, 22, HI)
                text(dispB, _word, W / 2 - tw(dispB, _word, 64) / 2, 130, 64, _col)
                _q = 0.0 if _v is None else max(0.0, min(1.0, (_v + 100) / 60.0))
                draw_rectangle_lines_ex(Rectangle(120, 240, W - 240, 44), 2, DIM)
                draw_rectangle(124, 244, int((W - 248) * _q), 36, _col)
                _vt = "%d dBm" % round(_v) if _v is not None else "no signal"
                text(monoB, _vt, W / 2 - tw(monoB, _vt, 30) / 2, 300, 30, HI)
                _gx, _gy, _gw, _gh = 120, 360, W - 240, H - 360 - 130        # the last minute
                draw_rectangle_lines_ex(Rectangle(_gx, _gy, _gw, _gh), 1, EDGE)
                _pts = [(_gx + _gw * (1 - (_now - _ht) / 60.0),
                         _gy + _gh * (1 - max(0.0, min(1.0, (_hr + 100) / 60.0))))
                        for _ht, _hr in (_d.hist if _d else []) if _now - _ht < 60]
                for _p, _p2 in zip(_pts, _pts[1:]):
                    draw_line_ex(Vector2(*_p), Vector2(*_p2), 2, _col)
                _m = "Walk slowly and turn around: your body blocks the signal. Strength is not distance."
                text(mono, _m, W / 2 - tw(mono, _m, 16) / 2, H - 108, 16, TXT)
                if _v is not None and not bk.is_muted() and sounds.get("pip") is not None and t >= air_beep_t:
                    air_beep_t = t + 1.2 - _q
                    try:
                        set_sound_volume(sounds["pip"], 0.6); set_sound_pitch(sounds["pip"], 0.85 + _q * 0.9)
                        play_sound(sounds["pip"])
                    except Exception:
                        pass
            elif air_addr is not None:
                _old = next((_r for _r in air_rows if air_tab == 2 and _r[0] == air_addr), None)
                _pk = _air.picks.get(air_addr) if _air else None
                if _d is not None:
                    _kind = air_id.KINDS.get(_d.kind, "DEVICE")
                    _info = [("Kind", _d.label or "unknown"), ("Name", _d.name or "-"),
                             ("Sure", ("no idea", "a hint", "likely", "certain")[max(0, min(3, _d.conf))]),
                             ("Because", ", ".join(_d.why) or "-")]
                    if _d.state in _own: _info.append(("Owner", _own[_d.state][0]))
                    if _d.extra:
                        if _d.extra.get("id"): _info.append(("Drone id", str(_d.extra["id"])[:24]))
                        if "lat" in _d.extra:
                            _info.append(("Drone at", "%.5f, %.5f%s" % (_d.extra["lat"], _d.extra["lon"],
                                          "  %d m" % _d.extra["alt"] if "alt" in _d.extra else "")))
                    _info += [("Signal", "%d dBm  (best %d)" % (_d.rssi, _d.best)),
                              ("Best heard at", _where(_d.pos)),
                              ("Heard", _ago(_now - _d.seen) + " ago"),
                              ("First seen", time.strftime("%Y-%m-%d %H:%M", time.localtime(_d.first))),
                              ("Visits", str(_d.visits)),
                              ("Address", _d.addr + ("  (changes by itself)" if _d.random else ""))]
                    _tl = _d.title()
                elif _old is not None:
                    _kind = air_id.KINDS.get(_old[1], "DEVICE"); _tl = _old[3] or _old[2] or "unknown device"
                    _info = [("Kind", _old[2] or "unknown"), ("Name", _old[3] or "-"),
                             ("First seen", time.strftime("%Y-%m-%d %H:%M", time.localtime(_old[5]))),
                             ("Last seen", time.strftime("%Y-%m-%d %H:%M", time.localtime(_old[6]))),
                             ("Visits", str(_old[7])), ("Best signal", "%d dBm" % _old[8]),
                             ("Best heard at", _where(_old[9:12])), ("Address", _old[0])]
                else:
                    _kind = "DEVICE"; _tl = "not in range"; _info = [("Address", air_addr)]
                text(monoB, _kind, 40, 70, 18, _AC.get(_kind, TEAL))
                text(dispB, clip_px(dispB, _tl, 32, W - 80), 40, 94, 32, HI)
                for _i, (_k, _val) in enumerate(_info):
                    _y = 148 + _i * 32
                    text(mono, _k, 40, _y, 18, ICE)
                    text(monoB, clip_px(monoB, _val, 18, W - 250), 210, _y, 18,
                         _own[_d.state][1] if _k == "Owner" else TXT)
                if _pk: text(monoB, {"watch": "YOU WATCH IT", "ignore": "IGNORED"}[_pk],
                             W - 250, 72, 18, SUCCESS if _pk == "watch" else DIM)
                if bk.air_ringing(air_addr): text(monoB, "RING: " + bk.air_ringing(air_addr), 40, H - 88, 20, WARN)
                _hint = "%s%s[W] %s   [I] %s   [ESC] back" % (
                    "[H] fox hunt   " if _d is not None else "", "[R] make it ring   " if bk.air_can_ring(_d) else "",
                    "stop watching" if _pk == "watch" else "watch", "stop ignoring" if _pk == "ignore" else "ignore")
            else:
                _tx = 24
                for _i, _nm in enumerate(("NEARBY %d" % len(bk.air_devices()), "ALERTS",
                                          "LOG %d" % (_air.total if _air else 0))):
                    text(monoB, _nm, _tx, 58, 20, HI if _i == air_tab else ICE)
                    if _i == air_tab: draw_rectangle(_tx, 84, int(tw(monoB, _nm, 20)), 3, TEAL)
                    _tx += int(tw(monoB, _nm, 20)) + 40
                _rh = max(30, line_h(18, 6)); _vis = max(1, (H - 60 - 100) // _rh)
                _top = max(0, min(comp_sel - _vis // 2, len(air_rows) - _vis))
                if not air_rows:
                    _m = (("Device watch is off. Press [O] to turn it on." if not bk.air_on() else "Listening...")
                          if air_tab == 0 else "Nothing has needed your attention yet." if air_tab == 1 else "The log is empty.")
                    text(monoB, _m, W / 2 - tw(monoB, _m, 20) / 2, H / 2 - 20, 20, TXT)
                for _i, _r in enumerate(air_rows[_top:_top + _vis]):
                    _y = 100 + _i * _rh; _on = _top + _i == comp_sel
                    if _on:
                        draw_rectangle(16, _y - 4, W - 32, _rh - 2, C(34, 211, 219, 40)); draw_rectangle(16, _y - 4, 3, _rh - 2, TEAL)
                    if air_tab == 0:
                        _kn, _t1, _t2 = _r.kind, _r.title(), _own[_r.state][0] if _r.state in _own and _r.kind in air_id.TRACKERS else (_r.label if _r.name else "")
                        _t3 = "%d dBm" % _r.rssi
                    elif air_tab == 1:
                        _kn, _t1, _t2 = {"follow": "tracker", "watched": "device"}.get(_r[2], _r[2]), _r[3], _r[4]
                        _t3 = _ago(time.time() - _r[0]) + " ago"
                    else:
                        _kn, _t1, _t2 = _r[1], _r[3] or _r[2] or "unknown device", (
                            _r[2] if _r[3] else "%d times, changing address" % _r[12] if _r[12] > 1 else "")
                        _t3 = _ago(time.time() - _r[6]) + " ago"
                    _kn = air_id.KINDS.get(_kn, "DEVICE")
                    text(monoB, _kn, 28, _y, 16, _AC.get(_kn, TEAL))
                    text(monoB, clip_px(monoB, _t1, 18, W * 0.36), 150, _y, 18, HI if _on else TXT)
                    text(mono, clip_px(mono, _t2, 16, W * 0.36), 160 + W * 0.37, _y + 1, 16,
                         DANGER if _t2 == _own["separated"][0] else TXT)
                    text(monoB, _t3, W - 28 - tw(monoB, _t3, 16), _y + 1, 16, ICE)
            if air_wipe:
                _m = "Empty the device log and the alerts?   [Y] yes   [N] no"
                draw_rectangle(0, H // 2 - 40, W, 80, C(20, 8, 10, 245))
                text(monoB, _m, W / 2 - tw(monoB, _m, 20) / 2, H / 2 - 12, 20, WARN)
            if _air and _air.error and air_addr is None:
                text(monoB, clip_px(monoB, "LOG NOT SAVED: " + _air.error, 16, W - 48), 24, H - 64, 16, WARN)
            text(monoB, _hint, 24, H - 38, 19, HI)

        # COMPANION screens (Flipper / SubGHz / MITM / Watch / Update Game)
        if comp_screen and comp_screen not in ("extra", "devices"):
            CT = {"flipper": ("FLIPPER ZERO", WARN), "subghz": ("MONSTER RF  //  SUB-GHZ", C(120, 220, 120)),
                  "mitm": ("MITM  //  ARP SPOOF", DANGER), "watch": ("PIPBOY WATCH", TEAL),
                  "gameupd": ("UPDATE GAME  //  OTA", MAGENTA)}
            ttl, tcol = CT[comp_screen]
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 255))
            for gx in range(0, W, 64): draw_line(gx, 46, gx, H, C(53, 230, 255, 7))
            draw_rectangle(0, 0, W, 46, C(9, 13, 20, 255)); draw_line(0, 46, W, 46, tcol)
            gtext(dispB, ttl, 24, 8, 26, HI, 1)
            log = []
            mrows = []        # (label,) selectable menu rows
            selmax = 0
            if comp_screen == "flipper":
                conn = bk.flipper_connected(); nm, fw = bk.flipper_info()
                text(monoB, ("ONLINE %s %s" % (nm, fw)) if conn else "OFFLINE - connect a Flipper", W - 420, 14, 16, SUCCESS if conn else DANGER)
                mrows = ["SubGHz Scan 433 MHz", "SubGHz Scan 868 MHz", "SubGHz RAW 433", "Device Info", "NFC Detect"]
                log = bk.flipper_log
            elif comp_screen == "subghz":
                conn = bk.subghz_connected(); rssi = bk.subghz_rssi()
                text(monoB, "CONNECTED" if conn else "no CC1101 board", W - 300, 14, 16, SUCCESS if conn else DANGER)
                # RSSI meter
                text(mono, "RSSI", 24, 64, 15, DIM)
                segs = 28; lvl = int(max(0, min(segs, (rssi + 120) * segs / 90)))
                for s in range(segs):
                    col = (SUCCESS if s < segs * 0.5 else WARN if s < segs * 0.8 else DANGER) if s < lvl else C(30, 40, 52, 255)
                    draw_rectangle(80 + s * 18, 62, 14, 18, col)
                text(monoB, "%d dBm" % rssi, 80 + segs * 18 + 16, 62, 16, HI)
                text(mono, "catches: %d" % bk.subghz_catches(), W - 200, 64, 15, TEAL)
                mrows = ["Read / Scan", "Record RAW", "Freq Analyzer", "Save to SD", "Status", "Stop"]
                log = bk.subghz_log
            elif comp_screen == "mitm":
                run = bk.mitm_running()
                text(monoB, ("RUNNING  packets:%d" % bk.mitm_packets()) if run else "idle", W - 320, 14, 16, DANGER if run else DIM)
                text(mono, "ARP-spoof the LAN gateway, capture DNS/HTTP/cleartext creds -> loot/mitm/", 24, 62, 15, DIM)
                text(mono, "interfaces ([S] start on selected, [X] stop):", 24, 88, 15, TXT)
                ifs = bk.mitm_ifaces()
                for i, (nm, desc) in enumerate(ifs[:6]):
                    on = i == comp_sel; ry = 112 + i * 28
                    if on: draw_rectangle(24, ry - 3, 600, 24, C(255, 59, 48, 36))
                    text(monoB, nm, 32, ry, 17, HI if on else TXT); text(mono, str(desc)[:40], 200, ry, 15, DIM)
                log = [m for (ts, m, kd) in bk.term if "mitm" in m.lower()]
            elif comp_screen == "watch":
                log = bk.watch_log
                if bk.watch_pin_requested():
                    text(monoB, "ENTER PIN FROM WATCH DISPLAY", W // 2 - 180, 120, 20, WARN)
                    pin = watch_pin + ("_" if int(t * 2) % 2 == 0 else " ")
                    text(monoB, pin, W // 2 - tw(monoB, pin, 34) / 2, 160, 34, HI)
                    text(mono, "[0-9] type   [ENTER] confirm   [ESC] back", W // 2 - 160, 210, 14, GHOST)
                elif bk.watch_connected():
                    text(monoB, "CONNECTED  batt:%d%%" % bk.watch_battery(), W - 320, 14, 16, SUCCESS)
                    mrows = ["Status", "Compass", "Haptic", "WiFi Recon", "BLE Recon", "NFC Scan", "LoRa Start", "Disconnect"]
                else:
                    text(monoB, ("scanning..." if bk.watch_scanning() else "not connected"), W - 260, 14, 16, WARN)
                    text(mono, "[R] rescan   [UP/DOWN] select   [ENTER] connect", 24, 62, 15, GHOST)
                    res = bk.watch_results()
                    for i, r in enumerate(res[:10]):
                        on = i == comp_sel; ry = 92 + i * 28
                        nm = (r[1] if isinstance(r, (list, tuple)) and len(r) > 1 else r.get("name", "?")) if not isinstance(r, str) else r
                        ad = (r[0] if isinstance(r, (list, tuple)) else r.get("address", "")) if not isinstance(r, str) else r
                        if on: draw_rectangle(24, ry - 3, 700, 24, C(34, 211, 219, 40))
                        text(monoB, str(nm)[:22], 32, ry, 17, HI if on else TXT); text(mono, str(ad), 360, ry, 15, DIM)
            elif comp_screen == "gameupd":
                remote, busy, glog = bk.game_update_info()
                avail = bk.game_update_available()
                text(mono, "installed: v%s" % bk.game_version(), 24, 66, 18, TEAL)
                text(mono, "remote:  %s" % (remote or "checking..."), 24, 94, 18,
                     MAGENTA if avail else (SUCCESS if "up to date" in remote else DIM))
                lat = bk.game_update_latest()
                if avail and lat:
                    text(mono, "new:  %s" % lat, 24, 122, 17, ICE)
                if busy:
                    text(monoB, "installing... do not power off", 24, 150, 18, ICE)
                elif avail:
                    text(monoB, "[ENTER] download + install + restart", 24, 150, 18, SUCCESS)
                else:
                    text(mono, "[ENTER] re-check for updates", 24, 150, 18, DIM)
                # [R] = reinstall Python deps into the venv. [U]/ENTER only pulls
                # code; when an update changed requirements.txt (e.g. the WMP map
                # libs) the deps must be installed too. deps_stale() flags that.
                if not busy:
                    _dstale = bk.deps_stale()
                    text(monoB if _dstale else mono,
                         "[R] reinstall deps - REQUIRED (dependencies changed)" if _dstale
                         else "[R] reinstall deps  (if a feature won't load)",
                         24, 172, 15, WARN if _dstale else DIM)
                # changelog: each new remote commit, wrapped to the panel width by
                # measured text width (not char count) and scrolled with UP/DOWN so
                # long notes always stay inside the panel, above the OUTPUT log.
                _clog = bk.game_changelog()
                if avail and _clog:
                    _cfs = 17; _cx = 32; _cmaxw = W - _cx - 24
                    _clines = []                       # flattened, wrapped display lines
                    for _cl in _clog:
                        _cur = ""
                        for _w in ("- " + _cl).split(" "):
                            _tst = (_cur + " " + _w).strip()
                            if _cur and tw(mono, _tst, _cfs) > _cmaxw:
                                _clines.append(_cur); _cur = _w
                            else:
                                _cur = _tst
                        if _cur:
                            _clines.append(_cur)
                    _cy0 = 222; _clh = line_h(_cfs)
                    _cbot = H - 272                    # keep clear of the OUTPUT label
                    _cvis = max(1, (_cbot - _cy0) // _clh)
                    comp_scroll = max(0, min(comp_scroll, max(0, len(_clines) - _cvis)))
                    _hdr = "CHANGELOG  (%d new)" % len(_clog)
                    text(monoB, _hdr, 24, 198, 17, MAGENTA)
                    if len(_clines) > _cvis:
                        _si = "%d-%d / %d  [UP/DOWN]" % (comp_scroll + 1,
                              min(len(_clines), comp_scroll + _cvis), len(_clines))
                        text(mono, _si, 24 + tw(monoB, _hdr, 17) + 20, 200, 14, DIM)
                    for _i, _ln in enumerate(_clines[comp_scroll:comp_scroll + _cvis]):
                        text(mono, _ln, _cx, _cy0 + _i * _clh, _cfs, TXT)
                log = glog
            # menu rows (flipper/subghz/watch-connected)
            if mrows:
                for i, mr in enumerate(mrows):
                    on = i == comp_sel; ry = 100 + i * 32
                    if on: draw_rectangle(24, ry - 4, 420, 28, C(tcol.r, tcol.g, tcol.b, 40)); draw_rectangle(24, ry - 4, 3, 28, tcol)
                    text(monoB, mr, 40, ry, 18, HI if on else TXT)
            # log panel (bottom) — line step + count derive from the scaled line height
            # (only when there is output: an empty panel with a dim "OUTPUT" label
            # read like an error; label and lines were too small to read)
            ly0 = H - 230
            _llh = line_h(17, 3)
            _lcount = max(3, (H - 44 - ly0) // _llh)
            log = log[-_lcount:]
            if log:
                draw_line(24, ly0 - 10, W - 24, ly0 - 10, EDGE)
                text(monoB, "OUTPUT", 24, ly0 - 34, 17, tcol)
                for i, m in enumerate(log):
                    text(mono, clip_px(mono, str(m), 17, W - 48), 24, ly0 + i * _llh, 17, TXT)
            text(mono, "[UP/DOWN] select   [ENTER] run   [ESC] close", 24, H - 32, 16, DIM)

        # FLASH ESP32 board picker
        if flash_screen:
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 210))
            boards = bk.flash_boards()
            busy = bk.flash_busy()
            pw, ph = 1060, 580; px0 = (W - pw) // 2; py0 = (H - ph) // 2
            cyber_panel(px0, py0, pw, ph, WARN)
            gtext(dispB, "FLASH ESP32  //  SELECT BOARD", px0 + 28, py0 + 20, 24, HI, 1)
            text(mono, "firmware: LOCOSP/projectZero latest - DO NOT UNPLUG while flashing",
                 px0 + 28, py0 + 54, 14, DANGER)
            if not busy:
                yy = py0 + 90
                for i, (k, lab) in enumerate(boards):
                    on = i == flash_sel; ry = yy + i * 36
                    if on:
                        draw_rectangle(px0 + 24, ry - 4, pw - 48, 32, C(255, 176, 32, 40)); draw_rectangle(px0 + 24, ry - 4, 3, 32, WARN)
                    draw_rectangle(px0 + 32, ry, 30, 22, WARN if on else C(54, 80, 106, 255))
                    text(monoB, str(i + 1), px0 + 32 + 10, ry + 2, 16, VOID if on else HI)
                    text(monoB, lab, px0 + 74, ry + 1, 18, HI if on else TXT)
                dft = bk.flash_default_board()
                lvl, lmsg = bk.flash_result()
                if lmsg:      # outcome of the last flash attempt (ok / warning / failure)
                    lcol = SUCCESS if lvl == "ok" else (WARN if lvl == "warn" else DANGER)
                    mm = "LAST FLASH: " + lmsg
                    while mm and tw(mono, mm, 15, 0) > pw - 56:
                        mm = mm[:-4]
                    text(mono, mm, px0 + 28, py0 + ph - 80, 15, lcol)
                text(mono, "detected board (by port): %s" % dft, px0 + 28, py0 + ph - 54, 14, DIM)
                text(mono, "[UP/DOWN] select    [ENTER] flash    [ESC] cancel", px0 + 28, py0 + ph - 30, 15, GHOST)
            else:
                fstg, fpct = bk.flash_progress()
                flbl = {"preflight": "PREFLIGHT CHECKS", "download": "DOWNLOAD + VERIFY",
                        "connect": "CONNECTING TO ESP32", "write": "WRITING FIRMWARE",
                        "boot": "REBOOT + CONFIRM VERSION"}.get(fstg, "WORKING")
                text(monoB, "FLASHING  //  " + flbl, px0 + 28, py0 + 92, 20, TEAL)
                fbx, fby, fbw, fbh = px0 + 28, py0 + 124, pw - 56, 14
                draw_rectangle(fbx, fby, fbw, fbh, C(16, 22, 32, 255))
                if fpct >= 0:
                    draw_rectangle(fbx, fby, int(fbw * min(100, fpct) / 100), fbh, TEAL)
                    text(monoB, "%d%%" % fpct, fbx + fbw - 52, py0 + 96, 16, HI)
                else:          # indeterminate: a block sweeping across the bar
                    fseg = int(fbw * 0.18)
                    foff = int((t * 260) % (fbw + fseg)) - fseg
                    fx0 = max(fbx, fbx + foff); fx1 = min(fbx + fbw, fbx + foff + fseg)
                    if fx1 > fx0:
                        draw_rectangle(int(fx0), fby, int(fx1 - fx0), fbh, TEAL)
                draw_rectangle_lines_ex(Rectangle(fbx, fby, fbw, fbh), 1, EDGE)
                flog = [m for (ts, m, kd) in bk.term if "FLASH" in m or "esptool" in m.lower()][-14:]
                avail = pw - 56        # clip each line to the panel width (fonts are UISCALE-scaled)
                for i, m in enumerate(flog):
                    mm = m
                    while mm and tw(mono, mm, 15, 0) > avail:
                        mm = mm[:-4]
                    text(mono, mm, px0 + 28, py0 + 152 + i * 24, 15, SUCCESS if "complete" in m.lower() else TXT)
                text(mono, "ESC to close when done", px0 + 28, py0 + ph - 30, 14, DIM)

        # WHITELIST editor
        if radio_screen:
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 255))
            for gx in range(0, W, 64): draw_line(gx, 46, gx, H, C(53, 230, 255, 7))
            draw_rectangle(0, 0, W, 46, C(9, 13, 20, 255)); draw_line(0, 46, W, 46, TEAL)
            gtext(dispB, "RADIO", 24, 10, 24, HI, 1)
            text(mono, "// " + (bk.radio_summary() or "no radio"),
                 24 + tw(dispB, "RADIO", 24, 1) + 16, 18, 16, DIM)
            _rr = bk.radio_rows()
            if not bk.radio_both():
                text(mono, "One radio present - everything uses it automatically. The matrix",
                     40, 76, 18, DIM)
                text(mono, "matters when both an ESP32 and a host WiFi card are connected.",
                     40, 100, 18, DIM)
            else:
                text(mono, "Route a function to AC1200 to scan / wardrive on the host card.",
                     40, 76, 18, DIM)
                text(mono, "Wardrive feeds the map live - GPS not required (positions tag once it gets a fix).",
                     40, 100, 18, DIM)
            y0 = 140
            text(mono, "FUNCTION", 60, y0, 16, C(120, 140, 160, 255))
            for ci, cname in enumerate(("AUTO", "ESP32", "AC1200")):
                text(mono, cname, 360 + ci * 150, y0, 16, C(120, 140, 160, 255))
            text(mono, "USES", 360 + 3 * 150 + 30, y0, 16, C(120, 140, 160, 255))
            for i, (cap, lab, choice, resolved, valid) in enumerate(_rr):
                ry = y0 + 34 + i * 40
                if i == radio_sel:
                    draw_rectangle(44, ry - 4, W - 88, 34, C(34, 211, 219, 28))
                    draw_rectangle(44, ry - 4, 3, 34, TEAL)
                text(monoB, lab, 60, ry, 20, HI if i == radio_sel else TXT)
                # host BLE (the uConsole's own CM5 Bluetooth) is EXPERIMENTAL: it is
                # offered on the BLE row but tagged, so the matrix never over-promises.
                _ble_host_exp = (cap == "ble")
                for ci, cval in enumerate(("auto", "esp32", "host")):
                    cx = 360 + ci * 150
                    avail = (cval == "auto" or (cval == "esp32" and "esp32" in valid) or (cval == "host" and "host" in valid))
                    on = (choice == cval)
                    col = (SUCCESS if on else (C(90, 110, 130, 255) if avail else C(50, 60, 72, 255)))
                    if on and avail:
                        draw_rectangle(cx - 8, ry - 2, 128, 28, C(col.r, col.g, col.b, 40))
                        draw_rectangle_lines_ex(Rectangle(cx - 8, ry - 2, 128, 28), 1, col)
                    text(mono, ("o" if on else "-") if avail else "x", cx, ry, 20, col)
                    _clab = {"auto": "auto", "esp32": "ESP32", "host": "AC1200"}[cval]
                    if cval == "host" and _ble_host_exp and avail:
                        _clab = "CM5 BT"
                    text(mono, _clab, cx + 20, ry + 2, 16, col)
                rc = SUCCESS if resolved == "esp32" else WARN if resolved == "host" else DANGER
                text(monoB, (resolved.upper() or "NONE"), 360 + 3 * 150 + 30, ry, 18, rc)
                if _ble_host_exp and resolved == "host":
                    text(mono, "experimental", 360 + 3 * 150 + 30, ry + 20, 13, WARN)
            text(mono, "[UP/DOWN] function   [LEFT/RIGHT/ENTER] change   [R] re-detect   [ESC] back",
                 40, H - 34, 16, TEAL)

        if mon_screen:
            # MULTI-CARD MONITOR TEST MODE. Picked cards are put into monitor mode
            # and hop channels on a passive plan - nothing is captured or transmitted.
            # The internet-carrying card is excluded and never touched.
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 255))
            for gx in range(0, W, 64): draw_line(gx, 46, gx, H, C(53, 230, 255, 7))
            draw_rectangle(0, 0, W, 46, C(9, 13, 20, 255)); draw_line(0, 46, W, 46, MAGENTA)
            gtext(dispB, "MULTI-CARD MONITOR", 24, 10, 24, HI, 1)
            _subx = 24 + tw(dispB, "MULTI-CARD MONITOR", 24, 1) + 16
            _sub = ("// multi-card Wi-Fi monitor + channel hop + AP observations to wardrive"
                    if bk.monitor_rx_wanted() else
                    "// multi-card Wi-Fi monitor + channel hop + live AP count (nothing saved)")
            text(mono, clip_px(mono, _sub, 16, W - 20 - _subx), _subx, 18, 16, DIM)
            # state-dependent banner: live phases first, then the last result, else test-mode
            _mon_st = bk.monitor_status()
            _mstate = _mon_st.get("state", "idle")
            _mon_run = bk.monitor_active()
            _outcome = _mon_st.get("outcome")
            _sw_ui = bk.monitor_switch_status()
            if _sw_ui.get("step"):             # a card switch is in flight - its own banner
                _swstep = {"stopping": "stopping the old set", "restoring": "restoring the old cards",
                           "checking": "checking the new set", "starting": "starting the new set"
                           }.get(_sw_ui["step"], _sw_ui["step"])
                _btxt = "SWITCHING %s -> %s: %s" % (", ".join(_sw_ui.get("from") or []) or "?",
                                                    ", ".join(_sw_ui.get("to") or []) or "?", _swstep)
                _bcol = ICE; _bfill = C(53, 230, 255, 30)
            elif _mstate == "recovering":
                _btxt = "restoring cards from an unclean exit..."
                _bcol = WARN; _bfill = C(255, 176, 32, 30)
            elif _mstate in ("starting", "preparing"):
                _btxt = "STARTING - checking and preparing the cards..."
                _bcol = ICE; _bfill = C(53, 230, 255, 30)
            elif _mstate == "running":
                _btxt = "MONITOR TEST RUNNING - [S] stop and restore the cards"
                _bcol = SUCCESS; _bfill = C(46, 230, 120, 34)
            elif _mstate == "stopping":
                _btxt = "restoring the cards..."; _bcol = WARN; _bfill = C(255, 176, 32, 30)
            elif _outcome:                 # the result of the last finished test (kept until [R])
                _okind = _outcome.get("kind", "")
                _btxt = (_outcome.get("text") or "test finished").strip()
                _bcol, _bfill = {
                    "ok":            (SUCCESS, C(46, 230, 120, 34)),
                    "cancelled":     (TEAL,    C(34, 211, 219, 34)),
                    "stopped_early": (WARN,    C(255, 176, 32, 30)),
                    "start_failed":  (DANGER,  C(255, 64, 64, 34)),
                    "crashed":       (DANGER,  C(255, 64, 64, 34)),
                    "needs_restore": (DANGER,  C(255, 64, 64, 34)),
                }.get(_okind, (WARN, C(255, 176, 32, 30)))
            elif _mstate in ("failed", "needs_restore"):   # result missing but state says error
                _btxt = (_mon_st.get("error") or "monitor failed - cards may need a restore").strip()
                _bcol = DANGER; _bfill = C(255, 64, 64, 34)
            else:
                _btxt = ("TEST MODE - picked cards go to monitor mode and hop channels; "
                         + ("AP observations to wardrive only (experimental)"
                            if bk.monitor_rx_wanted() else "live AP count, nothing saved (experimental)"))
                _bcol = MAGENTA; _bfill = C(255, 46, 136, 28)
            draw_rectangle(24, 56, W - 48, 30, _bfill)
            draw_rectangle_lines_ex(Rectangle(24, 56, W - 48, 30), 1, _bcol)
            draw_rectangle(24, 56, 4, 30, _bcol)
            _bfs = 18
            while _bfs > 12 and tw(monoB, _btxt, _bfs) > W - 72: _bfs -= 1
            while len(_btxt) > 12 and tw(monoB, _btxt, _bfs) > W - 72:   # still too long: cut
                _btxt = _btxt[:-4] + "..."
            text(monoB, _btxt, 40, 61, _bfs, _bcol)

            _band_lbl = {chplan.BAND_24: "2.4 GHz", chplan.BAND_5: "5 GHz", chplan.BAND_BOTH: "2.4 + 5 GHz"}
            # plan of the PICKED cards when any are picked, else of all cards
            _plan_cards = ([c for c in mon_cards if (c["phy"], c.get("mac", "")) in mon_pick]
                           if mon_pick else mon_cards)
            plan = bk.monitor_plan(_plan_cards, mon_band, mon_dwell, pins=_mon_pin_bands())
            _mon_cstat = _mon_st.get("cards", {})
            _pref = bk.monitor_preferred(mon_cards)     # the remembered preferred host card
            _pref_phy = _pref.get("phy") or ""
            _run_phys = set(_mon_cstat) if _mon_run else set()   # the cards really in the test now
            _rk = bk.monitor_running_key()     # the set the RUNNING test really uses (backend)
            _differs = (_rk is not None and (_mon_target_key() != _rk or bk.monitor_running_degraded()))
            # band + dwell controls row
            text(mono, "BAND", 40, 104, 16, DIM)
            _bx = 110
            for _bk_val in (chplan.BAND_24, chplan.BAND_5, chplan.BAND_BOTH):
                _on = (mon_band == _bk_val)
                _lbl = {chplan.BAND_24: "2.4", chplan.BAND_5: "5", chplan.BAND_BOTH: "both"}[_bk_val]
                _w = int(tw(monoB, _lbl, 18)) + 20
                if _on:
                    draw_rectangle(_bx - 6, 100, _w, 26, C(34, 211, 219, 40))
                    draw_rectangle_lines_ex(Rectangle(_bx - 6, 100, _w, 26), 1, TEAL)
                text(monoB, _lbl, _bx, 103, 18, TEAL if _on else DIM)
                _bx += _w + 8
            text(mono, "DWELL", _bx + 20, 104, 16, DIM)
            text(monoB, "%d ms/ch" % plan["dwell_ms"], _bx + 90, 103, 18, ICE)
            # whether the NEXT test also saves heard APs to the wardrive (frozen while running)
            _rxw = bk.monitor_rx_wanted()
            _wd_lbl = ("WARDRIVE: ON - AP observations saved as wardrive rows" if _rxw
                       else "WARDRIVE: OFF  [W]")
            _wdx = _bx + 90 + int(tw(monoB, "%d ms/ch" % plan["dwell_ms"], 18)) + 40
            _wdfs = 16
            while _wdfs > 11 and _wdx + tw(monoB, _wd_lbl, _wdfs) > W - 40: _wdfs -= 1
            text(monoB, _wd_lbl, _wdx, 104, _wdfs, SUCCESS if _rxw else DIM)

            # --- info row of its own, centred, with air above (BAND/DWELL row ends at 126)
            # and below (the table header starts at _hy, derived from the row's real
            # scaled height). The row is always reserved so the table never jumps. ---
            _rgy = 137
            _hy = _rgy + line_h(17, 0) + 11
            if not mon_iw:      # say so, but still list what was found (e.g. NO DRIVER cards)
                _rgt = "'iw' missing: card channels cannot be read - sudo apt install iw, then [R]"
                _rgc = WARN
            else:               # regulatory country: under "00" 5 GHz is listen-only everywhere
                _reg = bk.monitor_region()
                if _reg == "00":
                    _rgt = "REGION 00 (world): 5 GHz listen-only - set yours: sudo iw reg set PL (your country)"
                    _rgc = WARN
                elif _reg:
                    _rgt = "region " + _reg; _rgc = DIM
                else:
                    _rgt = ""; _rgc = DIM
            _rgx0 = _rgx1 = W // 2                 # horizontal span of the centred text
            if _rgt:
                _rgfs = 17
                while _rgfs > 14 and tw(monoB, _rgt, _rgfs) > W - 80: _rgfs -= 1
                _rgt = clip_px(monoB, _rgt, _rgfs, W - 80)
                _rgw = int(tw(monoB, _rgt, _rgfs))
                _rgx0 = (W - _rgw) // 2; _rgx1 = _rgx0 + _rgw
                if _rgc == WARN:                   # very subtle strip behind a warning
                    draw_rectangle(24, _rgy - 5, W - 48, line_h(17, 0) + 10, C(255, 176, 32, 14))
                text(monoB, _rgt, _rgx0, _rgy, _rgfs, _rgc)
            # side hints share the info row only when there is room beside the centred
            # text; otherwise they go right-aligned onto the bottom hint row (_hov)
            _hov = []
            _lht = ""                              # left slot (one at a time, by urgency)
            if bk.monitor_driver_loading():     # [D] load in progress -> re-detect when it finishes
                _lht = "loading driver... then press [R]"
            elif _mon_run and _differs and mon_pick:   # target edited while running -> offer a switch
                _lht = "[ENTER] switch to the picked set"
            if _lht:
                if 40 + tw(monoB, _lht, 16) + 16 <= _rgx0:
                    text(monoB, _lht, 40, _rgy, 16, ICE)
                else:
                    _hov.append(_lht)
            if bk.monitor_inventory()[3]:      # background read of the cards running
                _rhw = int(tw(monoB, "reading cards...", 16))
                if W - 40 - _rhw - 16 >= _rgx1:
                    text(monoB, "reading cards...", W - 40 - _rhw, _rgy, 16, ICE)
                else:
                    _hov.append("reading cards...")
            _hovt = "   ".join(_hov)
            _hovw = (int(tw(monoB, _hovt, 16)) + 20) if _hovt else 0
            # --- bottom block laid out bottom-up from MEASURED heights, so the legend,
            # the transient hint row and the plan panel never overlap at LARGE/XL text.
            # Computed here (before the card list) so _rows_fit and the panel share one
            # top edge (_ty) and the list never runs under the moved-up panel. ---
            # key legend = a 2 x 5 table (cards on top, test control below); every column
            # is as wide as its widest cell so both rows start at the same x
            _leg_rows = ((("[SPC]", "pick"), ("[P]", "pin"), ("[X]", "forget pref"),
                          ("[D]", "driver"), ("[R]", "detect")),
                         (("[S]", "start/stop"), ("[ENTER]", "switch"), ("[B]", "band"),
                          ("[LT/RT]", "dwell"), ("[W]", "wardrive")))
            _ffs = 17
            while True:
                _leg_cw = [max(tw(monoB, _r[_j][0], _ffs) + tw(mono, " " + _r[_j][1], _ffs)
                               for _r in _leg_rows) for _j in range(5)]
                _leg_gap = ((W - 80) - sum(_leg_cw)) / 4.0     # spread over 40 .. W-40
                if _ffs <= 15 or _leg_gap >= 1.5 * tw(mono, " ", _ffs):
                    break
                _ffs -= 1
            _leg_gap = max(0.0, _leg_gap)
            _leg_bot_y = H - 8 - line_h(_ffs, 0)           # top y of the lower legend row
            _leg_top = _leg_bot_y - line_h(_ffs, 5)        # top y of the upper legend row
            _leg_sep_y = _leg_top - 6                      # thin separator above the legend
            _hint_y = _leg_sep_y - line_h(16, 4)           # transient hint / PIN row above it
            _ty = min(H - 176, _hint_y - 6 - 118)          # panel top; never below its old slot
            if not mon_cards and (bk.monitor_inventory()[3] or mon_inv_ver < 1):
                text(monoB, "reading cards...", 40, 180, 22, ICE)
            elif not mon_cards:
                text(monoB, "no monitor-capable card detected", 40, 180, 22, WARN)
                text(mono, "plug in a monitor-capable USB Wi-Fi card (MT7921AU / RTL8812AU)",
                     40, 214, 18, DIM)
                text(mono, "then press [R] to re-detect", 40, 240, 18, DIM)
            else:
                # --- columns sized from the REAL scaled fonts so nothing overlaps at
                # any text size. Each column is as wide as its header or its widest
                # real value, whichever is larger; MODEL takes the slack and is clipped.
                # If the row cannot fit W the least important right columns are dropped
                # (CYCLE first, then CHANS, then LINK) instead of drawing off-screen.
                # APs (now / total) outlives them all; if even that cannot fit it moves
                # to the start of line 2 as a badge, so the counter is never lost.
                _hdc = C(120, 140, 160, 255)    # _hy: set with the info row above
                _x0 = 40; _xend = W - 40
                _gap = int(tw(mono, " ", 15)) * 2 + 6
                def _colw(hdr, vals, vsz, vfont):
                    _w = tw(mono, hdr, 15)
                    for _v in vals:
                        _w = max(_w, tw(vfont, _v, vsz))
                    return int(_w)
                _phy_vals = ["%s / %s" % (c["phy"], c["iface"]) for c in mon_cards]
                _usb_vals = [(c.get("usb_port") or "built-in")[:16] for c in mon_cards]
                _chn_vals = ["%d" % len(plan["per_card"].get(c["phy"], {}).get("channels", []))
                             for c in mon_cards]
                _cyc_vals = ["%d ms" % plan["per_card"].get(c["phy"], {}).get("cycle_ms", 0)
                             for c in mon_cards]
                def _ap_pair(c):          # (now, total) strings, or None without a readout
                    _r = (_mon_cstat.get(c["phy"]) or {}).get("rx") or {}
                    if _r.get("ap_now") is None and _r.get("ap_total") is None:
                        return None
                    _tot = int(_r.get("ap_total") or 0)
                    return ("%d" % int(_r.get("ap_now") or 0),
                            "50000+" if _tot >= 50000 else "%d" % _tot)
                _aps_vals = [" / ".join(_ap_pair(c) or ("-",)) for c in mon_cards]
                _pick_w = int(tw(monoB, "[x]", 18))
                _cols = [["phy", _colw("PHY / IFACE", _phy_vals, 17, mono), "PHY / IFACE"],
                         ["usb", _colw("USB PORT", _usb_vals, 17, mono), "USB PORT"],
                         ["cls", _colw("CLASS", ["SUPPORTED", "candidate", "NO DRIVER"], 15, monoB), "CLASS"],
                         # reserve 3+4 digits so the columns do not jump as the counts grow
                         ["aps", _colw("APs", _aps_vals + ["000 / 0000"], 18, monoB), "APs"],
                         ["lnk", _colw("LINK", ["DOWN", "UP"], 16, monoB), "LINK"],
                         ["chn", _colw("CHANS", _chn_vals or ["0"], 18, monoB), "CHANS"],
                         ["cyc", _colw("CYCLE", _cyc_vals or ["0 ms"], 17, mono), "CYCLE"]]
                _model_min = int(tw(monoB, "MMMMMMMM", 19))   # keep ~8 model chars readable
                _model_nat = max(_model_min, _colw("MODEL", [c["model"] or "?" for c in mon_cards], 19, monoB))
                def _rowfits(cols):                           # fits with MODEL at its minimum?
                    return (_pick_w + _gap + _model_min + _gap
                            + sum(w for _, w, _ in cols) + _gap * len(cols)) <= (_xend - _x0)
                for _dk in ("cyc", "chn", "lnk", "aps"):
                    if _rowfits(_cols):
                        break
                    _cols = [cc for cc in _cols if cc[0] != _dk]
                _aps_badge = all(cc[0] != "aps" for cc in _cols)   # no room -> badge on line 2
                _fixed = sum(w for _, w, _ in _cols) + _gap * len(_cols)
                # MODEL takes its natural width (so the columns sit left, trailing space
                # on the right) and only shrinks toward the minimum when space is tight.
                _slack = (_xend - _x0) - _pick_w - _gap - _gap - _fixed
                _model_w = max(_model_min, min(_model_nat, _slack))
                _x_pick = _x0
                _x_model = _x0 + _pick_w + _gap
                _colx = {}; _cx = _x_model + _model_w + _gap
                for _ck, _cw, _ch in _cols:
                    _colx[_ck] = _cx; _cx += _cw + _gap
                _cwid = {k: w for k, w, _ in _cols}
                # column headers
                text(mono, "PICK", _x_pick, _hy, 15, _hdc)
                text(mono, "MODEL", _x_model, _hy, 15, _hdc)
                for _ck, _cw, _ch in _cols:
                    text(mono, _ch, _colx[_ck], _hy, 15, _hdc)
                draw_line(40, _hy + 22, W - 40, _hy + 22, EDGE)
                _m2y = line_h(19, 2)                     # the card's 2nd line sits below the 1st
                _mrh = max(48, _m2y + line_h(16, 4))     # scaled 2-line card height (2nd line = 16)
                _rows_fit = max(1, (_ty - (_hy + 36)) // _mrh)
                # cursor + scroll follow each other within the visible window
                mon_sel = max(0, min(mon_sel, len(mon_cards) - 1))
                if mon_sel < mon_scroll: mon_scroll = mon_sel
                elif mon_sel >= mon_scroll + _rows_fit: mon_scroll = mon_sel - _rows_fit + 1
                mon_scroll = max(0, min(mon_scroll, max(0, len(mon_cards) - _rows_fit)))
                for i, c in enumerate(mon_cards[mon_scroll:mon_scroll + _rows_fit]):
                    _idx = mon_scroll + i
                    ry = _hy + 36 + i * _mrh
                    if _idx == mon_sel:          # highlight the cursor row (height tracks the scaled row)
                        _hh = _mrh - 4
                        draw_rectangle(24, ry - 4, W - 48, _hh, C(34, 211, 219, 26))
                        draw_rectangle(24, ry - 4, 3, _hh, TEAL)
                    _pc = plan["per_card"].get(c["phy"], {"channels": [], "cycle_ms": 0})
                    _qual = c["qualified"]
                    _ex = c.get("excluded", "")
                    _nodrv = str(c.get("phy", "")).startswith("usb:")      # plugged in, no driver
                    _pick_ok = bk.monitor_pick_check(c)[0]  # the backend is the single rule
                    _picked = (c["phy"], c.get("mac", "")) in mon_pick
                    if _pick_ok or _picked:      # checkbox on pickable cards and on any pick
                        text(monoB, "[x]" if _picked else "[ ]", _x_pick, ry, 18,
                             SUCCESS if _picked else DIM)
                    _model = clip_px(monoB, (c["model"] or "?"), 19, _model_w)
                    text(monoB, _model, _x_model, ry, 19, DIM if _ex else (SUCCESS if _qual else WARN))
                    _pm = mon_pin_mode.get(c["phy"])      # [P] pin band mode -> PIN badge on line 2
                    if "phy" in _colx:
                        text(mono, clip_px(mono, "%s / %s" % (c["phy"], c["iface"]), 17, _cwid["phy"]),
                             _colx["phy"], ry, 17, TXT)
                    if "usb" in _colx:
                        text(mono, clip_px(mono, (c["usb_port"] or "built-in")[:16], 17, _cwid["usb"]),
                             _colx["usb"], ry, 17, DIM)
                    if "cls" in _colx:
                        text(monoB, "NO DRIVER" if _nodrv else ("SUPPORTED" if _qual else "candidate"),
                             _colx["cls"], ry, 15, DANGER if _nodrv else (SUCCESS if _qual else WARN))
                    _ap = _ap_pair(c)
                    if "aps" in _colx:        # now in green, " / total" in ice
                        if _ap:
                            text(monoB, _ap[0], _colx["aps"], ry, 18, SUCCESS)
                            text(monoB, " / " + _ap[1], _colx["aps"] + int(tw(monoB, _ap[0], 18)),
                                 ry, 18, ICE)
                        else:
                            text(monoB, "-", _colx["aps"], ry, 18, DIM)
                    if "lnk" in _colx:
                        text(monoB, "UP" if c["up"] else "DOWN", _colx["lnk"], ry, 16,
                             SUCCESS if c["up"] else DIM)
                    if "chn" in _colx:
                        text(monoB, "%d" % len(_pc["channels"]), _colx["chn"], ry, 18, TEAL)
                    if "cyc" in _colx:
                        text(mono, "%d ms" % _pc["cycle_ms"], _colx["cyc"], ry, 17, ICE)
                    # second line: live per-card state while the test runs; after it, the
                    # card's final state until the result is cleared; else the plan / why left out
                    _cst = _mon_cstat.get(c["phy"])
                    _l2 = None; _c2 = DIM; _t2 = ""     # _t2: soft DIM tail after the state
                    if _mon_run and _cst:
                        _reason = _cst.get("reason")
                        if _reason:              # the card dropped out mid-test: say how it ended
                            _rs = _cst.get("state", "")
                            if _rs == "gone":
                                _l2 = "UNPLUGGED: %s" % _reason; _c2 = WARN
                            elif _rs == "restored":
                                _l2 = "STOPPED: %s - restored" % _reason; _c2 = WARN
                            elif _rs == "needs_restore":
                                _l2 = "STOPPED: %s - NOT restored yet (retried when the test ends)" % _reason
                                _c2 = DANGER
                            else:                # restoring right now
                                _l2 = "STOPPED: %s - restoring..." % _reason; _c2 = WARN
                        else:
                            _cs = _cst.get("state", "?")
                            _cf = _cst.get("freq")
                            _frl = (" %d MHz" % _cf) if _cf else ""
                            if _cs == "hopping":
                                _l2 = "HOPPING" + _frl + " - %d hops" % _cst.get("hops", 0); _c2 = SUCCESS
                                _crx = _cst.get("rx") or {}       # M3 receive readout per card
                                # receive runs in every test (AP counter); without [W] a
                                # receive problem only costs the count -> say so softly
                                if _crx.get("state") == "failed":
                                    if _rxw:
                                        _l2 += " - RX OFF: " + (_crx.get("why") or "unknown"); _c2 = WARN
                                    else:
                                        _t2 = " - AP count n/a: " + (_crx.get("why") or "unknown")
                                elif _crx.get("state") == "on":
                                    _obs = int(_crx.get("obs", 0))
                                    _drp = _crx.get("drops") or {}
                                    # an unsupported driver: frames arrive but carry no channel/flags
                                    if (_obs == 0 and int(_crx.get("frames", 0)) >= 20
                                            and (int(_drp.get("no_flags", 0)) > 0
                                                 or int(_drp.get("no_channel", 0)) > 0)):
                                        if _rxw:
                                            _l2 += " - RX: driver gives no channel/flags info"; _c2 = WARN
                                        else:
                                            _t2 = " - AP count n/a: driver gives no channel/flags info"
                                    _lost = int(_crx.get("lost", 0)) + int(_crx.get("overflow", 0))
                                    if _lost > 0:
                                        _l2 += " - lost %d" % _lost; _c2 = WARN
                            elif _cs == "ready":
                                _l2 = "READY" + _frl; _c2 = SUCCESS
                            elif _cs in ("checking", "preparing"):
                                _l2 = _cs.upper() + "..."; _c2 = ICE
                            elif _cs == "restoring":
                                _l2 = "RESTORING..."; _c2 = WARN
                            elif _cs == "restored":
                                _l2 = "RESTORED"; _c2 = DIM
                            elif _cs == "elsewhere":
                                _l2 = "RESTORED ELSEWHERE - not verified"; _c2 = WARN
                            elif _cs == "error":
                                _l2 = "ERROR: " + (_cst.get("last_error") or "unknown"); _c2 = DANGER
                            elif _cs == "needs_restore":
                                _l2 = "NEEDS RESTORE: " + (_cst.get("last_error") or ""); _c2 = DANGER
                            else:
                                _l2 = _cs.upper(); _c2 = DIM
                    elif bk.monitor_pending_restore(c["phy"]):   # blocked restore, retried in bg
                        _l2 = "RESTORE PENDING - retried in the background"; _c2 = DANGER
                    elif _outcome and _cst:      # final state of the card from the last test
                        _cs = _cst.get("state", "")
                        _le = _cst.get("last_error") or ""
                        if _cs == "gone":
                            _l2 = "UNPLUGGED"; _c2 = DIM
                        elif _cs == "restored":  # its final word, whatever error came before
                            _l2 = "RESTORED"; _c2 = DIM
                        elif _cs == "elsewhere":  # another restore removed its journal
                            _l2 = "RESTORED ELSEWHERE - not verified"; _c2 = WARN
                        elif _cs == "needs_restore":
                            _l2 = "NEEDS RESTORE: " + (_le or "unknown"); _c2 = DANGER
                        elif _cs == "error":     # refused before any change
                            _l2 = "NOT STARTED: " + (_le or "unknown"); _c2 = WARN
                        else:
                            _l2 = "UNCHANGED"; _c2 = DIM
                    # work out the 2nd-line content (state / why-excluded / channel plan)
                    if _l2 is not None:
                        _s2, _f2 = _l2, monoB
                    elif _ex:
                        _s2 = ("NO DRIVER - [D] loads it until reboot" if _nodrv
                               else "NOT USED: " + _ex)
                        _c2 = DANGER if _nodrv else WARN; _f2 = mono
                    else:
                        _cl = chplan.ranges(_pc["channels"]) or "-"
                        _bands = {chplan.BAND_24: (1,), chplan.BAND_5: (2,)}.get(mon_band, (1, 2))
                        _fl = [ch for ch in c["channels"] if ch["band"] in _bands]   # chosen band only
                        _ff = ""
                        for _nm, _key in (("DFS", "dfs"), ("no-IR", "no_ir"), ("off", "disabled")):
                            _r = chplan.ranges([ch["number"] for ch in _fl if ch[_key]])
                            if _r:
                                _ff += "   %s %s" % (_nm, _r)
                        _s2 = "ch " + _cl + _ff; _c2 = DIM; _f2 = mono
                    # badges move to the START of line 2 so they never collide with the
                    # PHY/IFACE column; drawn in their own colours, separated by " | "
                    _by = ry + _m2y; _bx2 = _x_model; _bsz = 16
                    _segs = []
                    if _aps_badge and _ap:       # the APs column did not fit -> lead line 2
                        _segs.append(("APs %s/%s" % _ap, SUCCESS))
                    if _pm:
                        _segs.append(("PIN " + _pm, ICE))
                    if _pref_phy and c["phy"] == _pref_phy:
                        _segs.append(("PREFERRED", ICE))
                    if c["phy"] in _run_phys:
                        _segs.append(("ACTIVE", SUCCESS))
                    if _qual and c.get("driver"):
                        _segs.append((c["driver"][:16], DIM))
                    for _si, (_bt, _bc) in enumerate(_segs):
                        if _bx2 > _xend - 40:        # ran out of room for more badges
                            break
                        if _si > 0:
                            text(mono, " | ", _bx2, _by, _bsz, DIM); _bx2 += int(tw(mono, " | ", _bsz))
                        text(monoB, _bt, _bx2, _by, _bsz, _bc); _bx2 += int(tw(monoB, _bt, _bsz))
                    if _segs and _s2:                # separator before the content line
                        text(mono, " | ", _bx2, _by, _bsz, DIM); _bx2 += int(tw(mono, " | ", _bsz))
                    # draw the content after the badges, shrunk then clipped to the row width
                    _avail2 = _xend - _bx2
                    if _s2 and _avail2 > 24:     # skip if badges already filled the row
                        _fs = 16
                        while _fs > 12 and tw(_f2, _s2 + _t2, _fs) > _avail2: _fs -= 1
                        _s2c = clip_px(_f2, _s2, _fs, _avail2)
                        text(_f2, _s2c, _bx2, _by, _fs, _c2)
                        _t2x = _bx2 + int(tw(_f2, _s2c, _fs))
                        if _t2 and _s2c == _s2 and _xend - _t2x > 24:   # DIM tail in what is left
                            text(_f2, clip_px(_f2, _t2, _fs, _xend - _t2x), _t2x, _by, _fs, DIM)
                _lb = _hy + 36 + _rows_fit * _mrh          # just under the card list
                if len(mon_cards) > _rows_fit:
                    text(mono, "cards %d-%d of %d   [UP/DOWN] scroll" % (
                        mon_scroll + 1, min(len(mon_cards), mon_scroll + _rows_fit), len(mon_cards)),
                         W - 360, _lb, 14, DIM)
                if _pref.get("set") and not _pref_phy:   # preference set but the card is not usable now
                    _gl = "preferred %s - %s" % (_pref.get("model") or "card",
                                                 _pref.get("why") or "not available")
                    while len(_gl) > 10 and tw(mono, _gl, 14) > W - 420: _gl = _gl[:-4] + "..."
                    text(mono, _gl, 60, _lb, 14, DIM)

                # channel usable/DFS/disabled tally for the chosen band (unique numbers),
                # over the picked cards when any are picked (matches the plan above)
                _uniq = {}                                 # channel -> merged flags (order-independent)
                _std_nums = set(chplan.STANDARD_24) | set(chplan.STANDARD_5)
                for c in _plan_cards:
                    if c.get("excluded"):                  # e.g. the card carrying internet
                        continue
                    for ch in c["channels"]:
                        _mb = ch["band"]
                        if ch["number"] not in _std_nums:      # 40 MHz centres, ch 14: never tuned
                            continue
                        if ((mon_band == chplan.BAND_24 and _mb == 1)
                                or (mon_band == chplan.BAND_5 and _mb == 2)
                                or (mon_band == chplan.BAND_BOTH and _mb in (1, 2))):
                            _u = _uniq.setdefault(ch["number"], {"usable": False, "dfs": False, "off": True})
                            _u["usable"] |= ch["usable"]; _u["dfs"] |= ch["dfs"]
                            _u["off"] &= ch["disabled"]
                _n_use = sum(1 for ch in _uniq.values() if ch["usable"])
                _n_dfs = sum(1 for ch in _uniq.values() if ch["dfs"] and ch["usable"])
                _n_dis = sum(1 for ch in _uniq.values() if ch["off"])

                # totals panel (top edge _ty computed with the bottom block, above)
                draw_rectangle(24, _ty, W - 48, 118, C(9, 13, 20, 235))
                draw_rectangle_lines_ex(Rectangle(24, _ty, W - 48, 118), 1, EDGE)
                text(mono, "PLAN TOTAL (%s)" % _band_lbl.get(mon_band, "?"), 44, _ty + 10, 16, TEAL)
                # M3 wardrive summary (while running or after a test with receive on)
                _rxtop = _mon_st.get("rx") or {}
                _rxs = bk.monitor_rx_stats()
                if _rxtop.get("note"):           # supervisor could not harden receive -> it is off
                    if _rxw:                     # [W] on: the player wanted rows saved
                        _wds = "Wardrive off: " + str(_rxtop["note"]); _wdc = WARN
                    else:                        # only the live AP counter is affected
                        _wds = "AP count off: " + str(_rxtop["note"]); _wdc = DIM
                elif _rxs.get("on") or _rxs.get("written"):
                    _new = int(_rxs.get("new", 0))
                    _wds = "Wardrive: %d new APs, %d updates" % (
                        _new, max(0, int(_rxs.get("written", 0)) - _new))
                    if int(_rxs.get("no_fix", 0)) > 0:
                        _wds += " (%d sightings without GPS fix)" % int(_rxs["no_fix"])
                    if int(_rxs.get("failed", 0)) > 0:
                        _wds += " - %d NOT SAVED" % int(_rxs["failed"])
                    # frames the receiver/game loop had to drop (queue full) -> surface it
                    _drop = int(_rxtop.get("obs_dropped", 0)) + int(_rxtop.get("game_dropped", 0))
                    if _drop > 0:
                        _wds += ", %d dropped" % _drop
                    _wdc = (WARN if int(_rxs.get("failed", 0)) > 0 or _drop > 0 else SUCCESS)
                else:
                    _wds = None
                if _wds is not None:
                    _wdsf = 16
                    while _wdsf > 11 and 640 + tw(monoB, _wds, _wdsf) > W - 44: _wdsf -= 1
                    text(monoB, clip_px(monoB, _wds, _wdsf, W - 44 - 640), 640, _ty + 10, _wdsf, _wdc)
                _cov = plan["coverage_pct"]
                text(monoB, "COVERAGE", 44, _ty + 38, 16, DIM)
                text(dispB, "%d%%" % _cov, 180, _ty + 30, 28,
                     SUCCESS if _cov >= 100 else (WARN if _cov >= 50 else DANGER))
                text(monoB, "FULL CYCLE (worst card)", 320, _ty + 38, 16, DIM)
                _mc = plan["max_cycle_ms"]
                text(dispB, "%d ms" % _mc, 620, _ty + 30, 28, ICE)
                text(mono, "(%.1f s)" % (_mc / 1000.0), 760, _ty + 40, 16, DIM)
                text(mono, "more cards = shorter cycle", 900, _ty + 40, 15, DIM)
                text(monoB, "CHANNELS", 44, _ty + 82, 16, DIM)
                text(mono, "%d usable" % _n_use, 180, _ty + 82, 18, SUCCESS)
                text(mono, "%d DFS" % _n_dfs, 340, _ty + 82, 18, WARN)
                text(mono, "%d disabled" % _n_dis, 460, _ty + 82, 18,
                     DIM if _n_dis == 0 else DANGER)
                _un = plan["unassignable"]
                if _un:
                    _ut = ("NOT COVERED %d: " % len(_un)) + chplan.ranges(_un)
                    _ln, _cur = [], ""
                    _avail = (W - 24 - 20) - 640           # panel right edge minus the text's x
                    for _part in _ut.split(","):          # wrap at commas by MEASURED width
                        _cand = _part if not _cur else _cur + "," + _part
                        if tw(mono, _cand + ",", 15) > _avail and _cur:
                            _ln.append(_cur + ","); _cur = _part
                        else:
                            _cur = _cand
                    _ln.append(_cur)
                    for _li, _lt in enumerate(_ln[:3]):
                        text(mono, _lt, 640, _ty + 62 + _li * 18, 15, DANGER)
                    if len(_ln) > 3:
                        text(mono, "... %d more lines - narrow the band [B]" % (len(_ln) - 3),
                             640, _ty + 62 + 3 * 18, 13, DANGER)

            # transient hint/warning line (fades after a few seconds); when nothing is
            # showing there, surface any channel-pin problem from the preview plan
            if mon_msg and t - mon_msg_t < mon_msg_dur:   # driver results linger (~8 s)
                _mm = mon_msg
                while len(_mm) > 10 and tw(monoB, _mm, 16) > W - 80 - _hovw:   # cut to width
                    _mm = _mm[:-4] + "..."
                text(monoB, _mm, 40, _hint_y, 16, mon_msg_col)
            elif plan.get("pin_issues"):
                _pi = "PIN: " + "; ".join(plan["pin_issues"])
                while len(_pi) > 10 and tw(monoB, _pi, 16) > W - 80 - _hovw:
                    _pi = _pi[:-4] + "..."
                text(monoB, _pi, 40, _hint_y, 16, WARN)
            if _hovt:                              # side hints that had no room up top
                text(monoB, _hovt, W - 40 - (_hovw - 20), _hint_y, 16, ICE)
            # key legend table (sizes/positions computed with the bottom block, above):
            # key token in bold magenta, the action after it in plain readable text
            draw_line(40, _leg_sep_y, W - 40, _leg_sep_y, EDGE)
            for _ri, _r in enumerate(_leg_rows):
                _lx = 40.0; _ly = _leg_bot_y if _ri else _leg_top
                for _j, (_lk, _lw) in enumerate(_r):
                    text(monoB, _lk, int(_lx), _ly, _ffs, MAGENTA)
                    text(mono, " " + _lw, int(_lx) + int(tw(monoB, _lk, _ffs)), _ly, _ffs, TXT)
                    _lx += _leg_cw[_j] + _leg_gap

        if wl_screen:
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 255))
            for gx in range(0, W, 64): draw_line(gx, 46, gx, H, C(53, 230, 255, 7))
            entries = bk.wl_entries()
            draw_rectangle(0, 0, W, 46, C(9, 13, 20, 255)); draw_line(0, 46, W, 46, WARN)
            gtext(dispB, "WHITELIST  //  %d entries" % len(entries), 24, 10, 24, HI, 1)
            text(mono, "MACs here are IGNORED by attacks/deauth", 24 + tw(dispB, "WHITELIST  //  %d entries" % len(entries), 24, 1) + 20, 18, 15, DIM)
            if not wl_scan:
                for cx, lb in ((24, "TYPE"), (140, "MAC"), (420, "NAME")):
                    text(mono, lb, cx, 64, 14, DIM)
                draw_line(24, 84, W - 24, 84, EDGE)
                if not entries:
                    text(mono, "whitelist is empty - press [S] to scan & add", 24, 100, 18, WARN)
                _wfirst = min(max(0, wl_sel - 15), max(0, len(entries) - 16))   # window follows cursor
                for vi, (et, mac, nm) in enumerate(entries[_wfirst:_wfirst + 16]):
                    i = _wfirst + vi
                    ry = 94 + vi * 28; on = i == wl_sel
                    if on:
                        draw_rectangle(24, ry - 3, W - 48, 24, C(255, 176, 32, 36)); draw_rectangle(24, ry - 3, 3, 24, WARN)
                    text(monoB, (et or "?").upper(), 24 + 8, ry, 17, TEAL if et == "wifi" else MAGENTA)
                    text(mono, mac or "?", 140, ry, 17, HI if on else TXT)
                    text(mono, (nm or "")[:40], 420, ry, 17, HI if on else TXT)
                text(mono, "[UP/DOWN] select    [D] delete    [S] scan & add    [ESC] close",
                     24, H - 32, 15, GHOST)
            else:
                wln = bk.networks()
                text(monoB, "SCAN & ADD  -  pick a network to whitelist", 24, 64, 18, WARN)
                draw_line(24, 90, W - 24, 90, EDGE)
                if not wln:
                    text(mono, "no networks - run a WiFi scan first (ESC back)", 24, 104, 18, WARN)
                _sfirst = min(max(0, wl_scan_sel - 15), max(0, len(wln) - 16))   # window follows cursor
                for vi, n in enumerate(wln[_sfirst:_sfirst + 16]):
                    i = _sfirst + vi
                    ry = 100 + vi * 28; on = i == wl_scan_sel
                    if on:
                        draw_rectangle(24, ry - 3, W - 48, 24, C(34, 211, 219, 40)); draw_rectangle(24, ry - 3, 3, 24, TEAL)
                    text(monoB, (n.ssid or "<hidden>")[:30], 32, ry, 17, HI if on else TXT)
                    text(mono, n.bssid or "?", 420, ry, 16, DIM)
                    text(mono, "%sdBm ch%s" % (n.rssi or "?", n.channel or "?"), 720, ry, 16, DIM)
                text(mono, "[UP/DOWN] select    [ENTER] add to whitelist    [ESC] back",
                     24, H - 32, 15, GHOST)

        # WDGWARS PROXIMITY RADAR screen
        if pair_screen:
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 245))
            draw_rectangle(0, 0, W, 46, C(9, 13, 20, 255)); draw_line(0, 46, W, 46, TEAL)
            gtext(dispB, "WDGWARS  //  PAIR DEVICE", 24, 10, 24, HI, 1)
            _ps = bk.pair_status(); _cx = W // 2
            if _ps in ("", "requesting"):
                _t1 = "REQUESTING CODE..."
                text(monoB, _t1, _cx - tw(monoB, _t1, 22) / 2, 300, 22, ICE)
            elif _ps == "waiting":
                _t1 = "On another device open:"
                text(mono, _t1, _cx - tw(mono, _t1, 18) / 2, 150, 18, DIM)
                _t2 = "wdgwars.pl/profile  ->  API keys  ->  enter this code"
                text(monoB, _t2, _cx - tw(monoB, _t2, 18) / 2, 178, 18, TEAL)
                _code = bk.pair_code()
                text(dispB, _code, _cx - tw(dispB, _code, 64) / 2, 250, 64, SUCCESS)
                _left = bk.pair_seconds_left()
                _t3 = "expires in %d:%02d   waiting for confirmation..." % (_left // 60, _left % 60)
                text(mono, _t3, _cx - tw(mono, _t3, 16) / 2, 362, 16, WARN)
            elif _ps == "done":
                text(monoB, "LINKED", _cx - tw(monoB, "LINKED", 28) / 2, 280, 28, SUCCESS)
                _u = bk.pair_user() or "your account"
                _t4 = "connected as %s - key saved to secrets.conf" % _u
                text(mono, _t4, _cx - tw(mono, _t4, 18) / 2, 322, 18, ICE)
            elif _ps == "expired":
                text(monoB, "CODE EXPIRED", _cx - tw(monoB, "CODE EXPIRED", 24) / 2, 290, 24, WARN)
                _t5 = "select ADDONS > WDGWars Pair to try again"
                text(mono, _t5, _cx - tw(mono, _t5, 16) / 2, 326, 16, DIM)
            else:
                text(monoB, "PAIRING FAILED", _cx - tw(monoB, "PAIRING FAILED", 24) / 2, 290, 24, DANGER)
                _t6 = "check network / server, then retry"
                text(mono, _t6, _cx - tw(mono, _t6, 16) / 2, 326, 16, DIM)
            text(mono, "[ESC] close", 24, H - 32, 14, GHOST)

        if cluster_screen:
            _cn = bk.cluster_nodes(); _sm = bk.cluster_summary(); _cjoin = bk.cluster_joins()
            _active = _sm["active"]
            # ---------- backdrop + header ----------
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 255))
            for gx in range(0, W, 64): draw_line(gx, 46, gx, H, C(53, 230, 255, 7))
            draw_rectangle(0, 0, W, 46, C(9, 13, 20, 255)); draw_line(0, 46, W, 46, TEAL)
            gtext(dispB, "CLUSTER  //  NODE FLEET CORE", 24, 10, 24, HI, 1)
            _cstat = "CORE ACTIVE" if _active else "CORE OFF"
            _spulse = 150 + int(90 * (0.5 + 0.5 * math.sin(t * 3))) if _active else 90
            draw_circle(W - 210, 23, 5, C(57, 255, 136, _spulse) if _active else DIM)
            text(monoB, _cstat, W - 20 - tw(monoB, _cstat, 16), 14, 16,
                 SUCCESS if _active else DIM)

            # ---------- summary stat tiles ----------
            def _tile(x, w, big, lab, col):
                draw_rectangle_rounded(Rectangle(x, 56, w, 60), 0.18, 6, C(12, 18, 27, 255))
                draw_rectangle(x, 56, 3, 60, col)
                gtext(dispB, big, x + 16, 60, 30, col, 1)
                text(mono, lab, x + 16, 97, 13, DIM)
            _tiles = [
                ("%d/%d" % (_sm["online"], _sm["total"]), "NODES ONLINE",
                 SUCCESS if _sm["online"] else DIM),
                ("%d" % _sm["host_rate"], "FLEET REC / MIN", TEAL),
                ("%d" % _sm["recs"], "RECORDS THIS RUN", ICE),
                ("%d" % _sm.get("wifi_nets", 0), "WIFI NETS", HI),
                ("%d" % _sm.get("ble_public", 0),
                 "BLE PUBLIC  (+%d rnd)" % _sm.get("ble_random", 0), PURPLE),
            ]
            _tx, _twd = 24, 232
            for _b, _l, _c in _tiles:
                _tile(_tx, _twd, _b, _l, _c); _tx += _twd + 12

            # ---------- join request banner ----------
            _top = 132
            if _cjoin:
                _jp = 120 + int(110 * (0.5 + 0.5 * math.sin(t * 5)))
                draw_rectangle_rounded(Rectangle(24, _top, W - 48, 40), 0.3, 8, C(46, 38, 8, 255))
                draw_rectangle(24, _top, 4, 40, WARN)
                _jt = ("NEW NODE REQUESTS TO JOIN   %s - press [A] to adopt into the fleet"
                       % _cjoin[0])
                text(monoB, _jt, 44, _top + 11, 17, C(WARN.r, WARN.g, WARN.b, _jp))
                _top += 50

            # ---------- helpers ----------
            def _ncol(n):
                if n.get("stale"): return C(120, 134, 150, 255)
                if n.get("full"): return DANGER
                if (n.get("role") or "").lower() == "ble": return PURPLE
                if not n.get("by_core", True): return WARN
                return SUCCESS
            def _upfmt(s):
                try: s = int(s)
                except (TypeError, ValueError): return "--"
                if s < 60: return "%ds" % s
                if s < 3600: return "%dm%02d" % (s // 60, s % 60)
                return "%dh%02d" % (s // 3600, (s % 3600) // 60)
            def _ival(v):
                try: return int(v)
                except (TypeError, ValueError): return 0

            # ---------- fleet radar (left) ----------
            _rcx, _rcy, _rr = 310, _top + 232, 148
            _NCH = 40
            draw_rectangle_rounded(Rectangle(24, _top, 548, 468), 0.04, 6, C(8, 12, 19, 255))
            text(mono, "SPECTRUM COVERAGE", 40, _top + 12, 14, DIM)
            # faint full-ring baseline (the whole spectrum) + uncovered gaps show through
            draw_ring(Vector2(_rcx, _rcy), _rr - 30, _rr - 18, 0, 360, 80, C(30, 40, 52, 255))
            # rotating sweep
            _sw = (t * 55) % 360
            draw_ring(Vector2(_rcx, _rcy), _rr - 30, _rr - 18, _sw, _sw + 26, 12, C(53, 230, 255, 60))
            # band orientation labels (2.4 GHz = ch idx 0-13, 5 GHz = 14-39)
            for _blab, _bctr in (("2.4G", 7), ("5G", 26)):
                _ba = math.radians(-90 + _bctr / _NCH * 360)
                _blx = _rcx + (_rr - 48) * math.cos(_ba)
                _bly = _rcy + (_rr - 48) * math.sin(_ba)
                text(mono, _blab, _blx - tw(mono, _blab, 11) / 2, _bly - 6, 11, C(96, 110, 126, 255))
            if not _cn and not _cjoin:
                _m = "WAITING FOR CLUSTER CORE" if _active else "CLUSTER CORE OFF"
                text(monoB, _m, _rcx - tw(monoB, _m, 20) / 2, _rcy - 10, 20, TEAL)
                _sub = ("power the XIAO node fleet" if _active
                        else "SNIFF > Cluster Wardrive")
                text(mono, _sub, _rcx - tw(mono, _sub, 14) / 2, _rcy + 16, 14, DIM)
            # per-node coverage arcs + nodes. WiFi nodes sit at the centre of the
            # spectrum slice they cover (so the ring reads as real coverage, gaps and
            # all); BLE/VITA nodes carry no wifi slice, so they park in the widest free
            # arc at the bottom-left, clear of the coverage spokes.
            _bi = 0
            for _n in _cn:
                _c = _ncol(_n)
                _role = (_n.get("role") or "").lower()
                if _role in ("ble", "vita"):
                    _ang = 198.0 + _bi * 34; _bi += 1
                else:
                    _lo, _hi = _n.get("lo", 0), _n.get("hi", 0)
                    a0 = -90 + _lo / _NCH * 360; a1 = -90 + (_hi + 1) / _NCH * 360
                    _af = 90 if _n.get("stale") else 220
                    draw_ring(Vector2(_rcx, _rcy), _rr - 30, _rr - 18, a0, a1, 24,
                              C(_c.r, _c.g, _c.b, _af))
                    _ang = (a0 + a1) / 2
                _rad = math.radians(_ang)
                _nx = _rcx + _rr * math.cos(_rad); _ny = _rcy + _rr * math.sin(_rad)
                _fade = 150 if _n.get("stale") else 255
                draw_line_ex(Vector2(_rcx, _rcy), Vector2(_nx, _ny), 1.5,
                             C(_c.r, _c.g, _c.b, 40 if _n.get("stale") else 90))
                # activity pulse sized by rec/min
                _rm = _ival(_n.get("rec_min"))
                if _rm and not _n.get("stale"):
                    _pr = 14 + 8 * (0.5 + 0.5 * math.sin(t * 4 + _n.get("idx", 0)))
                    draw_ring(Vector2(_nx, _ny), _pr, _pr + 1.5, 0, 360, 24,
                              C(_c.r, _c.g, _c.b, min(120, 20 + _rm)))
                draw_poly(Vector2(_nx, _ny), 6, 12, t * 12 + _n.get("idx", 0) * 20,
                          C(_c.r, _c.g, _c.b, _fade))
                draw_poly_lines_ex(Vector2(_nx, _ny), 6, 15, t * 12 + _n.get("idx", 0) * 20,
                                   2, C(_c.r, _c.g, _c.b, 150))
                text(monoB, _n.get("mac", "")[-4:],
                     _nx - tw(monoB, _n.get("mac", "")[-4:], 13) / 2, _ny - 7, 13, HI)
                _tag = "BLE" if _role == "ble" else "#%s" % _n.get("idx", "?")
                text(mono, _tag, _nx - tw(mono, _tag, 11) / 2, _ny + 18, 11, _c)
                if _n.get("stale"):
                    text(mono, "STALE", _nx - tw(mono, "STALE", 10) / 2, _ny + 30, 10, WARN)
            # pending joiner on the ring's edge
            for _ji, _jm in enumerate(_cjoin):
                _ja = -90 + _ji * 40
                _jrad = math.radians(_ja); _jR = _rr + 6
                _jx = _rcx + _jR * math.cos(_jrad); _jy = _rcy + _jR * math.sin(_jrad)
                _jp2 = 120 + int(120 * (0.5 + 0.5 * math.sin(t * 5)))
                draw_poly_lines_ex(Vector2(_jx, _jy), 6, 14, t * 40, 2,
                                   C(WARN.r, WARN.g, WARN.b, _jp2))
                text(monoB, "?", _jx - 4, _jy - 8, 18, WARN)
            # core glyph
            _corp = 150 + int(80 * (0.5 + 0.5 * math.sin(t * 2.5)))
            draw_ring(Vector2(_rcx, _rcy), 40, 42, 0, 360, 48, C(53, 230, 255, _corp))
            draw_circle(_rcx, _rcy, 30, C(10, 26, 34, 255))
            draw_poly_lines_ex(Vector2(_rcx, _rcy), 6, 26, t * 6, 2, TEAL)
            gtext(dispB, "CORE", _rcx - tw(dispB, "CORE", 17) / 2, _rcy - 16, 17, HI, 1)
            _hg = "GPS" if _sm["gps"] else "NOGPS"
            text(mono, _hg, _rcx - tw(mono, _hg, 11) / 2, _rcy + 4, 11,
                 SUCCESS if _sm["gps"] else WARN)

            # ---------- node health table (right) ----------
            _htx = 508
            _tw = W - (_htx - 8) - 16             # table width (right edge ~1264)
            draw_rectangle_rounded(Rectangle(_htx - 8, _top, _tw, 468), 0.04, 6, C(8, 12, 19, 255))
            _cols = [(_htx, "#"), (_htx + 40, "NODE"), (_htx + 116, "ROLE"),
                     (_htx + 188, "SLICE"), (_htx + 290, "REC/MIN"),
                     (_htx + 410, "DEDUP"), (_htx + 536, "TEMP"),
                     (_htx + 598, "UP"), (_htx + 676, "DRP"), (_htx + 708, "STATE")]
            for _cx, _lab in _cols: text(mono, _lab, _cx, _top + 12, 15, DIM)
            draw_line(_htx, _top + 38, _htx - 8 + _tw - 8, _top + 38, EDGE)
            if not _cn:
                _wm = "no nodes checked in yet" if _active else "core is off"
                text(mono, _wm, _htx, _top + 66, 18, DIM)
            # scrolling window: keep the selected row in view, handle any node count
            _rowh = 40
            _vis = max(1, (468 - 52) // _rowh)
            fleet_sel = max(0, min(fleet_sel, max(0, len(_cn) - 1)))
            _first = (max(0, min(fleet_sel - _vis // 2, len(_cn) - _vis))
                      if len(_cn) > _vis else 0)
            _rowx, _roww = _htx - 4, _tw - 8
            for _vi, _n in enumerate(_cn[_first:_first + _vis]):
                _i = _first + _vi
                _ry = _top + 48 + _vi * _rowh
                _c = _ncol(_n)
                if _vi % 2 == 0:
                    draw_rectangle(_rowx, _ry - 5, _roww, _rowh - 4, C(255, 255, 255, 5))
                if _i == fleet_sel:             # operator's selection (channel-pin cursor)
                    draw_rectangle(_rowx, _ry - 5, _roww, _rowh - 4, C(HI.r, HI.g, HI.b, 34))
                text(monoB, str(_n.get("idx", "?")), _htx, _ry, 18, HI)
                text(monoB, _n.get("mac", "")[-4:], _htx + 40, _ry, 18, _c)
                text(mono, (_n.get("role") or "").upper()[:4], _htx + 116, _ry, 16, _c)
                _pin = _n.get("pin")            # manual channel band set by the operator
                text(mono, (("*%s" % _n.get("ch", "")) if _pin else str(_n.get("ch", ""))),
                     _htx + 188, _ry, 16, WARN if _pin else TXT)
                # rec/min + bar
                _rm = _ival(_n.get("rec_min"))
                text(mono, str(_rm), _htx + 290, _ry, 16, TXT)
                _bw = int(min(1.0, _rm / 100.0) * 60)
                draw_rectangle(_htx + 342, _ry + 8, 60, 7, C(30, 40, 52, 255))
                if _bw: draw_rectangle(_htx + 342, _ry + 8, _bw, 7, C(_c.r, _c.g, _c.b, 230))
                # dedup bar
                _dd = _ival(_n.get("dedup"))
                _dc = DANGER if _dd >= 70 else (WARN if _dd >= 45 else SUCCESS)
                draw_rectangle(_htx + 410, _ry + 7, 54, 8, C(30, 40, 52, 255))
                draw_rectangle(_htx + 410, _ry + 7, int(_dd / 100.0 * 54), 8, _dc)
                text(mono, "%d%%" % _dd, _htx + 470, _ry, 14, _dc)
                # temp
                _tp = _n.get("temp", "--")
                _tc = DANGER if (_tp not in ("--", "") and _ival(_tp) >= 58) else TXT
                text(mono, _tp if _tp == "--" else "%sC" % _tp, _htx + 536, _ry, 16, _tc)
                text(mono, _upfmt(_n.get("uptime")), _htx + 598, _ry, 16, DIM)
                _drp = _ival(_n.get("dropouts"))
                text(mono, str(_drp), _htx + 676, _ry, 16, WARN if _drp else TXT)
                # state badge
                if _n.get("stale"): _bd, _bc = "STALE", WARN
                elif _n.get("full"): _bd, _bc = "FULL", DANGER
                elif not _n.get("by_core", True): _bd, _bc = "SELF", WARN
                else: _bd, _bc = "OK", SUCCESS
                text(monoB, _bd, _htx + 708, _ry, 15, _bc)
            # scrollbar when the fleet is taller than the window
            if len(_cn) > _vis:
                _sbx, _trky, _trkh = _htx - 8 + _tw - 4, _top + 48, _vis * _rowh
                draw_rectangle(_sbx, _trky, 3, _trkh, C(40, 50, 62, 255))
                _thh = max(20, int(_trkh * _vis / len(_cn)))
                _thy = _trky + int((_trkh - _thh) * _first / max(1, len(_cn) - _vis))
                draw_rectangle(_sbx, _thy, 3, _thh, TEAL)

            # ---------- footer ----------
            _gfix = _sm["gps"]
            text(mono, ("GPS: FIX - fleet hits stamped with position"
                        if _gfix else
                        "GPS: no fix (indoors?) - fleet hits still logged, mapped once a fix lands"),
                 24, H - 52, 14, SUCCESS if _gfix else WARN)
            text(mono, "[UP/DN] node  [L/R] task  [A] adopt  [R] release  [E] export key  [X] stop  [ESC] hide",
                 24, H - 32, 15, TXT)

            # ---------- fleet-screen modals: release confirm / fleet-key export ----------
            if cluster_overlay == "release":
                _ow, _oh = 760, 260
                _ox, _oy = (W - _ow) // 2, (H - _oh) // 2
                draw_rectangle(0, 0, W, H, C(2, 4, 8, 210))
                cyber_panel(_ox, _oy, _ow, _oh, WARN)
                gtext(dispB, "RELEASE NODE?", _ox + 30, _oy + 22, 26, WARN, 1)
                _sel = _cn[fleet_sel] if 0 <= fleet_sel < len(_cn) else None
                _mac = (_sel or {}).get("mac", "--")
                text(mono, "Releasing tells the node to DROP the fleet key and re-join as new,", _ox + 30, _oy + 70, 16, TXT)
                text(mono, "so another rig (e.g. a phone) can adopt it. Signed with the key.", _ox + 30, _oy + 94, 16, TXT)
                text(monoB, "Selected node:  %s" % _mac, _ox + 30, _oy + 128, 18, ICE)
                text(monoB, "[R] release THIS node", _ox + 30, _oy + 172, 18, SUCCESS)
                text(monoB, "[A] release ALL nodes", _ox + 30, _oy + 200, 18, DANGER)
                text(mono, "[ESC] cancel", _ox + _ow - 30 - tw(mono, "[ESC] cancel", 16), _oy + 200, 16, GHOST)
            elif cluster_overlay == "export":
                _line = bk.fleet_key_export()
                _ow, _oh = 720, 560
                _ox, _oy = (W - _ow) // 2, (H - _oh) // 2
                draw_rectangle(0, 0, W, H, C(2, 4, 8, 220))
                cyber_panel(_ox, _oy, _ow, _oh, TEAL)
                gtext(dispB, "FLEET KEY  //  IMPORT ON PHONE", _ox + 30, _oy + 20, 22, HI, 1)
                if not _line:
                    text(monoB, "No fleet key on this rig (~/.wdgo/fleet.key).",
                         _ox + 30, _oy + 90, 18, WARN)
                    text(mono, "Adopt a node first, or copy the key here.", _ox + 30, _oy + 120, 16, DIM)
                else:
                    text(mono, "SECRET - show only to your own phone. Do NOT run the cluster",
                         _ox + 30, _oy + 58, 14, WARN)
                    text(mono, "on this rig AND the phone at the same time (they fight for nodes).",
                         _ox + 30, _oy + 78, 14, WARN)
                    try:
                        import qr as _qrmod
                        _m = _qrmod.matrix(_line)
                    except Exception:
                        _m = None
                    if _m:
                        _mods = len(_m)
                        _scale = max(2, min(8, (_oh - 230) // _mods))
                        _qpx = _mods * _scale
                        _qx = _ox + (_ow - _qpx) // 2
                        _qy = _oy + 104
                        # white quiet-zone backing so a phone camera locks on
                        draw_rectangle(_qx - _scale * 2, _qy - _scale * 2,
                                       _qpx + _scale * 4, _qpx + _scale * 4, C(255, 255, 255, 255))
                        for _ry, _row in enumerate(_m):
                            for _rx, _dark in enumerate(_row):
                                if _dark:
                                    draw_rectangle(_qx + _rx * _scale, _qy + _ry * _scale,
                                                   _scale, _scale, C(0, 0, 0, 255))
                        _ly = _qy + _qpx + _scale * 2 + 14
                    else:
                        text(monoB, "(install 'segno' on this rig for a scannable QR)",
                             _ox + 30, _oy + 110, 15, DIM)
                        _ly = _oy + 150
                    # the paste line, wrapped so the whole WDGFLEET1:... is readable
                    text(mono, "or type / paste this line into the phone:", _ox + 30, _ly, 14, DIM)
                    _ly += 22
                    _chunk = 58
                    for _i in range(0, len(_line), _chunk):
                        text(monoB, _line[_i:_i + _chunk], _ox + 30, _ly, 15, SUCCESS)
                        _ly += 20
                text(mono, "[E] / [ESC] close", _ox + _ow - 30 - tw(mono, "[E] / [ESC] close", 14),
                     _oy + _oh - 28, 14, GHOST)

        if uvk5_screen:
            _um = bk.uvk5()
            _ust = bk.uvk5_status()
            AG = C(120, 230, 170, 255)          # lokalny zielony
            UG = C(169, 188, 199, 255)           # przygaszony (GHOST za ciemny tu)
            _now_m = time.monotonic()
            _conn = bool(_ust.get("connected"))

            def _heat(_d):
                _STOPS = ((-140, (16, 27, 43)), (-120, (36, 71, 111)),
                          (-100, (22, 125, 152)), (-80, (82, 200, 163)),
                          (-60, (241, 204, 100)), (-40, (255, 128, 91)))
                if _d is None: return C(10, 16, 24, 255)
                if _d <= -140: _r, _g, _b = _STOPS[0][1]
                elif _d >= -40: _r, _g, _b = _STOPS[-1][1]
                else:
                    _r, _g, _b = _STOPS[-1][1]
                    for _k in range(len(_STOPS) - 1):
                        _a0, _c0 = _STOPS[_k]; _a1, _c1 = _STOPS[_k + 1]
                        if _a0 <= _d <= _a1:
                            _t = (_d - _a0) / float(_a1 - _a0)
                            _r = _c0[0] + (_c1[0] - _c0[0]) * _t
                            _g = _c0[1] + (_c1[1] - _c0[1]) * _t
                            _b = _c0[2] + (_c1[2] - _c0[2]) * _t
                            break
                return C(int(_r), int(_g), int(_b), 255)

            def _modestr(_mod, _bw):
                if _mod == "fm": return "NFM" if _bw == "narrow" else "FM"
                return str(_mod).upper()

            def _hintbar(_s):
                # shrink the key legend to fit the screen width (it overflowed on
                # the uConsole panel and could not scroll). Fits any resolution.
                _wmax = W - 64
                _w = tw(mono, _s, 22)
                _sz = 22 if _w <= _wmax else max(14, int(22.0 * _wmax / _w))
                text(mono, _s, 32, 660, _sz, UG)

            # background + faint vertical grid in the content area
            draw_rectangle(0, 0, int(W), int(H), C(4, 10, 8, 255))
            for _gx in range(0, int(W), 64):
                draw_line(int(_gx), 128, int(_gx), 644, C(120, 230, 170, 7))

            # --- header (y 16..60) ---
            gtext(dispB, "RADIO UV-K5", 32, 16, 36, AG, 1)
            if not _conn:
                _hs = "NO CONNECTION"
                text(dispB, _hs, int(W - 32 - tw(dispB, _hs, 28)), 24, 28, WARN)
            else:
                _wantmap = {"vfo": "VFO", "scan": "SCANNER", "aprs": "APRS RX",
                            "stream": "RSSI", "idle": "IDLE"}
                _ml = _wantmap.get(_ust.get("want"), str(_ust.get("want") or "").upper())
                _hs = "%s  /  %s  /  RX ONLY" % (_ust.get("version") or "UV-K5", _ml)
                text(mono, _hs, int(W - 32 - tw(mono, _hs, 24)), 30, 24, C(200, 255, 230, 220))

            # --- tabs (y 68..112) ---
            _tabs = ("VFO", "SCANNER", "STATIONS", "MESSAGES")
            _tabx = 32
            for _i, _tn in enumerate(_tabs):
                _on = (_i == uvk5_tab)
                text(dispB, _tn, int(_tabx), 72, 28, HI if _on else UG)
                if _on:
                    draw_rectangle(int(_tabx), 108, int(tw(dispB, _tn, 28)), 4, AG)
                _tabx += 304

            # ============================ VFO ============================
            if uvk5_tab == 0:
                # frequency panel (32,128,792,188)
                draw_rectangle(32, 128, 792, 188, C(9, 18, 14, 255))
                draw_rectangle_lines_ex(Rectangle(32, 128, 792, 188), 1, C(120, 230, 170, 45))
                _scl = _scale_box[0]
                if uvk5_edit:
                    text(monoB, "EDIT", 48, 142, 24, ICE)
                    _hz = int(uvk5_edit_hz)
                    _fs = "%03d.%05d" % (_hz // 1000000, (_hz % 1000000) // 10)
                else:
                    text(monoB, "RX FREQUENCY", 48, 142, 24, UG)
                    _hz = int(round(uvk5_vfo_mhz * 1000000))
                    _ip, _fp = ("%.5f" % (_hz / 1000000.0)).split(".")
                    _fp = _fp.rstrip("0")
                    if len(_fp) < 3: _fp = (_fp + "000")[:3]
                    _fs = _ip + "." + _fp
                gtext(monoB, _fs, 48, 176, 80, AG, 1)
                _numw = tw(monoB, _fs, 80)
                _mhzy = 176 + int((80 - 32) * _scl)
                text(mono, "MHz", int(48 + _numw + 14), int(_mhzy), 32, UG)
                if uvk5_edit:
                    _charw = tw(monoB, "0", 80)
                    _si = (0, 1, 2, 4, 5, 6, 7, 8)[max(0, min(7, uvk5_edit_digit))]
                    _ux = 48 + _si * _charw
                    _uy = 176 + int(80 * _scl) + 2
                    draw_rectangle(int(_ux), int(_uy), int(_charw), 4, ICE)

                # parameters (32,328,792,68)
                draw_rectangle(32, 328, 792, 68, C(9, 16, 13, 255))
                _bwtxt = "FILTER NARROW" if uvk5_vfo_bw == "narrow" else "FILTER WIDE"
                text(monoB, "%s     %s     STEP %g kHz"
                     % (_modestr(uvk5_vfo_mod, uvk5_vfo_bw), _bwtxt, uvk5_step_khz),
                     48, 346, 26, C(200, 255, 230, 220))

                # S-METER (32,408,792,236)
                draw_rectangle(32, 408, 792, 236, C(9, 16, 13, 255))
                draw_rectangle_lines_ex(Rectangle(32, 408, 792, 236), 1, C(120, 230, 170, 30))
                text(monoB, "SIGNAL", 48, 424, 28, UG)
                _rssi = _ust.get("rssi"); _age = _ust.get("rssi_age")
                _live = (_conn and isinstance(_rssi, (int, float))
                         and (_age is None or _age <= 0.8))
                _rtxt = ("%d dBm" % int(_rssi)) if _live else "-- dBm"
                text(monoB, _rtxt, int(824 - 24 - tw(monoB, _rtxt, 40)), 420, 40,
                     AG if _live else UG)
                _bx, _by = 56, 504
                _segw, _segh, _gap = 19, 32, 4
                _lit = max(0, min(32, int((_rssi + 130) / 2.5))) if _live else 0
                for _i in range(32):
                    _sx = _bx + _i * (_segw + _gap)
                    _full = TEAL if _i < 16 else (AG if _i < 24 else WARN)
                    if _i < _lit:
                        _col = _full
                    else:
                        _col = C(_full.r // 6, _full.g // 6, _full.b // 6, 255)
                    draw_rectangle(int(_sx), int(_by), int(_segw), int(_segh), _col)
                # peak-hold marker (~1 s)
                if _live:
                    if uvk5_peak_dbm is None or _rssi >= uvk5_peak_dbm:
                        uvk5_peak_dbm = _rssi; uvk5_peak_t = _now_m
                    elif (_now_m - uvk5_peak_t) > 1.0:
                        uvk5_peak_dbm = _rssi; uvk5_peak_t = _now_m
                    _pl = max(0, min(32, int((uvk5_peak_dbm + 130) / 2.5)))
                    if _pl > 0:
                        _psx = _bx + (_pl - 1) * (_segw + _gap) + _segw
                        draw_rectangle(int(_psx), int(_by - 4), 2, int(_segh + 8), HI)
                for _dbm, _seg in ((-130, 0), (-110, 8), (-90, 16), (-70, 24), (-50, 32)):
                    _lx = _bx + _seg * (_segw + _gap)
                    _ls = "%d" % _dbm
                    text(mono, _ls, int(_lx - tw(mono, _ls, 22) / 2.0), 548, 22, UG)
                # live readback: what the RADIO itself reports (freq + mode). Updates
                # the instant the operator retunes on the radio, not only from the game.
                _rm = str(_ust.get("radio_mode") or "idle").upper()
                _rrf = _ust.get("radio_freq")
                _rrfs = ("%.4f MHz" % _rrf) if (_conn and _rrf) else "----.---- MHz"
                text(mono, "RADIO %s   STATE %s   SQL %s"
                     % (_rrfs, _rm, "OPEN" if _live else "CLOSED"),
                     48, 596, 22, UG)

                # PRESETY (840,128,408,516)
                draw_rectangle(840, 128, 408, 516, C(9, 18, 14, 255))
                draw_rectangle_lines_ex(Rectangle(840, 128, 408, 516), 1, C(120, 230, 170, 45))
                text(dispB, "PRESETS", 856, 140, 28, AG)
                _ps = _um.presets() if _um else []
                _curf = _um.vfo_freq() if _um else uvk5_vfo_mhz
                _py = 188
                for _i, _pr in enumerate(_ps):
                    _lbl, _mhz, _mod, _bw = _pr
                    _psel = (uvk5_preset_focus and _i == uvk5_preset_sel)
                    if _psel:
                        draw_rectangle_lines_ex(Rectangle(848, _py - 6, 392, 64), 2, ICE)
                    _tuned = (_curf is not None and abs(_curf - _mhz) < 1e-4)
                    text(dispB, ("> " if _tuned else "") + str(_lbl), 864, int(_py), 26,
                         HI if _psel else C(200, 255, 230, 220))
                    text(mono, "%g MHz" % _mhz, 864, int(_py + 34), 24, UG)
                    _py += 72

                _hint = ("[<-/->] cyfra   [UP/DN] +/-   [M] mod   [B] pasmo   [ENTER] OK   [ESC] anuluj"
                         if uvk5_edit else
                         ("[UP/DN] select   [ENTER] apply   [P]/[ESC] close list"
                          if uvk5_preset_focus else
                          "[UP/DN] step %g kHz   [K] step   [ENTER] edit   [P] presets   [<-/->] tab   [ESC] map" % uvk5_step_khz))
                _hintbar(_hint)

            # ========================== SKANER ==========================
            elif uvk5_tab == 1:
                _lp, _lr, _lseq = _um.latest_sweep() if _um else (None, None, 0)
                _params, _rows = _um.sweeps() if _um else (None, [])
                if _lseq != uvk5_scan_seq:
                    uvk5_scan_seq = _lseq; uvk5_scan_seq_t = _now_m
                _stale = (_now_m - uvk5_scan_seq_t) > 2.0
                _sx0, _sy0, _sw, _sh = 112, 180, 1088, 240
                _wx, _wy, _ww, _wh = 112, 468, 1088, 160

                # readout bar (32,128,1216,44)
                draw_rectangle(32, 128, 1216, 44, C(9, 16, 13, 255))
                if not _lp or not _lr:
                    text(mono, "Scanning 2m (sweep)... collecting samples.", 48, 138, 22, UG)
                    _pk = None; _curi = 0; _pts = 0; _start = 144.0; _step = 0.025
                else:
                    _start, _step, _pts = _lp
                    _pk = None
                    for _ci, _d in enumerate(_lr):
                        if _d is not None and (_pk is None or _d > _lr[_pk]): _pk = _ci
                    _curi = uvk5_scan_cursor if uvk5_scan_cursor >= 0 else (_pk if _pk is not None else 0)
                    _curi = max(0, min(_pts - 1, _curi))
                    _agestr = "%.1f s" % max(0.0, _now_m - uvk5_scan_seq_t)
                    _ax = int(1248 - tw(mono, _agestr, 22))
                    text(mono, _agestr, _ax, 138, 22, UG)
                    if uvk5_scan_cursor >= 0 and _pk is not None and _curi != _pk:
                        _cd = _lr[_curi]
                        text(monoB, "CURSOR %.4f MHz   %s"
                             % (_start + _curi * _step,
                                ("%d dBm" % int(_cd)) if _cd is not None else "--"),
                             48, 132, 30, ICE)
                        _pd = _lr[_pk]
                        _pstr = "PEAK %.4f MHz   %s" % (_start + _pk * _step,
                                ("%d dBm" % int(_pd)) if _pd is not None else "--")
                        text(mono, _pstr, int(_ax - 24 - tw(mono, _pstr, 22)), 138, 22, WARN)
                    else:
                        _pd = _lr[_pk] if _pk is not None else None
                        text(monoB, "PEAK %.4f MHz   %s"
                             % (_start + (_pk if _pk is not None else 0) * _step,
                                ("%d dBm" % int(_pd)) if _pd is not None else "--"),
                             48, 132, 30, WARN if _pd is not None else UG)

                # spectrum (112,180,1088,240)
                draw_rectangle(int(_sx0), int(_sy0), int(_sw), int(_sh), C(6, 12, 10, 255))
                for _g in range(-140, -39, 20):
                    _gy = _sy0 + int(_sh * (-40 - _g) / 100.0)
                    draw_line(int(_sx0), int(_gy), int(_sx0 + _sw), int(_gy), C(120, 230, 170, 20))
                    text(mono, "%d" % _g, int(_sx0 - tw(mono, "%d" % _g, 22) - 8),
                         int(_gy - 10), 22, UG)
                _cellw = _sw / float(_pts) if _pts else _sw
                if _lr and _pts:
                    for _ci, _d in enumerate(_lr):
                        if _d is None: continue
                        _frac = max(0.0, min(1.0, (-40 - _d) / 100.0))
                        _bh = int((1.0 - _frac) * _sh)
                        _cx = _sx0 + _ci * _cellw
                        _barw = max(1, int(_cellw) - 2)
                        draw_rectangle(int(_cx + 1), int(_sy0 + _sh - _bh), int(_barw),
                                       int(_bh), _heat(_d))
                    if _pk is not None and _lr[_pk] is not None:
                        _pfrac = max(0.0, min(1.0, (-40 - _lr[_pk]) / 100.0))
                        _ptx = int(_sx0 + _pk * _cellw + _cellw / 2.0)
                        _pty = int(_sy0 + _pfrac * _sh) - 6
                        draw_triangle(Vector2(_ptx - 7, _pty - 10), Vector2(_ptx + 7, _pty - 10),
                                      Vector2(_ptx, _pty), WARN)
                        draw_triangle(Vector2(_ptx, _pty), Vector2(_ptx + 7, _pty - 10),
                                      Vector2(_ptx - 7, _pty - 10), WARN)

                # shared MHz axis (112,424,1088,36)
                if _pts:
                    for _idx in (0, (_pts - 1) // 2, _pts - 1):
                        _cx = _sx0 + _idx * _cellw + _cellw / 2.0
                        _ls = "%.3f" % (_start + _idx * _step)
                        text(mono, _ls, int(_cx - tw(mono, _ls, 22) / 2.0), 430, 22, UG)

                # waterfall (112,468,1088,160) newest on top
                draw_rectangle(int(_wx), int(_wy), int(_ww), int(_wh), C(4, 8, 12, 255))
                if _rows and _params:
                    _wps, _wpst, _wpts = _params
                    _rowh = 2; _maxrows = min(80, _wh // _rowh)
                    _recent = _rows[-_maxrows:]
                    _cw = _ww / float(max(1, _wpts))
                    for _ri, _rowd in enumerate(reversed(_recent)):
                        _ry = _wy + _ri * _rowh
                        for _ci, _d in enumerate(_rowd):
                            draw_rectangle(int(_wx + _ci * _cw), int(_ry),
                                           max(1, int(_cw) + 1), int(_rowh), _heat(_d))

                # cursor line through both plots
                if uvk5_scan_cursor >= 0 and _pts:
                    _ccx = int(_sx0 + _curi * _cellw + _cellw / 2.0)
                    draw_line(_ccx, int(_sy0), _ccx, int(_sy0 + _sh), ICE)
                    draw_line(_ccx, int(_wy), _ccx, int(_wy + _wh), ICE)
                if _stale and _lp:
                    text(mono, "NO NEW SWEEP", 48, int(_wy + _wh + 6), 22, UG)

                _hintbar("[UP/DN] cursor   [P] track peak   [ENTER] tune in VFO   [<-/->] tab   [ESC] map")

            # ========================== STACJE ==========================
            elif uvk5_tab == 2:
                _sts = sorted(bk.uvk5_stations(), key=lambda s: -s.last_mono)
                _by0, _by1 = 128, 644
                if not _sts:
                    text(mono, "No stations. APRS RX on 144.800 MHz - waiting for a packet.",
                         32, _by0 + 10, 24, UG)
                else:
                    uvk5_sel = max(0, min(uvk5_sel, len(_sts) - 1))
                _lw, _row = 600, 36
                _nshow = min(len(_sts), max(0, (_by1 - _by0) // _row))
                for _i in range(_nshow):
                    _s = _sts[_i]; _yy = _by0 + _i * _row
                    if _i == uvk5_sel:
                        draw_rectangle(32, int(_yy - 4), _lw, _row, C(120, 230, 170, 30))
                        draw_rectangle(32, int(_yy - 4), 4, _row, AG)
                    _pin = "o" if _s.has_position else ("~" if _s.approximate else "-")
                    text(mono, "%-9.9s %4dp %s %5ds" % (str(_s.call), _s.count, _pin,
                         int(_now_m - _s.last_mono)), 44, int(_yy), 24,
                         AG if _i == uvk5_sel else C(200, 255, 230, 210))
                if _sts and 0 <= uvk5_sel < len(_sts):
                    _s = _sts[uvk5_sel]; _dx = 680
                    draw_line(_dx - 20, int(_by0), _dx - 20, int(_by1), C(120, 230, 170, 40))
                    gtext(dispB, str(_s.call), _dx, _by0, 28, AG, 1)
                    _yy = _by0 + 56
                    if _s.has_position:
                        text(mono, "%.5f, %.5f" % (_s.lat, _s.lon), _dx, int(_yy), 24, C(200, 255, 230, 220)); _yy += 36
                    elif _s.approximate:
                        text(mono, "pozycja przyblizona", _dx, int(_yy), 24, WARN); _yy += 36
                    else:
                        text(mono, "no position (status/message)", _dx, int(_yy), 24, UG); _yy += 36
                    if _s.course is not None and _s.speed_kn is not None:
                        text(mono, "kurs %03d   %.0f kn (%.0f km/h)" % (_s.course, _s.speed_kn,
                             _s.speed_kn * 1.852), _dx, int(_yy), 24, C(200, 255, 230, 200)); _yy += 34
                    if _s.symbol:
                        text(mono, "symbol %s   typ %s" % (_s.symbol, _s.kind), _dx, int(_yy), 24, UG); _yy += 34
                    if _s.comment:
                        text(mono, str(_s.comment)[:52], _dx, int(_yy), 24, C(200, 255, 230, 200)); _yy += 34
                    text(mono, "packets: %d   %ds ago" % (_s.count, int(_now_m - _s.last_mono)),
                         _dx, int(_yy), 24, UG)
                _hintbar("[UP/DN] select   [A] APRS on/off   [<-/->] tab   [ESC] map")

            # ======================== WIADOMOSCI ========================
            elif not uvk5_compose:
                _msgs = _um.messages() if _um else []
                _by0, _by1 = 128, 644
                _total = len(_msgs)
                if uvk5_msg_scroll > 0 and _total > uvk5_msg_count:
                    uvk5_msg_scroll += (_total - uvk5_msg_count)   # new packet must not move read text
                uvk5_msg_count = _total
                if not _msgs:
                    text(mono, "No received messages/bulletins (what is on air, RX).",
                         32, _by0 + 10, 24, UG)
                _row = 32; _maxn = max(1, (_by1 - _by0) // _row)
                _view = list(reversed(_msgs))      # newest first
                uvk5_msg_scroll = max(0, min(uvk5_msg_scroll, max(0, len(_view) - 1)))
                _view = _view[uvk5_msg_scroll:uvk5_msg_scroll + _maxn]
                for _i, _m in enumerate(_view):
                    _mono, _src, _k, _txt = _m; _yy = _by0 + _i * _row
                    _kc = ICE if _k == "message" else C(200, 220, 120, 255)
                    text(mono, "%-9.9s" % str(_src), 32, int(_yy), 24, _kc)
                    _ts = "%ds" % int(_now_m - _mono)
                    text(mono, _ts, int(1248 - tw(mono, _ts, 22)), int(_yy), 22, UG)
                    text(mono, str(_txt)[:92], 220, int(_yy), 24, C(200, 255, 230, 210))
                _nlabel = "[N] Resume draft" if uvk5_c_started else "[N] New"
                _hintbar("[UP/DN] scroll   %s   [A] APRS on/off   [<-/->] tab   [ESC] map" % _nlabel)

            # ============== WIADOMOSCI > REDAKTOR APRS (nakladka) ==============
            # Buduje i pokazuje ramke TNC2 — nic NIE nadaje, przycisk WYSLIJ zablokowany.
            else:
                if uvk5_c_err and (_now_m - uvk5_c_err_t) > 1.5:
                    uvk5_c_err = ""
                # active content + preview (pure, stateless encoder calls)
                _atext = (uvk5_c_text_msg if uvk5_c_type == "message"
                          else uvk5_c_text_bln if uvk5_c_type == "bulletin"
                          else uvk5_c_text_sts)
                _limit = aprsmod.CONTENT_LIMIT[uvk5_c_type]
                _frame = aprsmod.build_frame(uvk5_c_mycall, uvk5_c_type, dest=uvk5_c_dest,
                                             bulletin=uvk5_c_bulletin, text=_atext)
                _complete, _reason = aprsmod.frame_status(uvk5_c_mycall, uvk5_c_type, dest=uvk5_c_dest,
                                                          bulletin=uvk5_c_bulletin, text=_atext)

                def _wrap_mono(_s, _sz, _maxw):
                    # width-based wrap that PRESERVES every char (incl. the significant
                    # addressee spaces) — never word-wraps or collapses runs of spaces.
                    _ls = []; _cur = ""
                    for _ch in _s:
                        if _cur and tw(mono, _cur + _ch, _sz) > _maxw:
                            _ls.append(_cur); _cur = _ch
                        else:
                            _cur += _ch
                    if _cur: _ls.append(_cur)
                    return _ls or [""]

                def _cfield(_x, _y, _w, _h, _label, _value, _ph, _focused, _cursor=None, _note=""):
                    _x, _y, _w, _h = int(_x), int(_y), int(_w), int(_h)
                    _erh = _focused and bool(uvk5_c_err)
                    draw_rectangle(_x, _y, _w, _h, C(9, 18, 14, 235))
                    draw_rectangle_lines_ex(Rectangle(_x, _y, _w, _h),
                                            2 if _focused else 1, ICE if _focused else TEAL)
                    text(dispB, _label, int(_x + 12), int(_y + 6), 28, UG)
                    _vx = _x + 12; _vy = _y + 40
                    if _value:
                        text(mono, _value, int(_vx), int(_vy), 26, HI)
                    else:
                        text(mono, _ph, int(_vx), int(_vy), 26, UG)
                    if _focused and _cursor is not None:
                        _cc = max(0, min(_cursor, len(_value)))
                        _cx = _vx + tw(mono, _value[:_cc], 26)
                        draw_line(int(_cx), int(_vy), int(_cx), int(_vy + 30), ICE)
                    if _erh:
                        draw_line(_x, _y + _h - 1, _x + _w, _y + _h - 1, WARN)
                        _ew = tw(mono, uvk5_c_err, 24)
                        text(mono, uvk5_c_err, int(_x + _w - 12 - _ew), int(_y + 8), 24, WARN)
                    elif _note:
                        _nw = tw(mono, _note, 24)
                        text(mono, _note, int(_x + _w - 12 - _nw), int(_y + 8), 24, UG)

                # --- title row (32,128,1216,44) ---
                gtext(dispB, "Compose APRS", 32, 128, 36, AG, 1)
                _rx = "Receive only - RX"
                text(monoB, _rx, int(1248 - tw(monoB, _rx, 24)), 134, 24, UG)

                # --- Typ selector (32,180,1216,44) ---
                _segs = (("message", "Message"), ("bulletin", "Bulletin"), ("status", "Status"))
                _sx = 32; _sel_rect = None
                for _tk, _tl in _segs:
                    _issel = (uvk5_c_type == _tk)
                    _tw2 = tw(dispB, _tl, 28)
                    text(dispB, _tl, int(_sx), 184, 28, HI if _issel else UG)
                    if _issel:
                        draw_rectangle(int(_sx), 216, int(_tw2), 3, AG)   # selected underlined AG always
                        _sel_rect = (int(_sx), int(_tw2))
                    _sx += int(_tw2) + 48
                if uvk5_c_field == 0 and _sel_rect:                        # focus ring on the selector
                    draw_rectangle_lines_ex(Rectangle(_sel_rect[0] - 6, 178, _sel_rect[1] + 12, 42), 2, ICE)

                # --- Nadawca (32,236,592,76) ---
                _snote = "Add SSID 0-15" if uvk5_c_mycall.endswith("-") else ""
                _cfield(32, 236, 592, 76, "Sender - MYCALL + SSID", uvk5_c_mycall,
                        "Set your own call", uvk5_c_field == 1,
                        uvk5_c_cursor if uvk5_c_field == 1 else None, _snote)

                # --- Adresowanie (640,236,608,76) — zalezy od typu ---
                if uvk5_c_type == "message":
                    _cfield(640, 236, 608, 76, "Addressee", uvk5_c_dest, "Addressee call",
                            uvk5_c_field == 2, uvk5_c_cursor if uvk5_c_field == 2 else None)
                elif uvk5_c_type == "bulletin":
                    _cfield(640, 236, 608, 76, "Bulletin number", uvk5_c_bulletin, "0",
                            uvk5_c_field == 2, None, "BLN%s" % (uvk5_c_bulletin[:1] or "0"))
                else:   # status: static, skipped by focus
                    draw_rectangle(640, 236, 608, 76, C(9, 18, 14, 235))
                    draw_rectangle_lines_ex(Rectangle(640, 236, 608, 76), 1, TEAL)
                    text(dispB, "Adresowanie", 652, 242, 28, UG)
                    text(mono, "General status - no addressee", 652, 276, 26, UG)

                # --- Tresc (32,324,1216,80) + licznik ---
                draw_rectangle(32, 324, 1216, 80, C(9, 18, 14, 235))
                draw_rectangle_lines_ex(Rectangle(32, 324, 1216, 80),
                                        2 if uvk5_c_field == 3 else 1, ICE if uvk5_c_field == 3 else TEAL)
                text(dispB, "Body", 44, 330, 28, UG)
                _cnt = "%d/%d" % (len(_atext), _limit)
                _cntc = WARN if len(_atext) >= _limit else UG
                text(mono, _cnt, int(1236 - tw(mono, _cnt, 24)), 332, 24, _cntc)
                text(mono, _atext if _atext else "", 44, 366, 26, HI)
                if uvk5_c_field == 3:
                    _cc = max(0, min(uvk5_c_cursor, len(_atext)))
                    _cx = 44 + tw(mono, _atext[:_cc], 26)
                    draw_line(int(_cx), 366, int(_cx), 396, ICE)
                    if uvk5_c_err:
                        draw_line(32, 403, 1248, 403, WARN)
                        text(mono, uvk5_c_err, int(44 + tw(dispB, "Body", 28) + 24), 332, 24, WARN)

                # --- Podglad TNC2 (32,416,1216,108) ---
                draw_rectangle(32, 416, 1216, 108, C(7, 14, 11, 245))
                draw_rectangle_lines_ex(Rectangle(32, 416, 1216, 108), 1, TEAL)
                text(dispB, "TNC2 preview", 44, 422, 28, UG)
                if _complete:
                    _ct = "Ramka kompletna"; text(monoB, _ct, int(1236 - tw(monoB, _ct, 24)), 424, 24, AG)
                else:
                    text(monoB, _reason, int(1236 - tw(monoB, _reason, 24)), 424, 24, WARN)
                _plines = _wrap_mono(_frame, 24, 1192)[:2]
                _ply = 462
                for _li, _pl in enumerate(_plines):
                    if _li == 0 and _frame.startswith("[MYCALL]"):
                        # flag the missing sender: colour the literal [MYCALL] token WARN
                        text(mono, "[MYCALL]", 44, int(_ply), 24, WARN)
                        _rest = _pl[8:]
                        text(mono, _rest, int(44 + tw(mono, "[MYCALL]", 24)), int(_ply), 24, C(200, 255, 230, 220))
                    else:
                        text(mono, _pl, 44, int(_ply), 24, C(200, 255, 230, 220))
                    _ply += 30

                # --- Blokada TX (32,536,1216,108) — WYSLIJ zawsze NIEAKTYWNY ---
                draw_rectangle(48, 558, 184, 56, C(20, 28, 24, 255))
                draw_rectangle_lines_ex(Rectangle(48, 558, 184, 56), 1, UG)
                _bt = "SEND"
                text(monoB, _bt, int(48 + 92 - tw(monoB, _bt, 24) / 2), 572, 24, UG)
                if aprsmod.clean_callsign(uvk5_c_mycall) and aprsmod.valid_callsign(uvk5_c_mycall):
                    _l1 = "Needs TX firmware"
                    _l2 = "Call set. Sending once cable TX is added."
                else:
                    _l1 = "Needs call + TX firmware"
                    _l2 = "Set your own MYCALL. Cable firmware is RX-only."
                text(monoB, _l1, 256, 556, 24, WARN)
                text(mono, _l2, 256, 588, 24, UG)

                # --- Legenda (zalezna od aktywnego pola) ---
                if uvk5_c_field == 0:
                    _hintbar("[<-/->] frame type   [TAB] / [UP/DN] field   [ENTER] next   [ESC] save draft & back")
                elif uvk5_c_field == 2 and uvk5_c_type == "bulletin":
                    _hintbar("[0-9] bulletin number   [TAB] / [UP/DN] field   [ENTER] next   [ESC] save draft & back")
                else:
                    _hintbar("[type] text   [<-/->] cursor   [HOME/END]   [TAB] field   [ENTER] next   [ESC] save draft & back")

        if prox_screen:
            PST = ("UNKNOWN", "WEAK", "NEAR", "CLOSE", "VERY CLOSE", "LOST")
            PTR = {2: "CLOSING FAST", 1: "GETTING CLOSER", 0: "HOLDING",
                   -1: "MOVING AWAY", -2: "MOVING AWAY FAST"}
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 255))
            for gx in range(0, W, 64): draw_line(gx, 46, gx, H, C(53, 230, 255, 7))
            draw_rectangle(0, 0, W, 46, C(9, 13, 20, 255)); draw_line(0, 46, W, 46, MAGENTA)
            gtext(dispB, "WDGWARS  //  PROXIMITY RADAR", 24, 10, 24, HI, 1)
            st_txt, st_c, ident = bk.prox_info()
            sc = {"ok": SUCCESS, "warn": WARN, "off": DIM}.get(st_c, DIM)
            text(monoB, "YOU WDG-%s" % ident, W - 420, 14, 16, SUCCESS)
            text(monoB, st_txt, W - 20 - tw(monoB, st_txt, 16), 14, 16, sc)
            if not bk.prox_on():
                text(monoB, "PROXIMITY RADAR IS OFF", W // 2 - tw(monoB, "PROXIMITY RADAR IS OFF", 24) / 2, 300, 24, DIM)
                text(mono, "press [O] to turn it ON", W // 2 - tw(mono, "press [O] to turn it ON", 18) / 2, 340, 18, ICE)
                text(mono, "[O] on/off    [ESC] back", 24, H - 32, 14, GHOST)
            else:
                hy = 70
                cols = [(24, "PLAYER"), (260, "STATE"), (440, "TREND"), (680, "SIGNAL"), (980, "dBm"), (1090, "MUTUAL")]
                for cxx, lab in cols:
                    text(mono, lab, cxx, hy, 15, DIM)
                draw_line(24, hy + 22, W - 24, hy + 22, EDGE)
                rows = list(bk.prox_rows()) + [dict(r, _stranger=True) for r in bk.prox_strangers()]
                if not rows:
                    text(monoB, "LISTENING", W // 2 - tw(monoB, "LISTENING", 22) / 2, 240, 22, TEAL)
                    text(mono, "no WDGWars nodes in range yet", W // 2 - tw(mono, "no WDGWars nodes in range yet", 18) / 2, 274, 18, DIM)
                else:
                    seen = set(); i = 0
                    for r in rows:
                        lbl = str(r.get("label", "?"))
                        if lbl in seen: continue
                        seen.add(lbl)
                        yy = hy + 40 + i * 40; i += 1
                        if i > 11: break
                        mut = r.get("mutual"); stt = r.get("state") or 0
                        ncol = SUCCESS if mut else (TXT if r.get("_stranger") else TEAL)
                        text(monoB, lbl[:18], 24, yy, 18, ncol)
                        _mdl = r.get("model") or ""
                        if _mdl and not r.get("_stranger"):   # model; a stranger's label already has it
                            text(mono, _mdl, 24, yy + 20, 13, DIM)
                        text(mono, PST[stt] if stt < len(PST) else "?", 260, yy, 18, HI)
                        text(mono, PTR.get(r.get("trend") or 0, ""), 440, yy, 18, ICE)
                        draw_rectangle_lines_ex(Rectangle(680, yy, 260, 16), 1, DIM)
                        bar = max(0, min(20, r.get("bar") or 0))
                        draw_rectangle(682, yy + 2, int(256 * bar / 20), 12, ncol)
                        ema = r.get("ema")
                        text(monoB, ("%d" % int(ema)) if ema is not None else "--", 980, yy, 18, HI)
                        if mut:
                            draw_rectangle(1090, yy, 48, 18, SUCCESS); text(monoB, "YES", 1098, yy + 2, 16, VOID)
                        else:
                            text(mono, "--", 1098, yy, 18, DIM)
                text(mono, "unknown nodes nearby: %d" % bk.prox_unknown(), 24, H - 58, 16, DIM)
                meet = bk.prox_meeting()
                if meet:
                    draw_rectangle(0, H - 48, W, 24, SUCCESS)
                    rssi = meet.get("rssi")
                    mtxt = "*** SPOTKANIE z %s   %s dBm ***" % (meet.get("label", "?"), int(rssi) if rssi is not None else "?")
                    text(monoB, mtxt, W // 2 - tw(monoB, mtxt, 18) / 2, H - 46, 18, VOID)
                text(mono, "[O] on/off    [ESC] back", 24, H - 28, 14, GHOST)

        # Messenger screen (MeshCore / WDGWars chat)
        if msg_screen:
            mcol = {"in": SUCCESS, "dm": ICE, "out": TEAL, "sys": DIM}
            mpre = {"in": "> ", "dm": "> ", "out": "< ", "sys": "- "}
            draw_rectangle(0, 0, W, H, C(4, 7, 12, 255))
            for gx in range(0, W, 64): draw_line(gx, 44, gx, H, C(53, 230, 255, 7))
            # title bar
            if msg_screen == "mesh" and bk.mesh_stack() == "meshtastic":
                ttl = "MESHTASTIC  //  %s  node:%s" % ("ON" if bk.mt_running() else "OFF", bk.mt_name() or "?")
                mlog = [("", "%s: %s" % (s, x), "in") for s, x, _ts in bk.mt_messages()]
                tcolr = C(45, 220, 130)
            elif msg_screen in ("meshcore", "mesh"):
                ttl = "MESHCORE  //  %s  node:%s" % ("ON" if bk.lora_on() else "OFF", bk.mc_node_name())
                mlog = bk.mc_log; tcolr = PURPLE
            else:
                ttl = "WDGWARS  #general  //  you:%s" % bk.wd_nick()
                mlog = bk.wd_log; tcolr = MAGENTA
            draw_rectangle(0, 0, W, 44, C(9, 13, 20, 255)); draw_line(0, 44, W, 44, tcolr)
            gtext(dispB, ttl, 24, 10, 24, HI, 1)
            if msg_screen == "mesh":                 # current band, cyclable with [<>]
                _mmt = bk.mesh_stack() == "meshtastic"
                _bl = (next((l for k, l in bk.mt_regions() if k == bk.mt_region_current()), "")
                       if _mmt else
                       next((r[1] for r in bk.mc_regions() if r[0] == bk.mc_region_current()), ""))
                _bt = "band: %s  [<>]" % _bl
                text(mono, _bt, W - 24 - tw(mono, _bt, 15), 15, 15, tcolr)
            # message log (scrollable, newest at bottom)
            lx0 = 24; ltop = 58; lbot = H - 68; lh = max(22, line_h(18, 4))
            maxlines = (lbot - ltop) // lh
            # keep the log clear of the nodes side-panel and the screen edge at any size
            _logr = (W - 360 if (msg_screen in ("meshcore", "mesh") and mc_contacts_panel) else W) - lx0 - 16
            # Build a flat list of VISUAL ROWS (text, colour, x) by WRAPPING each log
            # entry to the log width so nothing is lost off the right edge. _disp()
            # still sanitises incoming text (strip control chars / fall back glyphs);
            # wrap_px then splits on real measured width (hard-splitting long words).
            # Continuation lines are indented to sit under the text after the prefix.
            _MSG_WRAP_MAX = 8                 # cap rows per entry so one giant msg can't fill the screen
            # Rebuild the wrapped rows only when the log or layout actually changes
            # (new message, width/panel toggle, or switching chat). Wrapping all ~300
            # capped entries every frame would waste measure_text_ex on the CM5;
            # scrolling reuses the cache (it only moves the window, below).
            _wrap_key = (msg_screen, _logr, len(mlog), mlog[-1] if mlog else None)
            if _chat_wrap["key"] != _wrap_key:
                # Each visual row carries the index of the LOG ENTRY it came from
                # (4th tuple field) so #general can highlight every wrapped row of
                # the selected entry. mesh/meshcore ignore the field.
                _vrows = []
                for _eidx, (d, txt, kind) in enumerate(mlog):
                    _mprefix = mpre.get(kind, "  ")
                    _mcolr = mcol.get(kind, TXT)
                    _mpw = tw(mono, _mprefix, 18)
                    _mbw = max(40, _logr - _mpw)
                    _mlines = wrap_px(mono, _disp(txt), 18, _mbw, max_lines=_MSG_WRAP_MAX)
                    if len(_mlines) > _MSG_WRAP_MAX:
                        _mlines = _mlines[:_MSG_WRAP_MAX]
                        _mlines[-1] = clip_px(mono, _mlines[-1] + "…", 18, _mbw)
                    for _mj, _mln in enumerate(_mlines):
                        if _mj == 0:
                            _vrows.append((_mprefix + _mln, _mcolr, lx0, _eidx))
                        else:
                            _vrows.append((_mln, _mcolr, lx0 + _mpw, _eidx))
                _chat_wrap["key"] = _wrap_key
                _chat_wrap["rows"] = _vrows
            _vrows = _chat_wrap["rows"]
            total_v = len(_vrows)
            _is_general = msg_screen not in ("meshcore", "mesh")
            if _is_general:
                # #general entry-cursor model: None = live tail (pin to the
                # bottom); a selection pins the view so the chosen entry stays on
                # screen and a NEW incoming message does not move the highlight
                # (the entry keeps its index; we only clamp if the log cap drops
                # old entries). mesh/meshcore keep the plain line-scroll below.
                if msg_sel is not None and total_v and len(bk.wd_log):
                    if msg_sel >= len(bk.wd_log):
                        msg_sel = len(bk.wd_log) - 1
                    _selrows = [ri for ri, rr in enumerate(_vrows) if rr[3] == msg_sel]
                    if _selrows:
                        _r0, _r1 = _selrows[0], _selrows[-1]
                        if _r1 >= total_v - msg_scroll:                 # below window -> scroll down
                            msg_scroll = total_v - (_r1 + 1)
                        if _r0 < (total_v - msg_scroll) - maxlines:     # above window -> scroll up
                            msg_scroll = total_v - maxlines - _r0
                    msg_scroll = max(0, min(msg_scroll, max(0, total_v - maxlines)))
                else:
                    msg_sel = None
                    msg_scroll = 0                                      # live tail
            else:
                # Clamp scroll so UP can't page past the top; DOWN still catches up to bottom.
                msg_scroll = min(msg_scroll, max(0, total_v - maxlines))
            end = max(0, total_v - msg_scroll)
            start = max(0, end - maxlines)
            if total_v == 0:
                text(mono, "no messages yet - type below and press ENTER", lx0, ltop + 6, 18, GHOST)
            for i, (_rtxt, _rcol, _rx, _reidx) in enumerate(_vrows[start:end]):
                ry = ltop + i * lh
                if _is_general and msg_sel is not None and _reidx == msg_sel:
                    draw_rectangle(lx0 - 6, ry - 2, _logr + 12, lh, C(53, 230, 255, 44))
                text(mono, _rtxt, _rx, ry, 18, _rcol)
            if msg_scroll > 0:
                text(mono, "SCROLL +%d (DOWN to catch up)" % msg_scroll, W - 320, ltop, 14, WARN)
            # input bar (raised by a quote strip when a #general reply is armed)
            _reply_active = _is_general and msg_reply_entry is not None
            iby = H - 52 - (22 if _reply_active else 0)
            draw_rectangle(0, iby, W, H - iby, C(7, 11, 17, 255)); draw_line(0, iby, W, iby, EDGE)
            if _reply_active:
                _rpe = msg_reply_entry
                _rpq = _flat(_wd_body(_rpe))
                _rpq = _rpq[:40] + ("…" if len(_rpq) > 40 else "")
                _rpbar = "↪ re: %s: %s" % (_wd_author(_rpe) or "?", _rpq)
                text(mono, _disp(_rpbar), 24, iby + 3, 15, DIM)
                draw_line(0, iby + 22, W, iby + 22, EDGE)
                _iby = iby + 22            # the compose line sits below the quote strip
            else:
                _iby = iby
            prompt = "> "
            _ix = 24 + tw(monoB, prompt, 20)
            cc = "%d/120" % len(msg_buf)
            _ccw = tw(mono, cc, 14)
            cur = msg_buf + ("_" if int(t * 2) % 2 == 0 else " ")
            # Scroll the visible text so the tail + cursor always stay on screen and
            # never run under the char counter (the buffer can reach 120 chars).
            _avail = (W - 20 - _ccw - 16) - _ix
            while len(cur) > 1 and tw(mono, cur, 20) > _avail:
                cur = cur[1:]
            text(monoB, prompt, 24, _iby + 15, 20, tcolr)
            text(mono, cur, _ix, _iby + 15, 20, HI)
            text(mono, cc, W - 20 - _ccw, _iby + 6, 14, DIM)
            _mc_live = (msg_screen == "meshcore"
                        or (msg_screen == "mesh" and bk.mesh_stack() == "meshcore"))
            _adv = ("   [^A] advert  [^O] auto:%s" % ("ON" if bk.mc_auto_advert() else "OFF")) if _mc_live else ""
            if msg_screen == "mesh":
                hint2 = "[TAB] nodes   [<>] band   [^T] stack%s   [^R] reconfig   [ENTER] send   [ESC] close" % _adv
            elif msg_screen == "meshcore":
                hint2 = "[TAB] nodes%s   [^R] reconfig   [ENTER] send   [ESC] close" % _adv
            elif msg_reply_entry is not None:
                hint2 = "[ENTER] send reply   [^N] @nick   [ESC] cancel reply"
            elif msg_sel is not None:
                hint2 = "[UP/DOWN] select   [^N] @nick   [ENTER] reply   [ESC] deselect"
            else:
                hint2 = "[UP/DOWN] select   [ENTER] send   [ESC] close"
            text(mono, hint2, W - 20 - tw(mono, hint2, 15), _iby + 32, 15, TEAL)
            # nodes side panel ([TAB]) — active stack's nodes (MeshCore or Meshtastic)
            if msg_screen in ("meshcore", "mesh") and mc_contacts_panel:
                _mtk = (msg_screen == "mesh" and bk.mesh_stack() == "meshtastic")
                if _mtk:
                    contacts = [{"name": n.get("name", "?"), "type": 0,
                                 "rssi": n.get("rssi", 0), "snr": n.get("snr", 0)}
                                for n in bk.mt_contacts()]
                    _pcol = C(45, 220, 130); _ptitle = "MESHTASTIC NODES"
                else:
                    contacts = bk.mc_contacts(); _pcol = PURPLE; _ptitle = "CONTACTS"
                cpw = 360; cpx = W - cpw; cpt = 44; cph = H - 52 - cpt
                draw_rectangle(cpx, cpt, cpw, cph, C(7, 11, 18, 255)); draw_line(cpx, cpt, cpx, cpt + cph, _pcol)
                text(monoB, "%s (%d)" % (_ptitle, len(contacts)), cpx + 14, cpt + 10, 17, _pcol)
                draw_line(cpx + 10, cpt + 34, cpx + cpw - 10, cpt + 34, EDGE)
                TICO = {0: "C", 1: "C", 2: "R", 3: "M", 4: "S"}
                if not contacts:
                    text(mono, "no nodes seen yet", cpx + 14, cpt + 46, 15, DIM)
                for i, nd in enumerate(contacts[:16]):
                    ry = cpt + 44 + i * 30
                    try: ico = TICO.get(int(nd.get("type", 0)), "?")
                    except (ValueError, TypeError): ico = "?"
                    draw_rectangle(cpx + 12, ry, 20, 20, C(_pcol.r, _pcol.g, _pcol.b, 60))
                    text(monoB, ico, cpx + 18, ry + 2, 16, _pcol)
                    text(monoB, str(nd.get("name", "?"))[:18], cpx + 40, ry, 16, HI)
                    rssi = nd.get("rssi", 0); snr = nd.get("snr", 0)
                    text(mono, "%sdBm  snr%s" % (rssi, snr), cpx + 40, ry + 16, 12, DIM)

        # Evil Twin / Portal pickers
        if et_screen == "net":
            enets = bk.networks()
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 180))
            pw, ph = 760, 456; px0 = (W - pw) // 2; py0 = (H - ph) // 2
            cyber_panel(px0, py0, pw, ph, DANGER)
            gtext(dispB, "EVIL TWIN  //  SELECT TARGET(S)", px0 + 28, py0 + 20, 26, HI, 1)
            text(mono, "%d networks  -  first selected = cloned SSID" % len(enets), px0 + 28, py0 + 54, 15, DIM)
            ly = py0 + 86; vis = enets[:11]
            for i, n in enumerate(vis):
                rowy = ly + i * 30; on = i == et_sel; chk = i in et_selected
                if on:
                    draw_rectangle(px0 + 20, rowy - 3, pw - 40, 28, C(DANGER.r, DANGER.g, DANGER.b, 40))
                    draw_rectangle(px0 + 20, rowy - 3, 3, 28, DANGER)
                bx = px0 + 30
                draw_rectangle_lines_ex(Rectangle(bx, rowy, 18, 18), 1, SUCCESS if chk else DIM)
                if chk: draw_rectangle(bx + 4, rowy + 4, 10, 10, SUCCESS)
                try: rssi = int(str(n.rssi).replace("dBm", "").strip())
                except (ValueError, AttributeError): rssi = -99
                nm = (n.ssid or "<hidden>")[:26]
                text(monoB, nm, bx + 30, rowy, 18, HI if on else TXT)
                meta = "%s  %sdBm  ch%s" % ((n.auth or "open")[:10], n.rssi or "?", n.channel or "?")
                text(mono, meta, px0 + pw - 30 - tw(mono, meta, 15), rowy + 1, 15, DIM)
            if not vis:
                text(mono, "no networks - ESC and run a WiFi scan first", px0 + 30, ly, 16, WARN)
            text(mono, "[UP/DOWN] move   [SPACE] toggle   [ENTER] portal   [ESC] cancel",
                 px0 + 28, py0 + ph - 28, 14, GHOST)
        elif et_screen == "portal":
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 180))
            pw, ph = 620, 320; px0 = (W - pw) // 2; py0 = (H - ph) // 2
            cyber_panel(px0, py0, pw, ph, DANGER)
            ttl = "EVIL TWIN  //  PORTAL" if et_mode == "twin" else "EVIL PORTAL  //  TEMPLATE"
            gtext(dispB, ttl, px0 + 28, py0 + 20, 26, HI, 1)
            ly = py0 + 72
            for i, (pn, ph_html) in enumerate(portal_list[:7]):
                rowy = ly + i * 32; on = i == portal_sel
                if on:
                    draw_rectangle(px0 + 20, rowy - 4, pw - 40, 30, C(DANGER.r, DANGER.g, DANGER.b, 40))
                    draw_rectangle(px0 + 20, rowy - 4, 3, 30, DANGER)
                tagc = TEAL if ph_html is None else MAGENTA
                text(monoB, "o", px0 + 32, rowy, 18, tagc)
                text(mono, clip_px(mono, pn, 19, px0 + pw - 20 - (px0 + 54)), px0 + 54, rowy + 1, 19, HI if on else TXT)
            text(mono, "[UP/DOWN] move   [ENTER] launch   [ESC] back",
                 px0 + 28, py0 + ph - 28, 14, GHOST)

        # MeshCore radio toast (incoming mesh message) — not while the chat window is
        # open (you already see the message in the thread, the toast would be redundant)
        _toast = bk.mc_bubble_active()
        if _toast:
            _toast = _disp(_toast)          # incoming mesh text -> one safe line
        if _toast and not msg_screen:
            tw0 = int(min(560, tw(mono, _toast, 18) + 120)); tx0 = (W - tw0) // 2; ty0 = by0 + 20
            draw_rectangle(tx0, ty0, tw0, 56, C(10, 16, 24, 245))
            draw_rectangle_lines_ex(Rectangle(tx0, ty0, tw0, 56), 2, PURPLE)
            blinkr = int(t * 4) % 2 == 0
            draw_circle(tx0 + tw0 - 22, ty0 + 20, 5, PURPLE if blinkr else C(40, 20, 50, 255))
            draw_ring(Vector2(tx0 + tw0 - 22, ty0 + 20), 8, 9, -50, 50, 12, C(178, 59, 214, 140 if blinkr else 40))
            text(monoB, "MESHCORE", tx0 + 16, ty0 + 8, 15, PURPLE)
            text(mono, clip_px(mono, _toast, 18, tw0 - 32), tx0 + 16, ty0 + 30, 18, HI)

        # QUIT modal — module-aware (GPS/LoRa/SDR); USB stays powered for the XIAO
        if confirm_quit:
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 205))
            _busy = bk.flash_busy()
            _mods = quit_modules if not _busy else []
            _qnote = "" if _busy else bk.monitor_quit_note()   # a running multi-card test
            # vertical rhythm scales with the Text size setting: box height and every
            # row offset derive from line_h(), so nothing overlaps or spills at LARGE / XL.
            bw = 600          # wide enough for the "ACTIVE MODULES" line at XL
            _ph = line_h(30, 16)                                   # title band
            _rows_h = (line_h(17) + line_h(15) if _mods else line_h(16))   # status line(s)
            _rows_h += line_h(15) if _qnote else 0                 # the multi-card note
            _btn_h = line_h(26, 12) if (_busy or not (_mods or quit_can_restore)) else line_h(22, 12)
            _rst_h = line_h(20, 10) if (quit_can_restore and not _busy and (_mods or quit_can_restore)) else 0
            _foot_h = line_h(13, 10) if (not _busy and (_mods or quit_can_restore)) else 0
            bhh = 20 + _ph + _rows_h + _btn_h + _rst_h + _foot_h + 16
            bx = (W - bw) // 2; byv = (H - bhh) // 2
            cyber_panel(bx, byv, bw, bhh, MAGENTA)
            gtext(dispB, "QUIT WatchDogsGo?", bx + 32, byv + 20, 30, HI, 1)
            _cy = byv + 20 + _ph
            if _busy:
                text(mono, "FLASH IN PROGRESS - cannot quit, wait for it to finish",
                     bx + 32, _cy, 16, DANGER)
                _cy += line_h(16)
                gtext(dispB, "[N] NO", bx + bw - 32 - tw(dispB, "[N] NO", 26, 1), _cy, 26, TEAL, 1)
            elif _mods or quit_can_restore:
                # Show R whenever a pre-launch restore is possible, even with no active
                # modules (the R key already works in that case — don't hide it).
                if _mods:
                    text(mono, "ACTIVE MODULES:  " + "   ".join(_mods), bx + 32, _cy, 17, WARN)
                    _cy += line_h(17)
                    text(mono, "Power them down before leaving?", bx + 32, _cy, 15, DIM)
                    _cy += line_h(15)
                else:
                    text(mono, "no active modules   -   loot stays on the SD card",
                         bx + 32, _cy, 16, DIM)
                    _cy += line_h(16)
                if _qnote:
                    text(mono, _qnote, bx + 32, _cy, 15, WARN)
                    _cy += line_h(15)
                if _mods:
                    gtext(dispB, "[Y] OFF & QUIT", bx + 32, _cy, 22, MAGENTA, 1)
                    gtext(dispB, "[L] LEAVE ON", bx + 48 + tw(dispB, "[Y] OFF & QUIT", 22, 1), _cy, 22, TEAL, 1)
                else:
                    gtext(dispB, "[Y] QUIT", bx + 32, _cy, 22, MAGENTA, 1)
                _cy += _btn_h
                if quit_can_restore:
                    gtext(dispB, "[R] RESTORE PRE-LAUNCH", bx + 32, _cy, 20, ICE, 1)
                    _cy += _rst_h
                text(mono, "[N] cancel   -   loot stays on the SD card", bx + 32, _cy, 13, GHOST)
            else:
                text(mono, "no active modules   -   loot stays on the SD card",
                     bx + 32, _cy, 16, DIM)
                _cy += line_h(16)
                if _qnote:
                    text(mono, _qnote, bx + 32, _cy, 15, WARN)
                    _cy += line_h(15)
                gtext(dispB, "[Y] YES", bx + 32, _cy, 26, MAGENTA, 1)
                gtext(dispB, "[N] NO", bx + bw - 32 - tw(dispB, "[N] NO", 26, 1), _cy, 26, TEAL, 1)

        # MULTI-CARD MONITOR confirm modal (Y/N) — start / switch / load driver / forget preferred
        if mon_confirm is not None:
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 205))
            # All four variants build a title + a list of body lines (text, size, colour,
            # font) and share one scaled vertical layout so nothing overlaps at LARGE/XL.
            if mon_confirm[0] == "start":
                bw = 660; _pcol = TEAL; _ptitle = "START MONITOR TEST?"; _ptsz = 28
                _pn = mon_confirm[1] or ("", "")        # (refuse_why, warn_line) from the power gate
                _nstart = sum(1 for c in mon_cards      # only picks still pickable right now
                              if (c["phy"], c.get("mac", "")) in mon_pick and bk.monitor_pick_check(c)[0])
                _pbody = [("Put %d card(s) into monitor mode and hop channels?" % _nstart, 16, WARN, mono),
                          (("Only AP observations go to wardrive (no raw frames); nothing is sent."
                            if bk.monitor_rx_wanted() else "Nothing is captured or sent."), 15, DIM, mono),
                          ("Your internet card is never touched.", 15, DIM, mono)]
                if _pn[0]:
                    _pbody.append((_pn[0], 15, DANGER, monoB))
                elif _pn[1]:
                    _pbody.append((_pn[1], 15, WARN, monoB))
            elif mon_confirm[0] == "switch":
                bw = 720; _pcol = ICE; _ptitle = "SWITCH CARDS?"; _ptsz = 28
                _pn = mon_confirm[1] or ("", "")
                _oldset = mon_confirm[2] if len(mon_confirm) > 2 else []
                _newset = mon_confirm[3] if len(mon_confirm) > 3 else []
                _swl = "%s  ->  %s" % (", ".join(_oldset) or "-", ", ".join(_newset) or "-")
                _pbody = [(_swl, 17, WARN, monoB),
                          ("Receiving pauses a few seconds; the wardrive session continues.", 15, DIM, mono)]
                if _pn[0]:
                    _pbody.append((_pn[0], 15, DANGER, monoB))
                elif _pn[1]:
                    _pbody.append((_pn[1], 15, WARN, monoB))
            elif mon_confirm[0] == "clearpref":
                bw = 640; _pcol = WARN; _ptitle = "FORGET PREFERRED CARD?"; _ptsz = 26
                _prefm = bk.monitor_preferred(mon_cards).get("model") or ""
                _pbody = [("Forget the preferred host card%s?" % (" (" + _prefm + ")" if _prefm else ""), 16, WARN, mono),
                          ("The host Wi-Fi scan goes back to its default choice.", 15, DIM, mono)]
            else:
                bw = 640; _pcol = WARN; _ptitle = "LOAD CARD DRIVER?"; _ptsz = 28
                _dvm = mon_confirm[2] if len(mon_confirm) > 2 else ("this card", "")
                _pbody = [("Load the in-kernel driver %s for this %s until the next reboot?"
                           % (_dvm[1] or "module", _dvm[0] or "card"), 16, WARN, mono),
                          ("No system file is changed.", 15, DIM, mono)]
            bhh = 24 + line_h(_ptsz, 14) + sum(line_h(_s) for _, _s, _, _ in _pbody) + line_h(26, 14) + 12
            bx = (W - bw) // 2; byv = (H - bhh) // 2
            cyber_panel(bx, byv, bw, bhh, _pcol)
            gtext(dispB, clip_px(dispB, _ptitle, _ptsz, bw - 64, 1), bx + 32, byv + 24, _ptsz, HI, 1)
            _cy = byv + 24 + line_h(_ptsz, 14)
            for _bt, _bs, _bc, _bf in _pbody:
                text(_bf, clip_px(_bf, _bt, _bs, bw - 64), bx + 32, _cy, _bs, _bc)
                _cy += line_h(_bs)
            gtext(dispB, "[Y] YES", bx + 32, _cy, 26, SUCCESS, 1)
            gtext(dispB, "[N] NO", bx + bw - 150, _cy, 26, TEAL, 1)

        # RESTORE-DATA confirm modal (Y/N)
        if confirm_restore:
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 205))
            # vertical rhythm scales with Text size so nothing overlaps at LARGE / XL
            bw = 560
            bhh = 26 + line_h(30, 14) + line_h(15) * 2 + line_h(26, 12) + 20
            bx = (W - bw) // 2; byv = (H - bhh) // 2
            cyber_panel(bx, byv, bw, bhh, DANGER)
            gtext(dispB, "RESTORE DATA?", bx + 32, byv + 26, 30, HI, 1)
            _cy = byv + 26 + line_h(30, 14)
            text(mono, "Replaces loot/XP/badges/chat with the newest backup.", bx + 32, _cy, 15, WARN); _cy += line_h(15)
            text(mono, "Current data is kept at loot.pre-restore. App restarts.", bx + 32, _cy, 15, DIM); _cy += line_h(15)
            gtext(dispB, "[Y] YES", bx + 32, _cy, 26, DANGER, 1)
            gtext(dispB, "[N] NO", bx + bw - 150, _cy, 26, TEAL, 1)

        # DELETE-SESSION confirm modal (Y/N) — permanent, so it spells out cost
        if confirm_del is not None:
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 205))
            bw = 620
            bhh = 24 + line_h(30, 12) + line_h(16) + line_h(14) * 2 + line_h(15) + line_h(26, 12) + 16
            bx = (W - bw) // 2; byv = (H - bhh) // 2
            cyber_panel(bx, byv, bw, bhh, DANGER)
            gtext(dispB, "DELETE SESSION?", bx + 32, byv + 24, 30, HI, 1)
            _cy = byv + 24 + line_h(30, 12)
            text(mono, clip_px(mono, confirm_del, 16, bw - 64), bx + 32, _cy, 16, WARN); _cy += line_h(16)
            if _del_size_name != confirm_del:     # measure the dir ONCE, not every frame
                _del_size_name = confirm_del
                _del_size_val = bk.session_size(confirm_del)
            _sz = _del_size_val
            _szt = ("%.1f MB" % (_sz / 1048576.0)) if _sz >= 1048576 else ("%d KB" % (_sz // 1024))
            _cnt = ""
            for _s in (bk.sessions() or []):
                if _s.get("name") == confirm_del:
                    _c = _s.get("counts", {})
                    _cnt = "  %d wifi / %d bt / %d hs / %d mesh / %d adsb" % (
                        _c.get("wifi", 0), _c.get("bt", 0), _c.get("hs", 0),
                        _c.get("mc", 0), _c.get("adsb", 0))
                    break
            text(mono, clip_px(mono, "%s%s" % (_szt, _cnt), 14, bw - 64), bx + 32, _cy, 14, DIM); _cy += line_h(14)
            if bk.session_uploaded(confirm_del):
                # The portal only receives wardrive/ADS-B/mesh ROWS. PCAPs and other
                # local files are NOT uploaded, so don't claim a full copy exists.
                text(mono, "synced rows are on WDGWars - PCAPs/local files are NOT", bx + 32, _cy, 14, WARN)
            else:
                text(mono, "NOT uploaded - this is the only copy", bx + 32, _cy, 14, DANGER)
            _cy += line_h(14)
            text(mono, "Permanent. Deletes ALL local files; cannot be recovered.", bx + 32, _cy, 15, WARN); _cy += line_h(15)
            gtext(dispB, "[Y] DELETE", bx + 32, _cy, 26, DANGER, 1)
            gtext(dispB, "[N] KEEP", bx + bw - 176, _cy, 26, TEAL, 1)

        # addon hardware-dependency prompt (module OFF -> enable?)
        if dep_prompt:
            _dp_kind, _dp_lbl, _dp_addon = dep_prompt[1], dep_prompt[2], dep_prompt[3]
            draw_rectangle(0, 0, W, H, C(3, 5, 9, 205))
            dbw = 640
            dbh = 24 + line_h(26, 14) + line_h(16) + line_h(15) + line_h(24, 12) + 16
            dbx = (W - dbw) // 2; dby = (H - dbh) // 2
            cyber_panel(dbx, dby, dbw, dbh, WARN)
            gtext(dispB, clip_px(dispB, "%s NEEDS %s" % (_dp_addon.upper(), _dp_lbl.upper()), 26, dbw - 64, 1),
                  dbx + 32, dby + 24, 26, HI, 1)
            _cy = dby + 24 + line_h(26, 14)
            text(mono, "The %s module is currently OFF." % _dp_lbl, dbx + 32, _cy, 16, WARN); _cy += line_h(16)
            text(mono, "Enable %s and open %s?" % (_dp_lbl, _dp_addon), dbx + 32, _cy, 15, DIM); _cy += line_h(15)
            gtext(dispB, "[Y] ENABLE", dbx + 32, _cy, 24, SUCCESS, 1)
            gtext(dispB, "[N] CANCEL", dbx + dbw - 196, _cy, 24, TEAL, 1)

        end_texture_mode()

        # ---------- composite: texture + glitch + scanlines + vignette ----------
        _scaled = frame_begin()
        clear_background(BLACK)
        src = Rectangle(0, 0, float(W), float(-H))
        draw_texture_rec(target.texture, src, Vector2(0, 0), WHITE)
        if not field:
            if t >= next_glitch:
                glitch_until = t + 0.12
                next_glitch = t + random.uniform(2.5, 5.5)
            if t < glitch_until:
                begin_blend_mode(BLEND_ADDITIVE)
                for _ in range(random.randint(2, 4)):
                    yb = random.randint(by0, by1 - 24); hb = random.randint(6, 26)
                    dxb = random.randint(-34, 34)
                    tnt = random.choice([C(0, 255, 255, 150), C(255, 0, 160, 150)])
                    begin_scissor_mode(0, yb, W, hb)
                    draw_texture_rec(target.texture, src, Vector2(dxb, 0), tnt)
                    end_scissor_mode()
                end_blend_mode()
            for y in range(0, H, 3): draw_line(0, y, W, y, C(0, 0, 0, 38))
            draw_rectangle_gradient_v(0, 0, W, 72, C(0, 0, 0, 120), C(0, 0, 0, 0))
            draw_rectangle_gradient_v(0, H - 72, W, 72, C(0, 0, 0, 0), C(0, 0, 0, 120))
            draw_rectangle_gradient_h(0, 0, 84, H, C(0, 0, 0, 110), C(0, 0, 0, 0))
            draw_rectangle_gradient_h(W - 84, 0, 84, H, C(0, 0, 0, 0), C(0, 0, 0, 110))

        # full-screen 433 Hunter / Capture panel: drawn LAST so it sits on top of
        # all map HUD (no overlap). Suppressed while a menu/overlay screen is up.
        if hunt_full and bk.sdr_on() and not field and not (
                menu_open or loot_screen or data_screen or msg_screen or comp_screen
                or flash_screen or wl_screen or cluster_screen or scan_modal
                or prox_screen or mc_region_screen or mesh_screen or et_screen
                or confirming or pair_screen or radio_screen or mon_screen or cluster_drill
                or uvk5_screen):
            _hm = bk.sdr_mode().lower()
            if "keyhunt" in _hm:
                _draw_hunt_panel(True)
            elif "grab433" in _hm:
                _draw_grab_panel(True)
        _draw_air_pops(air_pop_live, t)
        frame_end(_scaled)
        if (active_extra is not None or hack_prog > 0 or shot
                or typing or menu_open or comp_screen or uvk5_screen     # keys typed fast
                or (_wmp_m is not None and not field and (_wmp_m.pending or _wmp_m.ready))):
            _pace_fps = 60                           # an extra draws its own scene; map blocks load per frame
        elif (scanning or map_view == 1 or (_adsb_live and not field)
                or cluster_screen or prox_screen or hunt_full):
            _pace_fps = PACE_MOTION
        else:
            _pace_fps = PACE_IDLE
        pace_wait(_pace_st, _pace_fps)

        frame += 1
        if shot and frame > 110:
            take_screenshot(shot); break

    if _wmp_state["map"] is not None:
        try:
            _wmp_state["map"].close()
        except Exception:
            pass
    bk.close(modules=quit_mode)     # 'off' | 'leave' | 'restore' per the quit prompt
    close_window()


if __name__ == "__main__":
    main()
