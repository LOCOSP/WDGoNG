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
# Hard cap on the dedup map; at the cap each NEW address evicts the oldest-inserted
# one in O(1), so a long wardrive with rotating BLE addresses (RPA) cannot grow
# memory without bound and the callback never scans the whole map.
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

    start() launches the thread and returns at once (no UI stall). If BlueZ/bleak
    fail to come up the thread ends and on_exit(why) fires with the reason, so the
    backend can log it and release hci0 without blocking the game loop. `.started`
    becomes True only once the scanner is genuinely up.
    """

    def __init__(self, on_row, msg=None, on_exit=None):
        self._on_row = on_row
        self._msg = msg or (lambda *a, **k: None)
        self._on_exit = on_exit or (lambda *a, **k: None)
        self._stop = threading.Event()
        self.started = False                # True ONLY after scanner.start() succeeded
        self.error = ""                     # why the scanner failed to come up
        self._thread = None
        self._last = {}                     # address -> last-emit monotonic time (TTL dedup)
        self.scanning = False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self.started = False
        self.error = ""
        self._last.clear()
        self._thread = threading.Thread(target=self._run, name="host-ble", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Signal stop and briefly join the scan thread so its on_exit (which
        resumes the proximity peer) runs before the caller starts anything new.
        Bounded join: the daemon thread exits on its own if it overruns."""
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stopping(self) -> bool:
        """True once stop() was requested. The thread can still be alive (winding the
        scanner down), so callers must not treat a stopping scanner as available."""
        return self._stop.is_set()

    # -- internals ----------------------------------------------------------
    def _run(self) -> None:
        self.scanning = True
        why = ""
        try:
            asyncio.run(self._scan())
        except Exception as exc:                 # bleak/BlueZ missing, adapter busy...
            why = str(exc) or exc.__class__.__name__   # never empty -> a clean stop is why==''
            self.error = why
            self._msg("[host-ble] %s" % exc, "warn")
        finally:
            self.scanning = False
            try:
                self._on_exit(why)
            except Exception:
                pass

    def _emit(self, address: str, name: str, rssi) -> None:
        addr = (address or "").upper()
        if not addr:
            return
        now = time.monotonic()
        prev = self._last.get(addr)
        if prev is not None and now - prev < _REEMIT_S:
            return                                   # seen recently: suppress
        if prev is None and len(self._last) >= _LAST_CAP:
            # bound memory: drop the oldest-inserted address (dict keeps insertion
            # order) so the map never grows past the cap, even with all-fresh RPAs
            self._last.pop(next(iter(self._last)), None)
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
        self.started = True                      # scanner is genuinely up now
        try:
            while not self._stop.is_set():
                await asyncio.sleep(0.3)
        finally:
            try:
                await scanner.stop()
            except Exception:
                pass
