"""Quansheng UV-K5 (WDGWARS firmware) receiver manager for WatchDogsGo NG.

RX-ONLY. Owns one serial handle at 38400, runs the hello handshake, keeps a
read+reconcile loop that drives the radio to the mode the game asked for
(idle / RSSI stream / APRS), and decodes APRS packets into a station table the
map layer reads. Mirrors SDRManager conventions: poll_events(), prune_stale(),
stop(), (type, data) event tuples.

Firmware facts baked in (confirmed on hardware 2026-12-21, fw 0.7.1S):
- a ~6 s "programming session" after hello refuses tune/sweep AND aprs-on with
  K5,ERR,busy; OFF always works. We wait the window out, then (re)issue.
- replies carry no valid CRC; frames are validated by structure + command id
  (see uvk5_proto).
- APRS mode retunes the radio itself (EEPROM APRS block, default 144.800) and
  restores the user's VFO on OFF.

Detection must never touch the game's ESP32 (same USB-UART chip is possible):
probe() opens only the port it is given, with DTR/RTS held inactive.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from queue import Queue, Empty
from typing import Callable, Optional

from watchdogs import uvk5_proto as P
from watchdogs import aprs

log = logging.getLogger(__name__)

BAUD = 38400
PROG_WINDOW_S = 7.0          # ride out the post-hello programming session
BUSY_BACKOFF_S = (1.0, 2.0, 4.0)
REISSUE_S = 1.5              # re-send an unsatisfied desired command this often
STATION_TTL_S = 2 * 3600     # drop a station this long after its last packet
MAX_RX_BUF = 8192            # cap the serial reassembly buffer (no-newline flood guard)
MAX_STATIONS = 500           # hard cap; a crafted-callsign flood evicts the oldest

# Companion-app RX presets: (label, mhz, mod, bw). RX only - no callsign, no TX.
PRESETS = [
    ("APRS 2m",        144.800,   "fm", "narrow"),
    ("Calling 2m",     145.500,   "fm", "narrow"),
    ("Calling 70cm",   433.500,   "fm", "narrow"),
    ("PMR446 ch1",     446.00625, "fm", "narrow"),
]


def _default_transport(dev: str):
    import serial
    s = serial.Serial()
    s.port = dev
    s.baudrate = BAUD
    s.bytesize = 8
    s.parity = "N"
    s.stopbits = 1
    s.timeout = 0.05
    s.write_timeout = 1.0    # a stuck driver must not hang a write (and thus stop())
    s.dtr = False            # held inactive so opening never pulses a reset
    s.rts = False
    s.open()
    try:
        s.reset_input_buffer()
    except Exception:
        pass
    return s


@dataclass
class Station:
    call: str
    lat: Optional[float] = None
    lon: Optional[float] = None
    symbol: str = ""
    course: Optional[int] = None
    speed_kn: Optional[float] = None
    comment: str = ""
    kind: str = ""
    approximate: bool = False
    count: int = 0
    last_mono: float = 0.0
    last_utc: float = 0.0

    @property
    def has_position(self) -> bool:
        return self.lat is not None and self.lon is not None and not self.approximate


def probe(dev: str, transport_factory: Callable = _default_transport,
          wait_s: float = 0.6) -> Optional[str]:
    """Open `dev`, say hello, return the WDGWARS version or None. Opens only the
    given port (never the ESP32). Safe to call on a candidate port."""
    s = None
    try:
        s = transport_factory(dev)
        s.write(P.f_hello(int(time.time())))
        time.sleep(wait_s)
        buf = s.read(400)
        return P.hello_version(buf)
    except Exception as e:
        log.debug("UV-K5 probe %s failed: %s", dev, e)
        return None
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


def detect(exclude: tuple = (), transport_factory: Callable = _default_transport) -> list:
    """Probe USB-serial ports not in `exclude` (e.g. the confirmed ESP32 port).
    Returns [(dev, version), ...]. The UI pairing flow decides which to use."""
    try:
        import serial.tools.list_ports as lp
        ports = [p.device for p in lp.comports()
                 if ("USB" in p.device or "ACM" in p.device)]
    except Exception:
        ports = []
    found = []
    for dev in ports:
        if dev in exclude:
            continue
        v = probe(dev, transport_factory)
        if v:
            found.append((dev, v))
    return found


class UVK5Manager:
    """One radio, one serial handle, one read+reconcile loop."""

    def __init__(self, transport_factory: Callable = _default_transport):
        self._tf = transport_factory
        self._port = None
        self._dev = ""
        self._events: Queue = Queue(maxsize=512)
        self._stations: dict = {}
        self._messages = deque(maxlen=80)      # (mono, source, kind, text) msg/status/bulletin
        self._sweeps = deque(maxlen=80)        # waterfall rows: list[dbm|None], newest last
        self._sweep_seq = 0                    # bumped per sweep so the UI detects a fresh one
        self._scan = None                      # (start_mhz, step_mhz, points) when want == 'scan'
        self._vfo = None                       # desired (mhz, mod, bw) when want == 'vfo'
        self._vfo_issued = None                # last (mhz,mod,bw) we sent a tune for (dedup)
        self._vfo_rx = None                    # mhz confirmed by a K5,TUNE reply (for display)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._buf = b""

        self.version = ""
        self.variant = ""           # 'A' / 'F' / 'S' ...
        self.connected = False
        self.last_rssi: Optional[int] = None
        self.last_rssi_mono = 0.0
        self.radio_mode = ""        # vfo/mr/scan/menu/fm/spec/aprs (from K5,STATE)
        self.radio_freq = None      # MHz the receiver is actually on (from K5,RSSI)
        self.radio_freq_mono = 0.0
        self.last_err = ""

        self._prog_until = 0.0
        self._busy_until = 0.0
        self._busy_step = 0
        self._want = "idle"         # idle | stream | aprs
        self._want_mask = P.M_RSSI | P.M_STATE
        self._want_period = 250
        self._confirmed_aprs = False
        self._confirmed_stream = False
        self._last_issue = 0.0

    # --- detection (thin instance wrappers over the module helpers) -------

    def probe(self, dev: str) -> Optional[str]:
        return probe(dev, transport_factory=self._tf)

    def detect(self, exclude: tuple = ()) -> list:
        return detect(exclude=exclude, transport_factory=self._tf)

    # --- lifecycle --------------------------------------------------------

    def connect(self, dev: str) -> bool:
        """Open the port, handshake, start the loop. Returns True on a valid
        WDGWARS hello."""
        self._port = self._tf(dev)
        self._dev = dev
        self._port.write(P.f_hello(int(time.time())))
        time.sleep(0.6)
        ver = P.hello_version(self._port.read(400))
        if not ver:
            try:
                self._port.close()
            except Exception:
                pass
            self._port = None
            self._emit("error", "no WDGWARS hello on %s" % dev)
            return False
        self.version = ver
        self.variant = P.image_variant(ver)
        self.connected = True
        self._prog_until = time.monotonic() + PROG_WINDOW_S
        self._emit("hello", ver)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        p = self._port
        if p is not None:
            try:
                p.write(P.f_aprs(False))      # OFF always works; hand the RX back
                time.sleep(0.1)
                p.write(P.f_stream_off())
                time.sleep(0.1)
            except Exception:
                pass
            try:
                p.close()
            except Exception:
                pass
        self._port = None
        self.connected = False
        self.radio_freq = None
        self.last_rssi = None

    # --- requested state (called from the game/UI) -----------------------

    def request_idle(self):
        self._set_want("idle")

    def request_stream(self, mask: int = P.M_RSSI | P.M_STATE, period_ms: int = 250):
        self._want_mask, self._want_period = mask, period_ms
        self._set_want("stream")

    def request_aprs(self, on: bool):
        self._set_want("aprs" if on else "idle")

    def request_scan(self, start_mhz: float, step_mhz: float, points: int = 64):
        """Repeated spectrum sweep (0x0704) for a waterfall. Mutually exclusive
        with APRS, so this leaves APRS first. The 'S' image has the analyser."""
        self._scan = (start_mhz, step_mhz, max(1, min(64, points)))
        with self._lock:
            self._sweeps.clear()
        self._set_want("scan")

    def request_vfo(self, mhz: float, mod: str = "fm", bw: str = "narrow"):
        """VFO mode: tune the receiver to a frequency and stream RSSI/STATE so the
        UI can show a live S-meter. Tune (0x0702) is RX only - no transmit."""
        self._vfo = (float(mhz), mod, bw)
        self._vfo_issued = None                 # force a (re)tune
        self._want_mask = P.M_RSSI | P.M_STATE
        self._want_period = 250
        self._set_want("vfo")

    def set_vfo_freq(self, mhz: float, mod: str = None, bw: str = None):
        """Retune within VFO mode (arrow stepping / edit commit / preset)."""
        base = self._vfo or (float(mhz), "fm", "narrow")
        self._vfo = (float(mhz), mod or base[1], bw or base[2])
        self._vfo_issued = None
        self._last_issue = 0.0                  # retune promptly even if want unchanged
        self._busy_step = 0

    def vfo_freq(self):
        """Desired RX frequency (MHz) for an instant readout; falls back to the
        last radio-confirmed value when no VFO is set."""
        if self._vfo is not None:
            return self._vfo[0]
        return self._vfo_rx

    def vfo_params(self):
        """(mhz, mod, bw) desired, or None."""
        return self._vfo

    def presets(self):
        return list(PRESETS)

    def _set_want(self, want: str):
        if want != self._want:
            self._want = want
            self._last_issue = 0.0        # issue promptly on change
            self._busy_step = 0

    def has_aprs(self) -> bool:
        """True if this image's APRS RX is usable. 'A' is documented; 'S' is
        locosp's profile with the same APRS RX chain (confirmed)."""
        return self.variant in ("A", "S")

    # --- consumed by the backend -----------------------------------------

    def poll_events(self) -> list:
        out = []
        while True:
            try:
                out.append(self._events.get_nowait())
            except Empty:
                break
        return out

    def stations(self) -> list:
        with self._lock:
            return list(self._stations.values())

    def messages(self) -> list:
        """Recent message / status / bulletin packets heard (RX-only), newest
        last: [(mono, source, kind, text), ...]."""
        with self._lock:
            return list(self._messages)

    def sweeps(self):
        """(scan_params, rows) for the waterfall. scan_params = (start_mhz,
        step_mhz, points) or None; rows = list of per-point dBm (None = no read),
        oldest first."""
        with self._lock:
            return self._scan, [list(r) for r in self._sweeps]

    def latest_sweep(self):
        """(scan_params, last_row, seq) for the live spectrum. seq bumps on every
        new sweep so the UI can tell two identical-looking sweeps apart."""
        with self._lock:
            row = list(self._sweeps[-1]) if self._sweeps else None
            return self._scan, row, self._sweep_seq

    def prune_stale(self):
        now = time.monotonic()
        with self._lock:
            for call in [c for c, s in self._stations.items()
                         if now - s.last_mono > STATION_TTL_S]:
                del self._stations[call]

    def status(self) -> dict:
        age = (time.monotonic() - self.last_rssi_mono) if self.last_rssi is not None else None
        return {"connected": self.connected, "version": self.version,
                "variant": self.variant, "want": self._want,
                "aprs": self._confirmed_aprs, "rssi": self.last_rssi,
                "rssi_age": age, "radio_mode": self.radio_mode,
                "radio_freq": self.radio_freq,
                "radio_freq_age": ((time.monotonic() - self.radio_freq_mono)
                                   if self.radio_freq is not None else None),
                "vfo": self.vfo_freq(),
                "vfo_mod": self._vfo[1] if self._vfo else None,
                "vfo_bw": self._vfo[2] if self._vfo else None,
                "stations": len(self._stations), "err": self.last_err}

    # --- the loop ---------------------------------------------------------

    def _run(self):
        try:
            while not self._stop.is_set():
                self._tick()
        finally:
            # whatever ends the loop (stop, read error, or an unforeseen raise),
            # never leave the UI believing the radio is still connected.
            self.connected = False

    def _tick(self):
        """One read + reconcile step. Separated so tests can drive it."""
        try:
            self._buf += self._port.read(256)
        except Exception as e:
            self._emit("error", "serial read: %s" % e)
            self.connected = False
            self._stop.set()
            return
        rows, self._buf = P.take_k5_lines(self._buf)
        if len(self._buf) > MAX_RX_BUF:
            # no complete line in a large buffer: a flood with no newline, or
            # garbage. Keep only a tail to resync on the next real 'K5,' line.
            self._buf = self._buf[-1024:]
        for r in rows:
            self._dispatch(r)
        self._reconcile()

    def _dispatch(self, r: list):
        if len(r) < 2:
            return
        kind = r[1]
        try:
            if kind == "RSSI":
                self.last_rssi = int(r[3])
                self.last_rssi_mono = time.monotonic()
                # r[2] is the receiver's CURRENT frequency (10 Hz units). Track it so
                # the game can mirror what the radio is on - including a tune the user
                # made on the radio itself (a keypress hands RX back to the operator).
                self.radio_freq = P.mhz(int(r[2]))
                self.radio_freq_mono = time.monotonic()
                self._emit("rssi", (int(r[2]), int(r[3]), int(r[4])))
            elif kind == "STATE":
                self.radio_mode = r[3] if len(r) > 3 else ""
                self._emit("state", (r[2], self.radio_mode))
            elif kind == "SQL":
                self._emit("sql", r[2:])
            elif kind == "OK":
                self._on_ok(r)
            elif kind == "APRS":
                self._on_aprs(",".join(r[2:]))
            elif kind == "APRSTX":
                pass                          # RX-only host: ignore TX echoes
            elif kind == "SWEEP":
                samples = P.parse_sweep(r)
                with self._lock:
                    self._sweeps.append([dbm for _f, dbm in samples])
                    self._sweep_seq += 1
                self._last_issue = 0.0            # allow the next sweep right away
                self._busy_step = 0
                self._emit("sweep", samples)
            elif kind == "TUNE":
                self._vfo_rx = P.mhz(int(r[2]))   # confirmed RX frequency (MHz)
                self._last_issue = 0.0            # tuned -> start the RSSI stream at once
                self._busy_step = 0
                self._emit("tune", self._vfo_rx)
            elif kind == "ERR":
                self._on_err(r[2] if len(r) > 2 else "")
        except (ValueError, IndexError, OverflowError):
            # malformed field (huge freq -> OverflowError on mhz(), short row,
            # bad int): drop this line, keep receiving.
            pass

    def _on_ok(self, r: list):
        # K5,OK,aprs,1|0  or  K5,OK,<mask>,<period>
        if len(r) >= 4 and r[2] == "aprs":
            self._confirmed_aprs = (r[3] == "1")
            self._busy_step = 0
            self._emit("aprs_ok", self._confirmed_aprs)
        elif len(r) >= 4:
            self._confirmed_stream = (r[2] != "0")
            self._busy_step = 0

    def _on_err(self, reason: str):
        self.last_err = reason
        if reason == "busy":
            delay = BUSY_BACKOFF_S[min(self._busy_step, len(BUSY_BACKOFF_S) - 1)]
            self._busy_until = time.monotonic() + delay
            self._busy_step = min(self._busy_step + 1, len(BUSY_BACKOFF_S))
        self._emit("err", reason)

    def _on_aprs(self, text: str):
        rep = aprs.decode(text)
        if rep is None:
            return
        self._emit("aprs", rep)
        if rep.kind in ("message", "status") and rep.comment:
            with self._lock:
                self._messages.append((time.monotonic(), rep.source, rep.kind, rep.comment))
        if rep.lossy_source or not rep.source:
            return                              # '?' substitution: count nowhere
        now = time.monotonic()
        with self._lock:
            st = self._stations.get(rep.source)
            if st is None:
                if len(self._stations) >= MAX_STATIONS:
                    # crafted-callsign flood: evict the least-recently-heard
                    oldest = min(self._stations, key=lambda k: self._stations[k].last_mono)
                    del self._stations[oldest]
                st = Station(call=rep.source)
                self._stations[rep.source] = st
            st.count += 1
            st.last_mono = now
            st.last_utc = time.time()
            if rep.has_position:                # a new fix replaces sym+course+comment together
                st.lat, st.lon = rep.lat, rep.lon
                st.symbol = rep.symbol
                st.course = rep.course
                st.speed_kn = rep.speed_kn
                st.comment = rep.comment
                st.kind = rep.kind
                st.approximate = False
            elif rep.approximate and not st.has_position:
                st.approximate = True
                st.kind = rep.kind

    def _reconcile(self):
        """Drive the radio toward self._want. The post-hello programming window
        gates only aprs-on (and, later, tune/sweep) — stream 0x0701 and aprs-off
        work during it (confirmed on hardware)."""
        if self._port is None:
            return
        now = time.monotonic()
        want = self._want
        # leaving APRS always takes priority and always succeeds (OFF is never busy)
        if want != "aprs" and self._confirmed_aprs:
            if now >= self._busy_until:
                self._write(P.f_aprs(False))
            return
        if now < self._busy_until or now - self._last_issue < REISSUE_S:
            return
        if want == "aprs":
            if now < self._prog_until:          # aprs-on must ride out the window
                return
            if not self._confirmed_aprs:
                self._issue(P.f_aprs(True))
        elif want == "stream":
            if not self._confirmed_stream:       # stream is not gated by the window
                self._issue(P.f_stream(self._want_mask, self._want_period))
        elif want == "scan" and self._scan is not None:
            if now < self._prog_until:           # sweep is refused during the window
                return
            start, step, points = self._scan
            self._issue(P.f_sweep(start, step, points))
        elif want == "vfo" and self._vfo is not None:
            if now < self._prog_until:            # tune is refused during the window
                return
            if self._vfo_issued != self._vfo:     # (re)tune to the desired freq/mod/bw
                mhz, mod, bw = self._vfo
                self._issue(P.f_tune(mhz, mod, bw))
                self._vfo_issued = self._vfo
            elif not self._confirmed_stream:      # then stream RSSI/STATE for the S-meter
                self._issue(P.f_stream(self._want_mask, self._want_period))
        elif want == "idle":
            if self._confirmed_stream:
                self._issue(P.f_stream_off())
                self._confirmed_stream = False

    def _issue(self, frame: bytes):
        self._last_issue = time.monotonic()
        self._write(frame)

    def _write(self, frame: bytes):
        try:
            self._port.write(frame)
        except Exception as e:
            self._emit("error", "serial write: %s" % e)
            self.connected = False
            self._stop.set()

    def _emit(self, typ: str, data):
        # non-blocking: RSSI can arrive 4x/s, so never block the reader thread;
        # drop the oldest event if a slow consumer lets the queue fill.
        try:
            self._events.put_nowait((typ, data))
        except Exception:
            try:
                self._events.get_nowait()
            except Exception:
                pass
            try:
                self._events.put_nowait((typ, data))
            except Exception:
                pass
