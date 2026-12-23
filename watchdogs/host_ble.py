"""Host (uConsole CM5 BlueZ) BLE scanner -> WiGLE rows for wardrive.

Mirrors host_wifi.py but for Bluetooth LE: it discovers nearby LE advertisers
through BlueZ (via `bleak`, already a dependency for the watch) and emits one
WiGLE 1.6 row per sighting into the same wardrive ingest the ESP32/node feeds.
This is what lets the uConsole's OWN Bluetooth do a BLE wardrive, instead of
always needing the ESP32 or an external node.

Receive side only: it listens for advertisements, it never connects, pairs or
writes. hci0 is shared — the caller pauses the proximity peer and must not run
this while the watch / BLE-HID / RACE hold the adapter (the 'one radio' model).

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
    """

    def __init__(self, on_row, msg=None, on_exit=None):
        self._on_row = on_row
        self._msg = msg or (lambda *a, **k: None)
        self._on_exit = on_exit or (lambda *a, **k: None)
        self._stop = threading.Event()
        self._thread = None
        self._last = {}          # address -> last-emit monotonic time (TTL dedup)
        self.scanning = False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._last.clear()
        self._thread = threading.Thread(target=self._run, name="host-ble", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # -- internals ----------------------------------------------------------
    def _run(self) -> None:
        self.scanning = True
        why = ""
        try:
            asyncio.run(self._scan())
        except Exception as exc:                 # bleak/BlueZ not available, adapter busy...
            why = str(exc)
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
        try:
            while not self._stop.is_set():
                await asyncio.sleep(0.3)
        finally:
            try:
                await scanner.stop()
            except Exception:
                pass
