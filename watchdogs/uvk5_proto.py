"""WDGWARS UV-K5 serial transport for WatchDogsGo NG — RX-only, no hardware deps.

Pure framing / parsing for the Quansheng UV-K5 running WDGWARS firmware (see the
firmware PROTOCOL.md, v0.7.1, unchanged since 0.4.1). No pyserial/pyray imports,
so it unit-tests anywhere. Framing / obfuscation reuse the firmware's own
reference client tools/k5host.py (XOR key published in PROTOCOL.md — nothing
secret here).

RX-ONLY: the only frames built are hello / stream / tune / sweep / aprs on-off.
None transmits; the firmware physically cannot TX over the cable.
"""
from __future__ import annotations

import binascii
import struct
from typing import Optional, Tuple

XOR = bytes.fromhex("166c14e62e910d402135d5401303e980")

CMD_HELLO = 0x0514
CMD_HELLO_REPLY = 0x0515       # stock reply = request + 1
CMD_STREAM = 0x0701
CMD_TUNE = 0x0702
CMD_SWEEP = 0x0704
CMD_APRS = 0x0703

M_RSSI = 1
M_SQL = 2
M_STATE = 8

MOD = {"fm": 0, "am": 1, "usb": 2}
BW = {"wide": 0, "narrow": 1}


def obf(data: bytes) -> bytes:
    return bytes(b ^ XOR[i % 16] for i, b in enumerate(data))


def frame(command: int, data: bytes) -> bytes:
    payload = struct.pack("<HH", command, len(data)) + data
    crc = struct.pack("<H", binascii.crc_hqx(payload, 0))
    return b"\xab\xcd" + struct.pack("<H", len(payload)) + obf(payload + crc) + b"\xdc\xba"


def deframe(buf: bytes):
    """First complete stock reply in buf -> (command, data, rest) or None.

    `size` is the payload length WITHOUT the CRC (per PROTOCOL.md). The firmware
    does NOT put a valid CRC on its replies (hello deobfuscates to a 0xffff
    placeholder) and the reference client never checks it, so we validate by
    frame structure (AB CD / size / DC BA) and the command id instead, not by a
    reply CRC. Returns None on a malformed or incomplete frame.
    """
    i = buf.find(b"\xab\xcd")
    if i < 0 or len(buf) < i + 4:
        return None
    size = struct.unpack("<H", buf[i + 2:i + 4])[0]
    if size < 4 or size > 512:                 # 4-byte header minimum; sanity cap
        return None
    end = i + 4 + size + 2                      # payload + CRC (obf), then DC BA
    if len(buf) < end + 2:
        return None
    if buf[end:end + 2] != b"\xdc\xba":         # trailer must line up
        return None
    body = obf(buf[i + 4:i + 4 + size])         # payload only (CRC is a placeholder)
    command, dsize = struct.unpack("<HH", body[:4])
    dsize = max(0, min(dsize, len(body) - 4))   # never trust the frame's own length
    return command, body[4:4 + dsize], buf[end + 2:]


def hello_version(buf: bytes) -> Optional[str]:
    """Version from a hello reply, or None. Requires a well-formed 0x0515 frame
    whose version field starts with 'WDGWARS' — a bare string in garbage fails.
    e.g. 'WDGWARS 0.7.1A'."""
    try:
        got = deframe(buf)
    except ValueError:
        return None
    if not got:
        return None
    command, data, _rest = got
    if command != CMD_HELLO_REPLY:
        return None
    text = data[:16].split(b"\x00")[0].decode("ascii", "replace")
    return text if text.startswith("WDGWARS") else None


def image_variant(version: str) -> str:
    """Trailing image letter of the version, e.g. 'A' (APRS), 'F' (FM), or any
    other single letter the firmware reports (e.g. 'S'). '' if none."""
    v = version.strip()
    return v[-1] if v and v[-1].isalpha() else ""


def image_has_aprs(version: str) -> bool:
    """APRS (0x0703) is documented only for 'A' images; other variants may or
    may not answer — the caller should probe and trust the radio's reply."""
    return image_variant(version) == "A"


def units(mhz_val: float) -> int:
    return int(round(float(mhz_val) * 100000))


def mhz(wire: int) -> float:
    return wire / 100000.0


# RX-only frame builders ---------------------------------------------------

def f_hello(ts: int) -> bytes:
    return frame(CMD_HELLO, struct.pack("<I", ts & 0xFFFFFFFF))


def f_stream(mask: int, period_ms: int) -> bytes:
    return frame(CMD_STREAM, struct.pack("<BH", mask & 0xFF, period_ms & 0xFFFF))


def f_stream_off() -> bytes:
    return f_stream(0, 0)


def f_tune(freq_mhz: float, mod: str = "fm", bw: str = "narrow") -> bytes:
    return frame(CMD_TUNE, struct.pack("<IBB", units(freq_mhz), MOD[mod], BW[bw]))


def f_sweep(start_mhz: float, step_mhz: float, points: int = 64,
            mod: str = "fm", bw: str = "narrow") -> bytes:
    return frame(CMD_SWEEP, struct.pack("<IIBBB", units(start_mhz), units(step_mhz),
                                        max(1, min(64, points)), MOD[mod], BW[bw]))


def f_aprs(on: bool) -> bytes:
    return frame(CMD_APRS, b"\x01" if on else b"\x00")


# K5 ASCII line parsing ----------------------------------------------------

def take_k5_lines(buf: bytes) -> Tuple[list, bytes]:
    """Scan buf for complete 'K5,...\\n' lines. Returns (rows, leftover) where
    each row is the field list (split on ',') and leftover keeps the unfinished
    tail for the next read."""
    rows = []
    while b"\n" in buf:
        raw, buf = buf.split(b"\n", 1)
        j = raw.find(b"K5,")
        if j < 0:
            continue
        rows.append(raw[j:].decode("ascii", "replace").strip().split(","))
    return rows, buf


def parse_sweep(fields) -> list:
    """K5,SWEEP,<start>,<step>,<points>,<hex> -> [(freq_mhz, dbm|None), ...].

    `points` is clamped to the request cap (64) and the hex field must actually
    carry two chars per point, so a crafted reply with a huge count or a short
    body cannot spin the loop or over-read."""
    start, step, points, hexs = int(fields[2]), int(fields[3]), int(fields[4]), fields[5]
    points = max(0, min(64, points))
    out = []
    for n in range(points):
        seg = hexs[2 * n:2 * n + 2]
        if len(seg) < 2:
            break
        v = int(seg, 16)
        out.append((mhz(start + n * step), None if v == 0 else v - 160))
    return out
