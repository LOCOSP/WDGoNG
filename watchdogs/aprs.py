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
    head, sep, info = line.partition(":")   # first ':' only; later colons are info
    if not sep or ">" not in head:          # a ':' that only appears inside info
        return None                         # (e.g. 'foo:>bar') is not a TNC2 header
    src, _gt, rest = head.partition(">")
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
    except (ValueError, IndexError, OverflowError):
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
        elif 0 <= c <= 89 and 0 <= s <= 89:   # valid base-91 range; a garbage
            rep.course = c * 4 if c > 0 else 360   # byte (e.g. U+FFFD -> 65500)
            rep.speed_kn = (1.08 ** s) - 1.0       # would overflow 1.08**s
        # c == 90 ('{') => pre-calculated range, not course/speed
    rep.comment = body[13:]


# ---------------------------------------------------------------------------
# Compose side: build an APRS TNC2 line for PREVIEW ONLY. Nothing here
# transmits - the companion is RX-only. A real send needs a TX-capable firmware
# command AND a valid callsign; these are pure string builders + validators so
# the compose form is ready for that day without ever keying the radio.
# ---------------------------------------------------------------------------

APRS_TOCALL = "APWDG"                  # our experimental destination (tocall)
_CALL_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
CONTENT_LIMIT = {"message": 67, "bulletin": 67, "status": 62}


def clean_callsign(s: str) -> str:
    """Upper-case; keep only A-Z, 0-9 and the SSID '-'. Does not validate."""
    return "".join(c for c in s.upper() if c in _CALL_CHARS or c == "-")


def valid_callsign(s: str) -> bool:
    """True for BASE or BASE-SSID: BASE is 1-6 of [A-Z0-9], SSID is 0..15."""
    s = s.upper()
    base, sep, ssid = s.partition("-")
    if sep:
        if not ssid.isdigit() or not (0 <= int(ssid) <= 15):
            return False
    return 1 <= len(base) <= 6 and all(c in _CALL_CHARS for c in base)


def sanitize_content(s: str, kind: str = "message") -> str:
    """Keep printable ASCII (0x20-0x7E); drop '|' and '~' (APRS-reserved) and,
    for a message, '{' (it starts the message number). Truncate to the limit."""
    bad = "|~" + ("{" if kind == "message" else "")
    out = "".join(c for c in s if 0x20 <= ord(c) <= 0x7E and c not in bad)
    return out[:CONTENT_LIMIT.get(kind, 67)]


def _addressee(kind: str, dest: str = "", bulletin: str = "0") -> str:
    """9-char addressee field, space-padded on the right (APRS101 ch.14)."""
    if kind == "bulletin":
        d = bulletin[:1] if bulletin[:1].isdigit() else "0"
        core = "BLN" + d
    else:
        core = clean_callsign(dest)
    return (core + "         ")[:9]


def build_frame(mycall: str, kind: str = "message", dest: str = "",
                bulletin: str = "0", text: str = "", msgno: str = "01") -> str:
    """The TNC2 line this draft WOULD send - PREVIEW ONLY, never transmitted.
      message:  MYCALL>APWDG::ADDR_____:text{NN   (addressee padded to 9)
      bulletin: MYCALL>APWDG::BLN0_____:text
      status:   MYCALL>APWDG:>text
    Empty mycall -> literal '[MYCALL]' so the UI can flag the missing sender."""
    src = clean_callsign(mycall) or "[MYCALL]"
    body = sanitize_content(text, kind)
    if kind == "status":
        info = ">" + body
    elif kind == "bulletin":
        info = ":" + _addressee("bulletin", bulletin=bulletin) + ":" + body
    else:                                          # message
        mn = "".join(c for c in msgno if c.isalnum())[:5] or "01"
        info = ":" + _addressee("message", dest=dest) + ":" + body + "{" + mn
    return "%s>%s:%s" % (src, APRS_TOCALL, info)


def frame_status(mycall: str, kind: str = "message", dest: str = "",
                 bulletin: str = "0", text: str = "") -> tuple:
    """(complete, reason) for the preview status line. Order = first problem."""
    if not clean_callsign(mycall):
        return False, "no sender call"
    if not valid_callsign(mycall):
        return False, "bad sender call"
    if kind == "message":
        if not clean_callsign(dest):
            return False, "no addressee"
        if not valid_callsign(dest):
            return False, "bad addressee"
    if not sanitize_content(text, kind).strip():
        return False, "empty body"
    return True, "frame ready"
