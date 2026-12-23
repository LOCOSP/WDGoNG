"""Host (uConsole CM5 BlueZ) BLE scanner -> WiGLE rows for wardrive.

Mirrors host_wifi.py but for Bluetooth LE: it discovers nearby LE advertisers
through BlueZ (via `bleak`, already a dependency for the watch) and emits one
WiGLE 1.6 row per sighting into the same wardrive ingest the ESP32/node feeds.
This is what lets the uConsole's OWN Bluetooth do a BLE wardrive, instead of
always needing the ESP32 or an external node.

Discovery only: it listens for advertisements and NEVER connects, pairs or
writes GATT. It is a standard LE scan (active, like the ESP32's own scan), so
the controller may emit SCAN_REQ while discovering - the same radio behaviour as
any phone scanning for devices. hci0 is shared: the caller pauses the proximity
peer, and this must not run while the watch / BLE-HID / RACE hold the adapter
(the 'one radio' model).

NOTE on counts: BLE devices rotate their address (RPA), so the sighting count is
'addresses observed', not a reliable count of distinct physical devices.
"""

import asyncio
import threading
import time
from datetime import datetime

from . import wigle

# Re-emit the same address at most this often, so a device seen while you move
# logs fresh GPS positions (like the ~4 s host-WiFi cadence) without flooding on
# every advertisement packet.
_REEMIT_S = 8.0
# Hard cap on the dedup map; past it we drop entries older than _REEMIT_S (those
# would re-emit on the next sighting anyway), so a long wardrive with rotating
# BLE addresses cannot grow memory without bound.
_LAST_CAP = 1024


def ble_wigle_row(address: str, name: str, rssi, first_seen: str) -> str:
    """One WiGLE 1.6 row for a BLE sighting (Type=BLE). No channel/auth: BLE
    advertises on 37/38/39 with no per-packet channel we can trust, and there is
    no AP auth mode."""
    try:
        r = int(rssi)
    except (TypeError, ValueError):
        r = -100
    return wigle.row16(address.upper(), name or "", "", first_seen, "", str(r),
                       "", "", "", "", rtype="BLE")


class HostBle:
    """Threaded BleakScanner -> on_row(wigle_line, is_bt=True) callbacks.

    on_row(line, True): one WiGLE BLE row, ready for _ingest_wardrive_row.
    msg(text, level):   terminal line (optional).
    on_exit(why):       called when the scan thread ends ('' = clean stop).

    start() launches the thread but does NOT confirm the scanner came up; wait on
    wait_ready() for that (it returns False with .error set if BlueZ/bleak failed),
    so the backend can fall back to the ESP32 instead of reporting a dead scan.
    """

    def __init__(self, on_row, msg=None, on_exit=None):
        self._on_row = on_row
        self._msg = msg or (lambda *a, **k: None)
        self._on_exit = on_exit or (lambda *a, **k: None)
        self._stop = threading.Event()
        self._ready = threading.Event()     # set once the scanner is actually up
        self.error = ""                     # why the scanner failed to come up
        self._thread = None
        self._last = {}                     # address -> last-emit monotonic time (TTL dedup)
        self.scanning = False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._ready.clear()
        self.error = ""
        self._last.clear()
        self._thread = threading.Thread(target=self._run, name="host-ble", daemon=True)
        self._thread.start()

    def wait_ready(self, timeout: float = 3.0) -> bool:
        """Block until the scanner is up (True) or the thread failed/timed out
        (False; see .error). Lets the caller confirm BLE really started."""
        if self._ready.wait(timeout):
            return True
        # thread already dead without readiness -> a start failure
        return False

    def stop(self) -> None:
        """Signal stop and BLOCK until the scan thread has torn the scanner down
        (so on_exit / prox_resume has run before a new scan can start)."""
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=3.0)

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # -- internals ----------------------------------------------------------
    def _run(self) -> None:
        self.scanning = True
        why = ""
        try:
            asyncio.run(self._scan())
        except Exception as exc:                 # bleak/BlueZ missing, adapter busy...
            why = str(exc)
            self.error = why
            self._msg("[host-ble] %s" % exc, "warn")
        finally:
            self.scanning = False
            self._ready.set()                    # unblock wait_ready() either way
            try:
                self._on_exit(why)
            except Exception:
                pass

    def _prune_last(self, now: float) -> None:
        # entries older than _REEMIT_S would re-emit on the next sighting anyway,
        # so dropping them changes nothing but bounds memory.
        for a in [a for a, t in self._last.items() if now - t >= _REEMIT_S]:
            self._last.pop(a, None)

    def _emit(self, address: str, name: str, rssi) -> None:
        addr = (address or "").upper()
        if not addr:
            return
        now = time.monotonic()
        if len(self._last) > _LAST_CAP:
            self._prune_last(now)
        if now - self._last.get(addr, 0.0) < _REEMIT_S:
            return
        self._last[addr] = now
        try:
            self._on_row(ble_wigle_row(addr, name, rssi,
                                       datetime.now().strftime("%Y-%m-%d %H:%M:%S")), True)
        except Exception:
            pass

    async def _scan(self) -> None:
        from bleak import BleakScanner

        def cb(device, adv):
            try:
                name = ""
                if adv is not None:
                    name = getattr(adv, "local_name", "") or ""
                if not name:
                    name = getattr(device, "name", "") or ""
                rssi = getattr(adv, "rssi", None)
                if rssi is None:
                    rssi = getattr(device, "rssi", -100)
                self._emit(getattr(device, "address", ""), name, rssi)
            except Exception:
                pass

        scanner = BleakScanner(detection_callback=cb)
        await scanner.start()
        self._ready.set()                        # scanner is genuinely up now
        try:
            while not self._stop.is_set():
                await asyncio.sleep(0.3)
        finally:
            try:
                await scanner.stop()
            except Exception:
                pass
