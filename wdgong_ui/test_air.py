#!/usr/bin/env python3
"""Device watch: recognising Bluetooth devices. No radio needed.
Run: python3 wdgong_ui/test_air.py"""
import os
import struct
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from watchdogs import air_id as A                                         # noqa: E402
from watchdogs import air_log as G                                        # noqa: E402

N = [0]


def ok(cond, what):
    N[0] += 1
    if not cond:
        print("FAIL:", what); sys.exit(1)


def u(n): return "%08x-0000-1000-8000-00805f9b34fb" % n


def apple(status, n=25): return {0x4C: bytes([0x12, n, status]) + bytes(n - 1)}


def test_trackers():
    for status, n, kind, state in ((0x10, 25, "airtag", A.SEPARATED), (0x50, 25, "airtag", A.SEPARATED),
                                   (0x10, 2, "airtag", A.OWNER), (0x20, 25, "findmy", A.SEPARATED),
                                   (0x30, 25, "audio", A.SEPARATED), (0x00, 25, "device", A.SEPARATED)):
        f = A.identify(mfr=apple(status, n)); ok((f.kind, f.state) == (kind, state), "Find My %02x/%d %s" % (status, n, f))
        ok(A.alarm(f) == (kind in A.TRACKERS and state == A.SEPARATED), "alarm only for a lost tag: %s" % (f,))
    ok(A.identify(mfr={0x4C: bytes([0x12, 25, 0x10])}).state == A.UNKNOWN, "a cut-off frame claims nothing")
    # 0x15 is the example byte of the paper: connected to its owner's phone
    for b, state in ((0x15, A.OWNER), (0x11, A.LEFT), (0x12, A.SEPARATED), (0x13, A.SEPARATED), (0x14, A.OWNER)):
        f = A.identify(sdata={u(0xFD5A): bytes([b]) + bytes(19)}); ok((f.kind, f.state) == ("smarttag", state), "SmartTag %02x" % b)
    for b, state in ((0x40, A.UNKNOWN), (0x41, A.SEPARATED)):
        f = A.identify(sdata={u(0xFEAA): bytes([b]) + bytes(21)}); ok((f.kind, f.state) == ("findhub", state), "Find Hub")
    for b, state in ((1, A.OWNER), (0, A.SEPARATED), (0xFE, A.SEPARATED)):
        f = A.identify(sdata={u(0xFCB2): bytes([2, b])}); ok((f.kind, f.state) == ("tracker", state), "DULT")
    ok(A.identify(uuids=[u(0xFEED)]).kind == "tile" and not A.alarm(A.identify(uuids=[u(0xFEED)])), "Tile: state unknown")


def test_others():
    ok(A.identify(sdata={u(0xFEAA): b"\x10\x00\x03x"}).kind == "beacon", "Eddystone is not a tracker")
    ok(A.identify(mfr={0x4C: bytes([2, 21]) + bytes(21)}).label == "iBeacon", "iBeacon")
    f = A.identify(mfr={0x4C: bytes([0x10, 5, 1, 2, 3, 4, 5])}); ok(f.kind == "device" and "Apple" in f.label, "iPhone is no AirTag")
    ok(A.identify("Flipper Zed").kind == "hacker", "Flipper by name")
    f = A.identify(mfr={0x01AB: b"\1"}); ok(f.kind == "glasses" and not A.alarm(f), "Meta may be a headset: no alarm")
    ok(A.alarm(A.identify(mfr={0x0D53: b"\1"})), "Luxottica: alarm")
    f = A.identify("HC-05"); ok(f.kind == "module" and not A.alarm(f), "a serial module is only a hint")
    ok(A.identify(uuids=[u(0x3100)]).kind == "device" and A.identify(uuids=[u(0x3100), u(0x3200)]).kind == "alpr", "Raven")
    ok(A.identify("WDG-AB12CD").kind == "wdg" and A.identify(sdata={u(0xFFF0): b"Uabc"}).kind == "wdg", "player")
    ok(A.identify(appearance=3 << 6).kind == "wearable", "appearance")
    f = A.identify(mfr={0x0087: b"\1"}); ok("Garmin" in f.label and f.kind == "device", "company name")
    ok(A.identify() == A.Found("device", "", 0, "", None), "nothing known")
    f = A.identify("Meta Quest 3", {0x01AB: b"\1"}, uuids=[u(0xFD5F)]); ok(f.kind == "wearable" and not A.alarm(f), "VR is not glasses")
    f = A.identify(mfr={0x01AB: b"\1"}, uuids=[u(0xFD5F)]); ok(f.conf == A.MID, "two traces of one maker count once")
    f = A.identify("GoPro 1234", {0x02F2: b"\1"}); ok(f.conf == A.HIGH and len(f.why) == 2, "two origins agree: %s" % (f,))
    f = A.identify(mfr={0x4C: bytes([0x12, 2, 0x20, 0]) + bytes([7, 3, 1, 2, 3])}); ok(f.kind == "audio", "AirPods in use are no tag: %s" % (f,))
    ok(A.identify(sdata={u(0xFEAA): b"\x41" + bytes(25)}).kind != "findhub", "odd length: not a Find Hub frame")
    f = A.identify(sdata={u(0xFEAA): b"\x41" + bytes(21)}, uuids=[u(0x184E)])
    ok(f.kind == "audio" and not A.alarm(f), "earbuds in Find Hub are no tag")
    ok(A.identify(sdata={u(0xFD5A): b"\x13" + bytes(19)}).why, "a reason is given")
    ok(len([1 for c in range(0x1200) if A.company(c)]) > 3000, "company table is there")


def test_drone():
    ident = b"\x02\x00" + bytes([0x02, 0x12]) + b"TESTDRONE0001".ljust(20, b"\0") + bytes(3)
    f = A.identify(sdata={u(0xFFFA): b"\x0d" + ident[1:]})
    ok(f.kind == "drone" and f.extra == {"id": "TESTDRONE0001"} and A.alarm(f), "drone id %s" % (f,))
    loc = bytes([0x12, 0, 0, 0, 0]) + struct.pack("<ii", 105000000, -205000000) + struct.pack("<HH", 0, 2240) + bytes(8)
    f = A.identify(sdata={u(0xFFFA): b"\x0d\x07" + loc})
    ok(f.extra == {"lat": 10.5, "lon": -20.5, "alt": 120}, "drone position %s" % (f.extra,))
    pack = bytes([0xF2, 25, 2]) + ident[2:] + loc
    f = A.identify(sdata={u(0xFFFA): b"\x0d\x07" + pack}); ok(set(f.extra) == {"id", "lat", "lon", "alt"}, "pack")
    ok(A.identify(sdata={u(0xFFFA): b"\x0d\x07" + bytes([0x12]) + bytes(24)}).extra is None, "no fix yet")


def test_garbage():
    import random
    rnd = random.Random(1)
    for _ in range(20000):
        blob = lambda: bytes(rnd.randrange(256) for _ in range(rnd.randrange(32)))   # noqa: E731
        f = A.identify(rnd.choice(("", "x", None)), {rnd.choice((0x4C, 0x75, rnd.randrange(65536))): blob()},
                       {rnd.choice((u(0xFFFA), u(0xFCB2), u(0xFEAA), u(0xFD5A), "bad", "")): blob()},
                       ["", "zz", u(rnd.randrange(65536))], rnd.randrange(65536))
        if f.kind not in A.KINDS: ok(False, "unknown kind %s" % (f,))
    ok(True, "random bytes never crash it")


def hit(addr, rssi=-70, kind="device", label="", conf=0, state="", **more):
    return dict({"a": addr, "r": rssi, "k": kind, "l": label, "c": conf, "s": state}, **more)


def test_log():
    clock = [1_000_000.0]
    now = lambda: clock[0]                                                # noqa: E731
    tag = dict(kind="airtag", label="AirTag", conf=3, state="separated")
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "devices.db")
        g = G.AirLog(path, now, now)
        ok(g.feed([hit("02:00:00:00:00:01", x=1), hit("bad"), {"a": 1}, hit("02:00:00:00:00:02", kind="??")]) == [], "quiet")
        ok(len(g.around()) == 1, "bad rows are skipped: only the one real address stays")
        news = g.feed([hit("02:00:00:00:00:03", **tag), hit("02:00:00:00:00:04", **tag)], (10.0, 20.0))
        ok(len(news) == 1 and news[0][0] == "tracker", "one announcement at a time")
        ok(g.around()[0].kind == "airtag", "lost trackers on top")
        clock[0] += 61; news = g.feed([hit("02:00:00:00:00:03", **tag), hit("02:00:00:00:00:04", **tag)], (10.0, 20.0))
        ok(len(news) == 1, "the other one later, the first not again")
        g.feed([hit("02:00:00:00:00:03", -40, conf=1)]); ok(g.live["02:00:00:00:00:03"].kind == "airtag", "a poorer frame takes nothing back")
        # travels along: three places, a quarter of an hour
        told = []
        for step in range(1, 5):
            clock[0] += 300; told += g.feed([hit("02:00:00:00:00:03", **tag)], (10.0 + step * 0.005, 20.0))
        ok([k for k, *_ in told] == ["follow"], "it travels with you, said once: %s" % told)
        ok(g.save(True) and os.stat(path).st_mode & 0o777 == 0o600, "private file")
        ok(g.close(), "closed")
        g = G.AirLog(path, now, now); ok(g.total == 3, "log survives: %d" % g.total)
        clock[0] += 7200; g.feed([hit("02:00:00:00:00:01")]); ok(g.live["02:00:00:00:00:01"].visits == 2, "a second visit")
        clock[0] += 3 * 86400; g.feed([hit("02:00:00:00:00:05")]); g.save(True)
        kinds = {r[0] for r in g._open().execute("SELECT addr FROM dev")}
        ok("02:00:00:00:00:01" not in kinds and "02:00:00:00:00:03" in kinds, "passers-by are forgotten first")
        clock[0] += 31 * 86400; g.feed([hit("02:00:00:00:00:05")]); g.save(True)
        ok(g.total == 1, "everything is forgotten in the end")
        # the disk refuses, nothing is lost
        real, g._open = g._open, lambda: (_ for _ in ()).throw(OSError("disk full"))
        g.feed([hit("02:00:00:00:00:06")]); ok(not g.save(True) and g.error, "error is reported")
        g._open = real; ok(g.save(True) and g.total == 2 and not g.error, "written later")
        ok(g.forget() and g.total == 0 and not g.around(), "the player can empty it"); g.close()


def test_hunt():
    clock = [100.0]
    now = lambda: clock[0]                                                # noqa: E731
    with tempfile.TemporaryDirectory() as d:
        g = G.AirLog(os.path.join(d, "x.db"), now, now); a = "02:00:00:00:00:09"
        for r in [-80] * 8 + [-70] * 3: clock[0] += 1; g.feed([hit(a, r)])
        ok(g.trend(a)[2] == "WARMER", "warmer")
        for r in [-70] * 8 + [-80] * 3: clock[0] += 1; g.feed([hit(a, r)])
        ok(g.trend(a)[2] == "COLDER", "colder")
        for r in [-40] * 4: clock[0] += 1; g.feed([hit(a, r)])
        ok(g.trend(a)[2] == "RIGHT HERE", "here"); clock[0] += 9; ok(g.trend(a)[2] == "SILENT", "silent"); g.close()


def test_picks_events():
    with tempfile.TemporaryDirectory() as d:
        t = [1000.0]; path = os.path.join(d, "devices.db")
        a = G.AirLog(path, clock=lambda: 1.7e9 + t[0], mono=lambda: t[0])
        lost = {"a": "C0:00:00:00:00:01", "x": 1, "r": -60, "k": "airtag", "l": "Apple AirTag", "c": 3, "s": "separated"}
        phone = {"a": "C0:00:00:00:00:02", "x": 1, "r": -60, "k": "phone", "l": "Phone", "c": 2, "s": "", "w": ["a clue"]}
        ok(a.pick(lost["a"], "ignore") and not a.feed([lost]), "an ignored device is silent")
        ok(a.pick(phone["a"], "watch"), "watch"); t[0] += 700
        ok([n[0] for n in a.feed([phone])] == ["watched"], "a watched device is announced"); t[0] += 5
        ok(not a.feed([phone]), "once, while it stays"); t[0] += 1000
        ok([n[0] for n in a.feed([phone])] == ["watched"], "and again when it comes back")
        ok(a.live[phone["a"]].why == ("a clue",), "reasons kept")
        ok(len(a.events()) == 2 and a.close(), "alerts listed")
        a = G.AirLog(path, clock=lambda: 1.7e9 + t[0], mono=lambda: t[0])
        ok(len(a.events()) == 2 and a.picks == {lost["a"]: "ignore", phone["a"]: "watch"}, "kept over a restart")
        ok(len(a.history()) == 2 and a.forget() and not a.events() and not a.history() and a.picks, "log emptied, picks stay")
        a.close(); ok(not a.pick("x", "watch") and a.history() == [], "closed for good")


def test_places():
    with tempfile.TemporaryDirectory() as d:
        t = [1000.0]; path = os.path.join(d, "devices.db")

        def new(): return G.AirLog(path, clock=lambda: 1.7e9 + t[0], mono=lambda: t[0])

        def cam(r): return [{"a": "C0:00:00:00:00:09", "x": 0, "r": r, "k": "alpr", "l": "Licence plate camera", "c": 3, "s": ""}]
        a = new(); news = a.feed(cam(-60)); a.save(force=True)
        ok(news and a.events()[0][5:] == (None,) * 3 and a.history()[0][9:12] == (None,) * 3, "no fix: no made-up position")
        t[0] += 5; a.feed(cam(-80), (50.1, 19.1, 4.0)); ok(a.history()[0][9:12] == (50.1, 19.1, 4.0), "tagged once the fix comes, even if weaker")
        t[0] += 5; a.feed(cam(-70), (50.2, 19.2, 3.0)); t[0] += 5; a.feed(cam(-90), (50.3, 19.3, 3.0)); a.feed(cam(-50))
        ok(a.history()[0][9:12] == (50.2, 19.2, 3.0), "the place of the best signal"); a.close(); t[0] += 90000
        a = new(); a.feed(cam(-85), (51.0, 20.0, 5.0)); ok(a.history()[0][9:12] == (50.2, 19.2, 3.0), "kept over a restart")
        ok(a.events()[0][5:] == (51.0, 20.0, 5.0), "an alert has the place where it was given"); a.close()


def test_points():
    with tempfile.TemporaryDirectory() as d:
        t = [1000.0]; path = os.path.join(d, "devices.db")

        def new(): return G.AirLog(path, clock=lambda: 1.7e9 + t[0], mono=lambda: t[0])

        def r(n, kind, state="", conf=3, extra=None):
            return {"a": "C0:00:00:00:00:%02X" % n, "x": 0, "r": -60, "n": "n%d" % n, "k": kind, "l": "x", "c": conf, "s": state, "e": extra}

        def names(a): return sorted(p["name"] for p in a.points())
        a = new(); batch = [r(1, "alpr"), r(2, "drone", extra={"id": "x", "lat": 50.5, "lon": 19.5}), r(3, "airtag", "separated"),
                            r(4, "airtag", "owner"), r(5, "phone"), r(6, "camera", conf=1), r(7, "glasses", conf=2)]
        a.feed([dict(b) for b in batch]); ok([p["name"] for p in a.points()] == ["n2"], "no fix: only the drone that says where it is")
        a.feed(batch, (50.0, 19.0, 3.0)); ok(names(a) == ["n1", "n2", "n3", "n7"], "what matters is on the map: %s" % names(a))
        ok(next(p for p in a.points() if p["name"] == "n2")["lat"] == 50.5, "a drone where it says it is")
        a.pick("C0:00:00:00:00:07", "ignore"); ok(names(a) == ["n1", "n2", "n3"], "ignored: hidden")
        a.close(); t[0] += 3600; a = new(); ok(names(a) == ["n1", "n2", "n3"] and not a.points()[0]["here"], "from the disk after a restart")
        t[0] += 90000; ok(names(a) == ["n1"], "the next day only what stays in place")
        a.feed([r(1, "alpr")]); ok(len(a.points()) == 1 and a.points()[0]["here"] and a.points()[0]["lat"] == 50.0, "heard again, same place")
        a.forget(); ok(not a.points(), "empty log, empty map"); a.close(); ok(a.points() == [], "closed")


def test_same():
    """One device with changing addresses stays one device."""
    with tempfile.TemporaryDirectory() as d:
        t = [1000.0]; path = os.path.join(d, "devices.db")

        def new(): return G.AirLog(path, clock=lambda: 1.7e9 + t[0], mono=lambda: t[0])

        def r(n, kind="phone", label="Phone", rssi=-60, name="", state="", conf=2, extra=None, x=1):
            return {"a": "40:00:00:00:%02X:%02X" % (n >> 8, n & 255), "x": x, "r": rssi, "n": name, "k": kind, "l": label, "c": conf, "s": state, "e": extra}

        def run(a, secs, *rows, pos=None):
            out = []
            for _ in range(secs): t[0] += 1; out += a.feed([dict(q) for q in rows], pos)
            return out
        A1 = r(1)["a"]
        a = new(); run(a, 30, r(1), pos=(50.0, 19.0, 3.0)); a.pick(A1, "watch"); first = a.live[A1].first; a.save(force=True)
        for k in range(2, 9): run(a, 60, r(k))                       # seven new addresses
        ok(len(a.live) == 1 and a.current(A1) == r(8)["a"], "a phone that changes its address: %d" % len(a.live))
        one = a.live[r(8)["a"]]
        ok(one.first == first and one.pos == (50.0, 19.0, 3.0) and a.picks == {one.addr: "watch"}, "keeps its history and your choice")
        ok(len(a.history()) == 1 and a.history()[0][0] == one.addr, "one row in the log"); a.close(); os.remove(path)

        a = new(); run(a, 30, r(1), r(2)); run(a, 40, r(3), r(4)); ok(len(a.live) == 4, "two equal pairs: not guessed")
        a.live.clear(); run(a, 30, r(1, rssi=-40)); run(a, 40, r(2, rssi=-85)); ok(len(a.live) == 2, "another loudness: another device")
        a.live.clear(); run(a, 30, r(1)); run(a, 40, r(1), r(2)); ok(len(a.live) == 2, "both on the air: two devices")
        a.live.clear(); run(a, 30, r(1, x=0)); run(a, 40, r(2, x=0)); ok(len(a.live) == 2, "fixed addresses are never joined")
        a.live.clear(); run(a, 30, r(1, name="Ann")); run(a, 40, r(2, name="Bob")); ok(len(a.live) == 2, "another name: another device")
        a.live.clear(); run(a, 30, r(11)); run(a, 15, r(12)); ok(len(a.live) == 1, "joined"); run(a, 3, r(11), r(12))
        ok(len(a.live) == 2 and a.current(r(11)["a"]) == r(11)["a"], "the old address is back: apart again"); a.close(); os.remove(path)

        a = new(); g = lambda n: r(n, "glasses", "Camera glasses", conf=3)
        news = [n for k in range(1, 12) for n in run(a, 300, g(k))]; ok(len(news) == 1, "glasses for an hour: one alert, not %d" % len(news))
        t[0] += 3 * 3600; ok(len(run(a, 5, g(50))) == 1, "again after a long absence"); a.close(); os.remove(path)

        lost = lambda n: r(n, "airtag", "AirTag", conf=3, state="separated"); a = new()
        run(a, 5, lost(1), lost(2)); ok(len(a.live) == 2 and len(a.history()) == 2, "two lost tags: two devices, two rows")
        # a lost tracker keeps one address for about a day, so it is never merged with an
        # equal one - joining them would silence a stranger's tag
        a.live.clear(); run(a, 40, lost(7)); run(a, 20, lost(8)); ok(len(a.live) == 2, "a quiet lost tag is not taken over by another")
        a.live.clear()
        news = (run(a, 400, lost(3), pos=(50.0, 19.0, 3.0)) + run(a, 400, lost(3), pos=(50.02, 19.0, 3.0))
                + run(a, 400, lost(3), pos=(50.04, 19.0, 3.0)))
        ok("follow" in [n[0] for n in news], "one tag at one address, several places: follow fires: %s" % [n[0] for n in news])
        a.live.clear(); run(a, 30, lost(1)); a.pick(lost(1)["a"], "ignore")
        ok(any(q[0] == lost(1)["a"] for q in a.history()), "a chosen lost tag keeps its own log row"); a.close(); os.remove(path)
        # a static-random address (C0+) does not change, so two equal ones are two phones
        a = new()
        st = lambda n: {"a": "D0:00:00:00:%02X:%02X" % (n >> 8, n & 255), "x": 1, "r": -60, "k": "phone", "l": "Phone", "c": 2}
        run(a, 30, st(1)); run(a, 20, st(2)); ok(len(a.live) == 2, "static-random addresses are not joined"); a.close(); os.remove(path)
        a = new()
        a.feed([{"a": "not-a-mac", "x": 1, "r": -50, "k": "phone", "l": "P", "c": 2}, {"a": "ZZ:00:00:00:00:00", "r": -50, "k": "phone"}])
        a.feed([r(1)]); ok(len(a.live) == 1 and a.save(force=True), "a malformed address is dropped, not crashing _changing"); a.close(); os.remove(path)

        dr = lambda n, i="D1": r(n, "drone", "Drone", conf=3, extra={"id": i, "lat": 50.0, "lon": 19.0}); a = new()
        news = run(a, 30, dr(1), dr(2)); ok(len(a.live) == 1 and len(news) == 1 and len(a.points()) == 1, "a drone with two addresses")
        p0 = a.points()[0]; a.feed([dict(r(1, "drone", "Drone", conf=3, extra={"lat": 50.5, "lon": 19.5}))])  # position only, no id
        ok(a.live[a.current(dr(1)["a"])].extra.get("id") == "D1", "the drone keeps its id across a position-only frame")
        news = run(a, 90, dr(1), dr(9, "D2")); ok(len(a.live) == 2 and len(news) == 1, "another drone"); a.close(); os.remove(path)

        a = new()
        for k in range(1, 40): a.feed([r(k)], (50.0, 19.0, 3.0)); t[0] += 700
        a.feed([r(99, name="Ann")]); rows = a.history()
        ok(len(rows) == 2 and {q[12] for q in rows} == {1, 39}, "nameless strangers share a row: %s" % [q[12] for q in rows])
        ok(rows[-1][0] == r(39)["a"] or rows[0][0] == r(39)["a"], "shown by the newest of them")
        for k in range(200, 210): a.feed([g(k)], (50.0, 19.0, 3.0)); t[0] += 700
        ok(len([p for p in a.points() if p["kind"] == "glasses"]) == 1, "one marker per place")
        a.live.clear(); w0 = time.time()
        for _ in range(60): t[0] += 1; a.feed([r(i) for i in range(int(t[0]) % 7 * 400, int(t[0]) % 7 * 400 + 400)])
        ok(time.time() - w0 < 12, "a flood costs %.0f ms a second" % ((time.time() - w0) / 60 * 1000)); print("flood: %.0f ms per batch" % ((time.time() - w0) / 60 * 1000)); a.close()


def test_damage():
    import sqlite3
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "devices.db"); t = [1000.0]
        def new(): return G.AirLog(path, clock=lambda: 1.7e9 + t[0], mono=lambda: t[0])
        def r(n, kind="device", conf=0): return {"a": "C0:00:00:%02X:%02X:%02X" % (n >> 16, n >> 8 & 255, n & 255), "x": 1, "r": -60, "k": kind, "l": "x", "c": conf}
        with open(path, "wb") as f: f.write(b"not a database at all" * 500)
        a = G.AirLog(os.path.join(d, "x.db"), clock=lambda: 1.7e9 + t[0], mono=lambda: t[0]); a.feed([r(i) for i in range(5000)])
        a.feed([dict(r(9000, "airtag", 3), s="separated", w=["na\nme"])])
        ok(len(a.live) == G.LIVE_MAX and r(9000)["a"] in a.live and a.live[r(9000)["a"]].why == ("name",), "a flood does not hide a lost tag"); a.close()
        a = new(); a.feed([r(1, "alpr", 3)]); ok(a.save(force=True) and len(a.history()) == 1, "a damaged log is replaced: %s" % a.error)
        ok(open(path + ".bad", "rb").read(5) == b"not a", "and kept aside")
        keep, G.ROWS_MAX = G.ROWS_MAX, 50
        try:
            for k in range(20):
                t[0] += 40; a.feed([r(100 + k * 100 + i) for i in range(100)])
            a.save(force=True); rows = a.history()
        finally: G.ROWS_MAX = keep
        w0 = time.time(); a.history(); ok(time.time() - w0 < 1, "fast")
        ok(sum(q[12] for q in rows) == 50 and rows[0][1] == "alpr", "a flood does not push out what was recognised"); a.close()
        for cut in (100, 5000, 9000):
            with open(path, "r+b") as f: f.seek(cut); f.write(b"\xff" * 3000)
            a = new(); a.feed([r(7)]); ok(a.save(force=True), "damaged at %d: %s" % (cut, a.error)); a.close()


def test_toys():
    """Bluetooth adult toys, from public vendor signatures. Own code, no copied tables."""
    ok(A.identify(uuids=["5a300001-0023-4bd4-bbd5-a6920e4c5653"]).kind == "toy", "Lovense service")
    ok(A.identify(uuids=["f000bb03-0451-4000-b000-000000000000"]).kind == "toy", "We-Vibe by its full UUID")
    for _ti in ("f000aa00-0451-4000-b000-000000000000", "f000ffc0-0451-4000-b000-000000000000", "12345678-0451-4000-b000-000000000000"):
        ok(A.identify(uuids=[_ti]).kind != "toy", "a Texas Instruments base UUID is NOT a toy: %s" % _ti)
    ok(A.identify(uuids=["78667579-7b48-43db-b8c5-7928a6b0a335"]).kind == "toy", "Magic Motion service")
    ok(A.identify(uuids=["d44bc439-abfd-45a2-b575-925416129600"]).kind == "toy", "Youcups service")
    f = A.identify(uuids=["88f82580-0000-01e6-aace-0002a5d5c51b"]); ok(f.kind == "toy" and f.conf == A.HIGH, "Kiiroo service, sure")
    f = A.identify("LVS-GravityABCD"); ok(f.kind == "toy" and f.conf == A.MID and "Lovense" in f.label, "Lovense by name")
    ok(A.identify("ZALO-Queen").kind == "toy" and A.identify("SayberX").kind == "toy", "by distinctive name")
    ok(A.identify("Max").kind != "toy" and A.identify("Launch").kind != "toy", "a generic name is not guessed")
    ok(not A.alarm(A.identify(uuids=["5a300001-0023-4bd4-bbd5-a6920e4c5653"])), "a toy never raises an alarm")


def test_popups():
    """A notable device pops a card once; an ordinary one does not; forget clears it."""
    with tempfile.TemporaryDirectory() as d:
        t = [1000.0]; a = G.AirLog(os.path.join(d, "x.db"), clock=lambda: 1.7e9 + t[0], mono=lambda: t[0])

        def feed(*rows, pos=None): t[0] += 1; a.feed([dict(x) for x in rows], pos); return a.pops()

        def dev(mac, kind, label, conf=3, state="", x=0):
            return {"a": mac, "x": x, "r": -60, "k": kind, "l": label, "c": conf, "s": state}
        cam = dev("02:00:00:00:00:01", "alpr", "Flock camera")
        toy = dev("02:00:00:00:01:01", "toy", "Lovense toy")
        phone = dev("40:00:00:00:00:01", "phone", "Phone", conf=2, x=1)
        owned = dev("02:00:00:00:02:01", "smarttag", "SmartTag", state="owner")
        lost = dev("02:00:00:00:03:01", "airtag", "AirTag", state="separated")
        p = feed(cam); ok(len(p) == 1 and p[0][0] == "alert" and p[0][1] == "CAMERA" and "Flock" in p[0][3], "a camera pops as an alarm: %s" % (p,))
        ok(feed(cam) == [], "the same device does not pop again")
        p = feed(toy); ok(len(p) == 1 and p[0][0] == "find" and p[0][1] == "ADULT TOY", "a toy pops as a find: %s" % (p,))
        ok(feed(phone) == [], "an ordinary phone does not pop")
        ok(feed(owned) == [], "a tag sitting with its owner does not pop")
        p = feed(lost); ok(len(p) == 1 and p[0][0] == "alert", "a lost tracker pops as an alarm")
        gl2 = dev("02:00:00:00:04:01", "glasses", "Camera glasses", conf=2)
        gl3 = dev("02:00:00:00:04:01", "glasses", "Camera glasses", conf=3)
        p = feed(gl2); ok(p and p[0][0] == "find", "glasses at MID: a quiet find")
        p = feed(gl3); ok(p and p[0][0] == "alert", "glasses now sure: re-pops louder as an alarm")
        ok(feed(gl3) == [], "but not a third time")
        a.forget(); ok(a.pops() == [] and not a.live, "forget empties the queue")
        # a device that changes its address does not pop a second time
        a2 = G.AirLog(os.path.join(d, "y.db"), clock=lambda: 1.7e9 + t[0], mono=lambda: t[0])
        g = lambda mac: {"a": mac, "x": 1, "r": -55, "k": "glasses", "l": "Camera glasses", "c": 3}
        for _ in range(30): t[0] += 1; a2.feed([g("42:00:00:00:00:01")]); a2.pops()
        for _ in range(15): t[0] += 1; a2.feed([g("42:00:00:00:00:02")])
        ok(len(a2.live) == 1 and a2.pops() == [], "a re-addressed find does not pop again"); a2.close()


def test_radio():
    """The real manager with fake child processes: who runs when."""
    import json, threading, time
    from watchdogs import proximity_manager as PM
    import wdgong_ui.backend as B
    with tempfile.TemporaryDirectory() as d:
        log = os.path.join(d, "ran")
        fake = os.path.join(d, "peer.py")
        with open(fake, "w") as f: f.write("import sys,time\nsys.stdin.read()\ntime.sleep(60)\n")
        keep = PM.PEER_SCRIPT, PM._CFG_DIR, PM.SECRET_FILE, PM.KEYS_FILE, PM.ENABLED_FILE, PM.INSTALL_SECRET_FILE, PM.subprocess.Popen
        PM.PEER_SCRIPT = fake; PM._CFG_DIR = d
        PM.SECRET_FILE, PM.KEYS_FILE, PM.ENABLED_FILE, PM.INSTALL_SECRET_FILE = (os.path.join(d, n) for n in "skei")

        def popen(args, **k):
            k.pop("cwd", None)
            if "-m" in args: args = [args[0], fake, "ADV"]
            return keep[-1](args, **k)
        PM.subprocess.Popen = popen
        p = PM.ProximityManager(os.path.join(d, "snap.json"))

        def state(): return (bool(p.proc and p.proc.poll() is None), bool(p._adv_proc and p._adv_proc.poll() is None),
                             bool(p.proc and "--devices" in p.proc.args))
        bk = B.Backend.__new__(B.Backend)
        bk._mgrs = {"prox": p}; bk._mgr = bk._mgrs.get; bk._prox_held = bk._stopping = False; bk._prox_busy = set()
        bk._prox_lock = threading.RLock(); bk._loot_lock = threading.RLock(); bk._held_t = 0.0
        bk._term = bk.set_status = lambda *a, **k: None; bk._thread = lambda f, n: f(); bk._app_dir = d
        bk._air = None; bk._air_retry = 0.0; bk._air_pref = None; bk._loot_frozen = False; bk.gps = None
        bk._air_pops = []; bk._air_popups_pref = None
        bk._wl_mgr = lambda: None; bk._notify_pulse = None; bk._ringing = ("", ""); bk._ring_proc = None; bk._air_near = bk._air_pts = (float("-inf"), [])
        bk._air_file = lambda: os.path.join(d, "cfg", "device_watch")
        try:
            with open(PM.ENABLED_FILE, "w") as f: f.write("0")
            bk.prox_autostart(); ok(state() == (True, False, True), "proximity off: listens without advertising %s" % (state(),))
            ok(not bk.prox_on() and bk.air_state()[0] == "LISTENING", "the states say so")
            bk.prox_toggle(); ok(state() == (True, True, True), "proximity on: both")
            bk.prox_pause("watch"); ok(state()[:2] == (False, False), "another Bluetooth job: silence")
            bk._air_poll(); ok(state()[:2] == (False, False), "and it stays so")
            bk.prox_resume("watch"); ok(state() == (True, True, True), "back by itself")
            bk.prox_hold(); ok(state()[:2] == (False, False), "STOP: really silent")
            bk._air_poll(); ok(state()[:2] == (False, False), "not at once")
            bk._held_t -= B.AIR_IDLE_S + 1; bk.prox_pause("ble"); bk._air_poll()
            ok(state()[:2] == (False, False), "not while something else uses Bluetooth")
            bk.prox_resume("ble"); bk._air_poll(); ok(state() == (True, False, True), "idle again: listens, no advertising")
            ok(p.status_text().startswith("PROX HOLD") and not bk.prox_on(), "proximity itself stays stopped")
            bk.air_toggle(); ok(state()[:2] == (False, False) and not bk.air_on(), "switched off by the player")
            bk._air_pref = None; ok(not bk.air_on(), "remembered")
            bk.prox_toggle(); ok(state() == (True, True, False), "proximity alone, without the device list")
            bk.air_toggle(); ok(state() == (True, True, True), "and on again")
            bk.prox_toggle(); ok(state() == (True, False, True), "proximity off, the device watch stays")

            row = {"a": "C0:00:00:00:00:01", "x": 1, "r": -60, "k": "airtag", "l": "Apple AirTag", "c": 3, "s": "separated"}

            def batch(rows, age=0.0):
                with open(p.air_path, "w") as f: json.dump({"seq": 1, "list": rows}, f)
                os.utime(p.air_path, (time.time() - age,) * 2)
            batch([row], 60); bk._air_poll(); ok(not bk.air_devices(), "a file of an earlier run is ignored")
            batch([row]); bk._air_poll()
            bk._air_near = (float("-inf"), [])
            ok(len(bk.air_devices()) == 1 and bk._notify_pulse == "emergency", "a lost tracker is announced")
            ok(bk.air_can_ring(bk.air_devices()[0]), "and may be rung")
            # ringing takes the adapter, STOP ends it at once
            tag = bk.air_devices()[0]; bk._app_dir_code = lambda: d
            os.makedirs(os.path.join(d, "watchdogs", "proximity")); helper = os.path.join(d, "watchdogs", "proximity", "ring.py")
            with open(helper, "w") as f: f.write("print('{\"result\": \"rings\"}')\n")
            bk.prox_toggle(); bk.air_ring(tag)
            ok(bk.air_ringing(tag.addr).startswith("it accepted") and not bk.air_ringing("x"), "rung: %s" % (bk._ringing,))
            ok(state() == (True, True, True) and not bk._prox_busy, "the radio is back afterwards")
            with open(helper, "w") as f: f.write("import time\ntime.sleep(30)\n")
            run = threading.Thread(target=bk.air_ring, args=(tag,)); t0 = time.time(); run.start()
            while bk._ring_proc is None and time.time() - t0 < 5: time.sleep(0.01)
            ok(state()[:2] == (False, False), "the adapter is free for it"); child = bk._ring_proc
            bk.prox_hold(); run.join(5)
            ok(child.poll() is not None and time.time() - t0 < 5 and bk.air_ringing(tag.addr) == "stopped", "STOP ends the ringing")
            ok(state()[:2] == (False, False) and bk._ring_proc is None, "and the radio is silent")
            bk.prox_toggle(); bk.prox_toggle()
            # a helper that keeps dying is started ever more rarely
            p._spawn, real = (lambda: setattr(p, "_last_spawn", now[0])), p._spawn; now = [time.time() + 1000]; n = 0
            p._kill()
            for _ in range(3600):
                now[0] += 1; before = p._last_spawn; p.tick(now[0]); n += p._last_spawn != before
            p._spawn = real; ok(n < 20, "restarts in an hour without an adapter: %d" % n); p._spawn()
            batch([dict(row, a="C0:00:00:00:00:03", s="owner")], 1); bk._air_poll()
            ok(not bk.air_can_ring(bk._air.live["C0:00:00:00:00:03"]), "not one with its owner")
            for junk in ([1, None, {"a": 5}], "x", [dict(row, r="?")]):
                batch(junk, 2 + len(junk)); bk._air_poll()
            ok(True, "junk is harmless")
        finally:
            p.shutdown()
            (PM.PEER_SCRIPT, PM._CFG_DIR, PM.SECRET_FILE, PM.KEYS_FILE, PM.ENABLED_FILE, PM.INSTALL_SECRET_FILE,
             PM.subprocess.Popen) = keep


def test_ring_answers():
    from watchdogs.proximity import ring
    ok(ring.answer(b"\2\3\0\3\0\0", ring.DULT[2]) is True, "accepted")
    ok(ring.answer(b"\2\3\0\3\1\0", ring.DULT[2]) is False, "refused")
    ok(ring.answer(b"\1\2\3\0\3\0\0", ring.FINDMY[2]) is True, "Find My form")
    ok(ring.answer(b"\2\3\1\3\0\0", ring.DULT[2]) is None and ring.answer(b"", b"\0\3") is None, "something else")


if __name__ == "__main__":
    for t in (test_trackers, test_others, test_toys, test_popups, test_drone, test_garbage, test_log, test_hunt, test_picks_events, test_places, test_points, test_same, test_damage, test_radio,
              test_ring_answers): t()
    print("air: %d checks passed" % N[0])
