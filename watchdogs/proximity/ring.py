"""Make ONE lost tracker play its sound. Runs as its own short process (bleak + BlueZ).

The unwanted-tracking rules of Apple, Google and the IETF draft let anybody near a tracker
that is away from its owner do this, without pairing: it is how a person finds a tag
hidden on them. The tag itself refuses while its owner is around. Prints one JSON line."""

import asyncio
import json
import signal
import sys

DULT = ("15190001-12f4-c226-88ed-2ac5579f2a85", "8e0c0001-1d68-fb92-bf61-48377421680e", b"\x00\x03")
APPLE = ("7dfc9000-7d1c-4951-86aa-8d9728f8d66c", "7dfc9001-7d1c-4951-86aa-8d9728f8d66c", b"\xaf")
FINDMY = ("0000fd44-0000-1000-8000-00805f9b34fb", "4f860003-943b-49ef-bed4-2f730304427a", b"\x01\x00\x03")
PLAY_S = 12.0                                    # the sound stops when we hang up too early


def answer(data: bytes, start: bytes):
    """True / False / None (not an answer to our command) from an indication."""
    op = start[-2:]
    for skip in (0, 1):                          # Find My puts one byte in front
        d = data[skip:]
        if d[:2] == b"\x02\x03" and len(d) >= 6 and d[2:4] == op:
            return d[4:6] == b"\0\0"
        if d[:2] == b"\x03\x03":                 # Sound_Completed
            return True
    return None


async def ring(address: str) -> str:
    from bleak import BleakClient
    async with BleakClient(address, timeout=15.0) as c:
        for service, char, start in (DULT, FINDMY, APPLE):
            s = c.services.get_service(service)
            ch = s.get_characteristic(char) if s else None
            if ch is None:
                continue
            got = asyncio.get_running_loop().create_future()

            def heard(_c, data, got=got, start=start):
                a = answer(bytes(data), start)
                if a is not None and not got.done():
                    got.set_result(a)

            if "indicate" in ch.properties or "notify" in ch.properties:
                await c.start_notify(ch, heard)
            try:
                await c.write_gatt_char(ch, start, response="write" in ch.properties)
            except Exception:
                if not got.done():               # its answer may come just before it hangs up
                    raise
            try:
                if not await asyncio.wait_for(asyncio.shield(got), 4.0):
                    return "refused"
                await asyncio.sleep(PLAY_S)
                return "rings"
            except asyncio.TimeoutError:
                await asyncio.sleep(PLAY_S - 4.0)
                return "sent"                    # AirTag never answers
        return "no sound service"


async def _run(address: str) -> str:
    task = asyncio.ensure_future(asyncio.wait_for(ring(address), 45.0))
    try:                                         # STOP sends SIGTERM: cancel so bleak
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    except (NotImplementedError, RuntimeError):  # disconnects and the tag falls silent
        pass
    return await task


def main():
    try:
        res = asyncio.run(_run(sys.argv[1]))
    except asyncio.CancelledError:
        res = "stopped"
    except Exception as exc:                     # noqa: BLE001
        res = "error: %s" % (str(exc) or type(exc).__name__)
    print(json.dumps({"result": res[:200]}))


if __name__ == "__main__":
    main()
