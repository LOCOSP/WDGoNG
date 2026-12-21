"""Pure APRS TNC2 decoder for WatchDogsGo NG — no UART, no pyray imports.

Input is the text of one APRS line (the part after 'K5,APRS,'). Output is an
AprsReport: a position report, a non-position packet, a deferred format, or an
error. The NG manager builds the persistent station store (timestamps, aging)
on top of this.

Correctness rules follow Astra's v1 contract + APRS101:
- never strip() the info field (spaces are significant);
- station key = source upper-cased with SSID; '?' in source = lossy firmware
  substitution, counted but not merged to a persistent station;
- Mic-E position is DEFERRED in v1: the firmware's AX.25->TNC2 formatter maps
  non-printable bytes to '.', so a Mic-E point decoded from the text could be
  plausibly wrong. We mark kind='mic-e' and leave the position empty.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class AprsReport:
    source: str                      # e.g. 'SP6DMB-7' (sanitized, SSID kept)
    dest: str = ""
    path: str = ""
    info_type: str = ""              # first byte of info, '' if none
    kind: str = "none"               # none|uncompressed|compressed|mic-e|status|message
    lat: Optional[float] = None
    lon: Optional[float] = None
    symbol: str = ""                 # table char + code char, e.g. '/>' (car)
    course: Optional[int] = None     # degrees 1..360
    speed_kn: Optional[float] = None
    comment: str = ""
    approximate: bool = False        # position ambiguity (spaces) -> list only, no map point
    lossy_source: bool = False       # '?' in source callsign
    error: str = ""

    @property
    def has_position(self) -> bool:
        return self.lat is not None and self.lon is not None and not self.approximate


def _san_call(s: str) -> str:
    return "".join(c if (c.isalnum() or c in "-/") else "?" for c in s)


def decode(line: str) -> Optional[AprsReport]:
    """Decode one 'SRC>DEST,path:info' TNC2 line. Never raises."""
    if ">" not in line or ":" not in line:
        return None
    head, info = line.split(":", 1)      # first ':' only; later colons are info
    src, rest = head.split(">", 1)
    parts = rest.split(",", 1)
    dest = parts[0]
    path = parts[1] if len(parts) > 1 else ""
    san = _san_call(src.strip())
    rep = AprsReport(source=san.upper(), dest=dest, path=path,
                     lossy_source=("?" in san))
    if not info:
        return rep
    rep.info_type = info[0]
    try:
        t = info[0]
        if t in "!=":
            _position(rep, info[1:])
        elif t in "/@":
            _position(rep, info[8:])          # 1 type char + 7 time chars
        elif t in "`'":                        # Mic-E: deferred in v1
            rep.kind = "mic-e"
        elif t == ">":
            rep.kind, rep.comment = "status", info[1:]
        elif t == ":":
            rep.kind, rep.comment = "message", info[1:]
    except (ValueError, IndexError):
        rep.error = "parse"
    return rep


def _position(rep: AprsReport, body: str) -> None:
    if not body:
        return
    c0 = body[0]
    # Uncompressed latitude begins with a digit or a space (ambiguity). A
    # compressed report begins with the symbol-table id, which is '/', '\', or
    # an overlay a..j/A..Z — never a literal digit.
    if c0.isdigit() or c0 == " ":
        _uncompressed(rep, body)
    else:
        _compressed(rep, body)


def _uncompressed(rep: AprsReport, body: str) -> None:
    lat_s = body[0:8]        # DDMM.mmN
    tbl = body[8]
    lon_s = body[9:18]       # DDDMM.mmW
    code = body[18] if len(body) > 18 else ""
    rep.kind = "uncompressed"
    rep.symbol = tbl + code
    # position ambiguity: spaces replace least-significant digits -> list only
    if " " in lat_s[:7] or " " in lon_s[:8]:
        rep.approximate = True
    else:
        lat = int(lat_s[0:2]) + float(lat_s[2:7]) / 60.0
        if lat_s[7] in "Ss":
            lat = -lat
        lon = int(lon_s[0:3]) + float(lon_s[3:8]) / 60.0
        if lon_s[8] in "Ww":
            lon = -lon
        if abs(lat) <= 90 and abs(lon) <= 180:
            rep.lat, rep.lon = lat, lon
        else:
            rep.approximate = True
    rest = body[19:]
    _course_speed_ext(rep, rest)


def _course_speed_ext(rep: AprsReport, rest: str) -> None:
    # 'ccc/sss' right after the symbol: course 001..360 deg, speed in knots.
    # '000/000', '.../...' and spaced variants mean no data.
    if len(rest) >= 7 and rest[3] == "/":
        cse, spd = rest[0:3], rest[4:7]
        if cse.isdigit() and spd.isdigit():
            c, s = int(cse), int(spd)
            if not (c == 0 and s == 0):
                rep.course = c
                rep.speed_kn = float(s)
            rep.comment = rest[7:]
            return
    rep.comment = rest


def _b91(ch: str) -> int:
    return ord(ch) - 33


def _compressed(rep: AprsReport, body: str) -> None:
    if len(body) < 10:
        rep.error = "short-compressed"
        return
    tbl = body[0]
    y, x = body[1:5], body[5:9]
    code = body[9]
    cs = body[10:13]
    for ch in y + x:
        if not (0 <= _b91(ch) <= 90):
            rep.error = "bad-compressed"
            return
    yv = _b91(y[0]) * 753571 + _b91(y[1]) * 8281 + _b91(y[2]) * 91 + _b91(y[3])
    xv = _b91(x[0]) * 753571 + _b91(x[1]) * 8281 + _b91(x[2]) * 91 + _b91(x[3])
    lat = 90.0 - yv / 380926.0
    lon = -180.0 + xv / 190463.0
    rep.kind = "compressed"
    rep.symbol = tbl + code
    if abs(lat) <= 90 and abs(lon) <= 180:
        rep.lat, rep.lon = lat, lon
    else:
        rep.approximate = True
    # course/speed from the c,s,T triple
    if len(cs) >= 2 and cs[0] != " ":
        c, s = _b91(cs[0]), _b91(cs[1])
        t = _b91(cs[2]) if len(cs) >= 3 else 0
        if (t & 0x18) == 0x10:
            pass                       # altitude encoding -> deferred
        elif 0 <= c <= 89:
            rep.course = c * 4 if c > 0 else 360
            rep.speed_kn = (1.08 ** s) - 1.0
        # c == 90 ('{') => pre-calculated range, not course/speed
    rep.comment = body[13:]
