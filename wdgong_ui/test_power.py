#!/usr/bin/env python3
"""Tests for the battery work: batched wardrive rewrites, frame pacing, the proximity
radio on STOP, and helpers that end with the game. No radio, no network, no window.

    python3 wdgong_ui/test_power.py
"""
import csv
import os
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT]
from watchdogs import loot_manager as LM, wigle                  # noqa: E402
from watchdogs.app_state import Network                # noqa: E402

N = 0


def ok(cond, what):
    global N
    if not cond:
        print("FAIL:", what); sys.exit(1)
    N += 1


def rows(loot):
    with open(loot._session / "wardriving.csv", encoding="utf-8", newline="") as f:
        return {r[0]: r for r in csv.reader(f) if r and r[0].count(":") == 5}


def net(i, rssi, ssid="n"):
    n = Network.__new__(Network)
    n.__dict__.update(bssid="02:00:00:00:%02X:%02X" % (i >> 8, i & 255), ssid=ssid, rssi=str(rssi),
                      channel="6", auth="WPA2", band="2.4", index=str(i), vendor="")
    return n


def test_loot():
    RS = wigle.IDX["RSSI"]
    with tempfile.TemporaryDirectory() as d:
        loot = LM.LootManager(d)
        clock = [1000.0]
        real_time = LM.time.monotonic
        LM.time.monotonic = lambda: clock[0]
        full = [0]; real_write = LM.LootManager._atomic_write_lines

        def counted(path, lines):
            full[0] += 1
            return real_write(path, lines)
        LM.LootManager._atomic_write_lines = staticmethod(counted)
        try:
            for i in range(50):
                ok(loot.save_wardriving_network(net(i, -90)), "new network saved")
            ok(len(rows(loot)) == 50, "new networks are on disk at once")
            full[0] = 0
            for step in range(1, 21):                       # 20 s of ever stronger sightings
                clock[0] += 1.0
                for i in range(50):
                    ok(loot.save_wardriving_network(net(i, -90 + step)), "stronger sighting accepted")
            ok(1 <= full[0] <= 3, "1000 stronger sightings -> at most 3 rewrites, got %d" % full[0])
            ok(not loot.save_wardriving_network(net(3, -95)), "a weaker sighting is still ignored")
            ok(loot.save_wardriving_network(net(777, -50)), "new network while rewrites wait")
            ok("02:00:00:00:03:09" in rows(loot), "and it is on disk at once")
            loot.flush_wardrive()
            r = rows(loot)
            ok(len(r) == 51 and all(int(r[net(i, 0).bssid][RS]) == -70 for i in range(50)),
               "after a flush the file holds the best sightings, one row each")
            n = full[0]; loot.flush_wardrive()
            ok(full[0] == n, "nothing new: no rewrite")

            # a disk error loses nothing: the next flush writes it
            def broken(path, lines): raise OSError("disk full")
            LM.LootManager._atomic_write_lines = staticmethod(broken)
            loot.save_wardriving_network(net(1, -40))
            ok(loot.flush_wardrive() is False, "a failed flush is reported")
            ok(int(rows(loot)[net(1, 0).bssid][RS]) == -70, "the old file is untouched")
            LM.LootManager._atomic_write_lines = staticmethod(counted)
            ok(loot.flush_wardrive() and int(rows(loot)[net(1, 0).bssid][RS]) == -40, "retried")

            # the loot database is rewritten only when a count changed
            saves = [0]; real_save = loot._save_db
            loot._save_db = lambda db: (saves.__setitem__(0, saves[0] + 1), real_save(db))
            loot.update_session_loot(); first = saves[0]
            for _ in range(5): loot.update_session_loot()
            ok(saves[0] == first, "unchanged session: database not rewritten")
            loot.save_wardriving_network(net(900, -50)); loot.update_session_loot()
            ok(saves[0] == first + 1 and loot.loot_totals["wardriving"] == 52, "changed: saved, right total")
            loot.save_wardriving_network(net(2, -30)); loot.close()
            ok(int(rows(loot)[net(2, 0).bssid][RS]) == -30, "closing the game writes what waited")
        finally:
            LM.time.monotonic = real_time
            LM.LootManager._atomic_write_lines = staticmethod(real_write)


def test_disk_full():
    """A disk that refuses writes for a while must cost nothing once it works again."""
    import json
    P = wigle.IDX["CurrentLatitude"]

    def broken(*a, **k): raise OSError("disk full")
    with tempfile.TemporaryDirectory() as d:
        loot = LM.LootManager(d)
        pos = [(0.0, 0.0, 0.0, 0.0)]; loot._gps_tag = lambda: pos[0]
        loot.save_wardriving_network(net(1, -80)); loot.update_session_loot()
        real_tmp, real_write = LM.tempfile.mkstemp, LM.LootManager._atomic_write_lines
        real_sync = LM._fsync_file
        try:
            # progress earned while the database cannot be written, same counts afterwards
            LM.tempfile.mkstemp = broken
            loot.save_xp(77); loot.save_wardriving_network(net(2, -80)); loot.update_session_loot()
            ok(loot.disk_error and loot.persist() is False, "the error is reported")
            LM.tempfile.mkstemp = real_tmp
            loot.update_session_loot()
            db = json.loads(loot._db_path.read_text())
            ok(db.get("xp") == 77 and db["totals"]["wardriving"] == 2, "XP and totals are saved once it works")
            ok(loot.persist() and not loot.disk_error, "and the error is cleared")

            # the first position of a known network does not wait
            pos[0] = (10.5, 20.5, 1.0, 1.0)
            loot.save_wardriving_network(net(1, -85))
            ok(rows(loot)[net(1, 0).bssid][P] == "10.5", "first position is on disk at once")

            # ...and after a disk error at that moment it is not lost either
            LM.LootManager._atomic_write_lines = staticmethod(broken)
            loot.save_wardriving_network(net(2, -85))
            ok(loot.persist() is False, "quitting now would lose it, and we know")
            LM.LootManager._atomic_write_lines = staticmethod(real_write)
            ok(loot.persist() and rows(loot)[net(2, 0).bssid][P] == "10.5", "saved by the retry")

            # a first name is written at once, also with a stronger signal
            hidden = net(5, -80); hidden.ssid = ""; loot.save_wardriving_network(hidden)
            loot.flush_wardrive(); loot._wd_flushed = time.monotonic()
            loot.save_wardriving_network(net(5, -40))
            ok(rows(loot)[net(5, 0).bssid][wigle.IDX["SSID"]] == net(5, 0).ssid, "first name is on disk at once")

            # a new network the disk refused: not counted, not lost, written once
            LM._fsync_file = broken
            ok(not loot.save_wardriving_network(net(3, -60)) and loot._wd_last_fail, "refused new network")
            ok(loot.disk_error and net(3, 0).bssid not in rows(loot), "no half-written row stays")
            LM._fsync_file = real_sync
            ok(loot.save_wardriving_network(net(4, -60)), "the next one is written")
            ok(loot.close() is True, "clean end")
            with open(loot._session / "wardriving.csv") as f: text = f.read()
            ok(all(text.count(net(i, 0).bssid) == 1 for i in (1, 2, 3, 4)), "every network exactly once")
        finally:
            LM.tempfile.mkstemp = real_tmp; LM._fsync_file = real_sync
            LM.LootManager._atomic_write_lines = staticmethod(real_write)


def test_first_write():
    """The very first write, or reading an existing file, fails: the file stays valid."""
    def broken(*a, **k): raise OSError("disk full")
    real = LM.LootManager._atomic_write_lines
    with tempfile.TemporaryDirectory() as d:
        loot = LM.LootManager(d); loot._gps_tag = lambda: (0.0, 0.0, 0.0, 0.0)
        path = loot._session / "wardriving.csv"
        try:
            LM.LootManager._atomic_write_lines = staticmethod(broken)
            ok(not loot.save_wardriving_network(net(1, -80)), "first network refused")
            LM.LootManager._atomic_write_lines = staticmethod(real)
            ok(loot.save_wardriving_network(net(2, -80)), "second written")
            text = path.read_text().splitlines()
            ok(wigle.is_pre_header(text[0]) and wigle.is_header(text[1]) and len(text) == 4,
               "headers and both networks are there at once")
        finally:
            LM.LootManager._atomic_write_lines = staticmethod(real)
        loot._wd_lines = None; real_load = loot._wd_load_index
        loot._wd_load_index = broken
        ok(not loot.save_wardriving_network(net(3, -80)) and loot._wd_last_fail, "unreadable file: waits")
        ok(loot.wardrive_state(net(3, 0).bssid, ["WIFI"]) == "waiting" and not loot.persist(), "and is owed")
        loot._wd_load_index = real_load
        ok(loot.persist() and set(rows(loot)) == {net(i, 0).bssid for i in (1, 2, 3)}, "merged once readable")
        ok(not loot.disk_error, "and the error is over")
        path.write_text(path.read_text().rstrip("\n")); loot._wd_lines = None
        loot.save_wardriving_network(net(4, -80))
        ok(set(rows(loot)) == {net(i, 0).bssid for i in (1, 2, 3, 4)}, "a cut-off last line is not glued to the next")
        loot.close()


def test_pace():
    try:
        import main as M
    except ImportError as exc:
        print("skipped frame pacing (%s)" % exc); return
    t = [100.0]; polls = [0]; down = [None]                  # down: time a key goes down

    def sleep(s): t[0] += s
    def poll(): polls[0] += 1
    def live(): return down[0] is not None and down[0] <= t[0]
    def wait(st, fps): M.pace_wait(st, fps, now=lambda: t[0], sleep=sleep, poll=poll, live=live)

    st = {"key": 0.0, "frame": 100.0}
    wait(st, 20); ok(abs(t[0] - 100.05) < 1e-6, "idle: 20 fps means a frame every 50 ms")
    ok(polls[0] == 3, "the keyboard is read every 1/60 s meanwhile")
    a = t[0]; wait(st, 60); ok(t[0] == a, "full rate: no waiting here")
    down[0] = a + 0.02; wait(st, 20)
    ok(t[0] - a < 0.02 + 1 / 60 + 1e-6, "a key ends the wait at once")
    n = polls[0]; a = t[0]; down[0] = None; wait(st, 20)
    ok(t[0] == a and polls[0] == n, "full rate right after a key (and its press is not polled away)")
    t[0] += M.PACE_INPUT_S; st["frame"] = t[0]; a = t[0]; wait(st, 30)
    ok(abs(t[0] - a - 1 / 30) < 1e-6, "slows down again later")
    ok(M.C(1, 2, 3) is M.C(1, 2, 3, 255) and (M.C(1, 2, 3).r, M.C(1, 2, 3, 9).a) == (1, 9), "colours are reused")


def test_prox_stop():
    try:
        import backend as B
    except ImportError as exc:
        print("skipped STOP (%s)" % exc); return

    class P:
        def __init__(self): self.enabled = self.paused = self.radio = self.devices = self.quiet = False; self.saved = None
        def wanted(self): return True
        def start(self, spawn=True): self.enabled = self.saved = True; self.paused = not spawn; self.radio = spawn
        def stop(self): self.enabled = self.saved = self.paused = self.radio = False
        def pause(self):
            if self.enabled: self.paused = True; self.radio = False
        def resume(self, quiet=False):
            if self.enabled and self.paused: self.paused = False; self.radio = True

    def make():
        bk = B.Backend.__new__(B.Backend); p = P()
        bk._mgrs = {"prox": p}; bk._prox_held = False; bk._prox_busy = set(); bk._stopping = False
        bk._held_t = 0.0; bk._air_pref = False; bk._ring_proc = None
        bk._prox_lock = threading.RLock()
        bk._term = lambda *a, **k: None; bk._mgr = bk._mgrs.get; bk._thread = lambda f, name: f()
        return bk, p
    bk, p = make(); bk.prox_autostart(); ok(p.radio, "autostart")
    bk.prox_hold(); ok(not p.radio and p.saved is True and not bk.prox_on(), "STOP silences it, the choice stays")
    bk.prox_pause("ble"); bk.prox_resume("ble"); ok(not p.radio, "the end of a Bluetooth job does not wake it")
    bk.prox_toggle(); ok(p.radio and bk.prox_on(), "the toggle turns it back on")
    bk.prox_toggle(); ok(not p.radio and p.saved is False, "and then off, remembered")
    bk, p = make(); bk.prox_hold(); bk.prox_autostart()
    ok(not p.radio and p.enabled, "STOP before a late autostart wins")
    bk.prox_toggle(); ok(p.radio, "the player can still turn it on")
    bk, p = make(); bk.prox_autostart(); bk.prox_hold(); bk.prox_pause("ble"); bk.prox_toggle()
    ok(not p.radio and p.enabled, "turned on during a BLE scan: waits for the adapter")
    bk.prox_pause("watch"); bk.prox_resume("ble"); ok(not p.radio, "two users: waits for both")
    bk.prox_resume("watch"); ok(p.radio, "and starts when the adapter is free")
    bk, p = make(); bk.prox_pause("ble"); bk.prox_autostart(); ok(not p.radio, "autostart during a BLE scan waits")
    bk.prox_resume("ble"); ok(p.radio, "then runs")
    bk, p = make(); bk._stopping = True; bk.prox_autostart(); ok(not p.enabled, "no autostart while quitting")


def test_backend_loot():
    """Counting, backup and quitting while the disk refuses writes."""
    import tarfile
    try:
        import backend as B
    except ImportError as exc:
        print("skipped backend loot (%s)" % exc); return
    P = wigle.IDX["CurrentLatitude"]

    def broken(*a, **k): raise OSError("disk full")
    with tempfile.TemporaryDirectory() as d:
        loot = LM.LootManager(d); loot._gps_tag = lambda: (10.5, 20.5, 1.0, 1.0)
        bk = B.Backend.__new__(B.Backend); xp = [0]; said = []
        bk.loot = loot; bk._loot_lock = threading.RLock(); bk._wd_seen = set(); bk.ble_devices = []
        bk._wl_mgr = lambda: None; bk._term = lambda m, *a: said.append(m); bk.set_status = said.append
        

        def gain(n): xp[0] += n; bk._xp += n; bk._xp_dirty = True
        bk.gain_xp = gain; bk.earn_badge = lambda b: None
        bk._quit_warned = None; bk._sess_err = ""; bk._badges_owed = set()
        bk._sess_recovered = 0; bk._wd_paid = set(); bk._badges = set(); bk._air = None
        bk._wd_uncounted = {}; bk._sess_retry = bk._restart_retry = 0.0; bk._xp = 5; bk._xp_dirty = False
        bk._loot_frozen = False; bk._backup_busy = False; bk._app_dir = d
        bk._user_home = lambda: d; bk._mesh_path = lambda: os.path.join(d, "mesh"); bk._thread = lambda f, n: f()

        def row(i, rssi):
            return "%s,n,[WPA2],,6,,%d,,,,,,,WIFI" % (net(i, 0).bssid, rssi)
        row14 = row(1, -70); ok(len(row14.split(",")) == len(wigle.HEADER_COLS), "test row has the right shape")
        real_sync, real_write = LM._fsync_file, LM.LootManager._atomic_write_lines
        try:
            LM._fsync_file = broken
            bk._ingest_wardrive_row(row14, False)
            ok(xp[0] == 0 and not bk._wd_seen, "a network the disk refused earns nothing yet")
            ok(bk.quit_ok() is False and bk.quit_ok() is True, "quitting warns once, then lets go")
            ok(any("NOT SAVED" in m for m in said), "with a reason")
            bk.export_userdata()
            ok(not [f for f in os.listdir(d) if f.startswith("wdgo-backup")], "no backup with old data")
            LM._fsync_file = real_sync
            ok(bk._save_all() and xp[0] == 2, "counted by the retry, without hearing it again")
            bk._ingest_wardrive_row(row14, False)
            ok(xp[0] == 2 and net(1, 0).bssid in rows(loot), "saved, and counted only once")
            ok(bk.quit_ok(), "a healthy disk quits without questions")
            LM._fsync_file = broken
            bk._ingest_wardrive_row(row(2, -70), False)
            ok(bk.quit_ok() is False, "a new error warns again")
            ok(not bk.restart_ok(), "an update waits for the disk too")
            LM._fsync_file = real_sync
            bk._ingest_wardrive_row(row(3, -70), False)
            ok((net(3, 0).bssid, "WIFI") in bk._wd_seen and (net(2, 0).bssid, "WIFI") not in bk._wd_seen,
               "each network counts by its own write")
            bk._restart_retry = 0.0; ok(bk.restart_ok(), "and restarts once it is saved")

            # the multi-card monitor hands over every sighting only once
            stamp = {"pos": (11.5, 21.5, 1.0, 1.0), "seen": LM.datetime(2020, 1, 2, 3, 4, 5), "guard": lambda: True}
            LM._fsync_file = broken
            ok(bk._ingest_wardrive_row(row(7, -70), False, stamp=stamp) == "failed", "monitor: refused")
            LM._fsync_file = real_sync
            ok(bk._save_all() and rows(loot)[net(7, 0).bssid][P] == "11.5"
               and rows(loot)[net(7, 0).bssid][wigle.IDX["FirstSeen"]] == "2020-01-02 03:04:05",
               "monitor: saved later with the original time and place")
            bk.loot = None; bk.ensure_session = lambda: None; before = xp[0]
            bk._ingest_wardrive_row(row(8, -70), False); ok(xp[0] == before, "no session, no XP")
            bk.loot = loot

            # progress without a session survives a disk error
            real_open = B.os.fsync
            bk.loot = None; bk._app_dir = os.path.join(d, "fresh"); bk._xp = 50; bk._xp_dirty = True
            B.os.fsync = broken
            bk._badges = set(); B.Backend.earn_badge(bk, "wardriver")
            ok(not bk._save_xp() and bk._xp_dirty and bk.quit_ok() is False, "refused, still owed, quit warns")
            B.os.fsync = real_open
            ok(bk.quit_ok(), "saved by the retry")
            db = LM.json.loads(open(os.path.join(d, "fresh", "loot", "loot_db.json")).read())
            ok(db["xp"] == 50 and db["badges"] == ["wardriver"], "XP and badge are there")
            bk.loot = loot; bk._app_dir = d; bk._xp = 82; bk._xp_dirty = True
            bk._ingest_wardrive_row(row(1, -40), False)
            bk.export_userdata()
            tgz = [f for f in os.listdir(d) if f.startswith("wdgo-backup")]
            with tarfile.open(os.path.join(d, tgz[0])) as t:
                name = [n for n in t.getnames() if n.endswith("wardriving.csv")][0]
                ok(b",-40," in t.extractfile(name).read(), "the backup holds the newest sighting")
                db = LM.json.loads(t.extractfile("loot/loot_db.json").read())
                ok(db["xp"] == 82, "and the newest XP")
            # a restore must not throw away what the disk refuses
            LM._fsync_file = broken; bk._game_restart = False
            bk._ingest_wardrive_row(row(9, -70), False); said.clear()
            bk.import_userdata()
            ok(bk.loot is loot and not bk._game_restart and not bk._loot_frozen
               and any("could not be saved first" in m for m in said), "restore refuses: %s" % said)
            LM._fsync_file = real_sync; bk.import_userdata()
            ok(bk._game_restart and bk.loot is None, "and works once saved: %s" % said)
            undo = os.path.join(d, "loot.pre-restore", loot._session.name, "wardriving.csv")
            ok(net(9, 0).bssid in open(undo).read(), "the undo copy holds the newest network")
            # a file replaced while it is being archived stays whole
            import io
            f = os.path.join(d, "grow"); open(f, "w").write("a" * 100); buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w", dereference=True) as t:
                real_add = t.addfile

                def swap(info, fh):
                    open(f + "2", "w").write("b" * 999); os.replace(f + "2", f); real_add(info, fh)
                t.addfile = swap; B._tar_file(t, f, "grow")
            buf.seek(0); ok(tarfile.open(fileobj=buf).extractfile("grow").read() == b"a" * 100, "whole file")
        finally:
            LM._fsync_file = real_sync; LM.LootManager._atomic_write_lines = staticmethod(real_write)
            loot.close()


def test_snapshot():
    """The proximity snapshot is read only from a regular file of ours, never blocking."""
    from watchdogs.proximity import snapfile as F
    d = F.runtime_dir(); st = os.stat(d)
    ok(st.st_uid == os.geteuid() and not st.st_mode & 0o077, "private directory")
    with tempfile.TemporaryDirectory() as t:
        f = os.path.join(t, "snap"); open(f, "w").write('{"a": 1}')
        ok(F.read_json(f)[0] == {"a": 1}, "reads our file")
        pipe = os.path.join(t, "pipe"); os.mkfifo(pipe)
        link = os.path.join(t, "link"); os.symlink(f, link)
        big = os.path.join(t, "big"); open(big, "w").write(" " * (F.MAX_BYTES + 1))
        for bad in (pipe, link, big, t):
            t0 = time.time()
            try: F.read_json(bad); refused = False
            except (OSError, ValueError): refused = True
            ok(refused and time.time() - t0 < 1, "refuses %s at once" % os.path.basename(bad))
        os.chmod(t, 0o755); ok(not F._private(t), "a directory open to others is not private")


def test_orphans():
    """The real helpers, with the radio libraries faked, end when their parent is killed."""
    fake = r'''
import sys, types, asyncio, os
class Any(types.ModuleType):
    def __getattr__(self, n):
        if n.startswith("__"): raise AttributeError(n)
        return Fake
class Fake:
    SYSTEM = READ = None
    def __init__(self, *a, **k): pass
    def __call__(self, *a, **k): return a[0] if a and callable(a[0]) else self
    def __getattr__(self, n):
        if n.startswith("__"): raise AttributeError(n)
        return Fake()
    async def start(self): pass
    async def stop(self): pass
    async def connect(self): return self
    async def introspect(self, *a): return None
    def get_proxy_object(self, *a): return self
    def get_interface(self, *a): return self
    def export(self, *a): pass
    def unexport(self, *a): pass
    async def call_register_advertisement(self, *a): pass
    async def call_unregister_advertisement(self, *a): pass
for m in ("bleak", "dbus_fast", "dbus_fast.aio", "dbus_fast.service", "dbus_fast.constants"):
    sys.modules[m] = Any(m)
def deco(*a, **k): return lambda f: f
sys.modules["dbus_fast.service"].dbus_property = deco
sys.modules["dbus_fast.service"].method = deco
sys.modules["dbus_fast.service"].ServiceInterface = type("SI", (), {"__init__": lambda s, *a: None})
import runpy
sys.path.insert(0, os.getcwd())
what = sys.argv.pop(1)
if what.endswith(".py"): sys.argv[0] = what; runpy.run_path(what, run_name="__main__")
else: runpy.run_module(what, run_name="__main__")
'''
    with tempfile.TemporaryDirectory() as d:
        shim = os.path.join(d, "shim.py"); open(shim, "w").write(fake)
        peer = os.path.join(ROOT, "watchdogs", "proximity", "peer.py")
        parent = r'''
import subprocess, sys, time
P = []
for args, text in ((%r, '{"secret": "test", "know": {}}\n'), (%r, "test\n")):
    p = subprocess.Popen([sys.executable] + args, stdin=subprocess.PIPE, cwd=%r,
                         stdout=open(%r, "a"), stderr=subprocess.STDOUT)
    p.stdin.write(text.encode()); p.stdin.close(); P.append(p)
time.sleep(3)
print(" ".join(str(p.pid) for p in P if p.poll() is None), flush=True)
time.sleep(60)
''' % ([shim, peer, "--scan-only", "--config-stdin", "--window", "1"],
            [shim, "watchdogs.proximity.dbus_adv", "--secret-stdin"], ROOT, os.path.join(d, "log"))
        g = subprocess.Popen([sys.executable, "-c", parent], stdout=subprocess.PIPE, text=True)
        pids = [int(x) for x in g.stdout.readline().split()]
        log = open(os.path.join(d, "log")).read()
        ok(len(pids) == 2, "both helpers run while the game runs\n" + log[-1500:])
        # one more, whose game was gone before it even started
        env = dict(os.environ, WDG_GAME_PID="999999")
        late = subprocess.run([sys.executable, shim, peer, "--scan-only", "--config-stdin"], env=env, cwd=ROOT,
                              input='{"secret": "test", "know": {}}\n', text=True, capture_output=True, timeout=15)
        ok(late.returncode == 0, "a helper that starts after the game is gone ends at once")
        g.kill(); g.wait()
        end = time.time() + 8
        while time.time() < end and any(_alive(p) for p in pids):
            time.sleep(0.2)
        left = [p for p in pids if _alive(p)]
        for p in left: os.kill(p, 9)
        ok(not left, "both end by themselves after the game is killed")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


def test_round4():
    """The cases of the third audit: late writers, damaged files, XP owed, backups."""
    import json, tarfile
    try:
        from watchdogs import wigle
        import wdgong_ui.backend as B
    except Exception as exc:
        print("skipped round 4 (%s)" % exc); return
    I = wigle.IDX
    A1, A2, A3 = "AA:00:00:00:00:01", "AA:00:00:00:00:02", "AA:00:00:00:00:03"

    def broken(*a, **k): raise OSError(28, "No space left on device")

    def broken_ro(*a, **k): raise OSError(30, "Read-only file system")

    def raw(mac, rssi, name="n", typ="WIFI"): return "%s,%s,[WPA2],,6,,%d,,,,,,,%s" % (mac, name, rssi, typ)

    def disk(path):
        with open(os.path.join(str(path), "wardriving.csv"), encoding="utf-8", newline="") as f:
            return {r[0]: r for r in csv.reader(f) if len(r) == 14 and r[0] != "MAC"}

    def backend(d, loot=None):
        bk = B.Backend.__new__(B.Backend); bk.said = []
        bk.loot = loot; bk._loot_lock = threading.RLock(); bk._wd_seen = set(); bk._wd_paid = set()
        bk.ble_devices = []; bk._wl_mgr = lambda: None; bk.gps = None
        bk._term = lambda m, *a: bk.said.append(m); bk.set_status = bk.said.append
        bk._quit_warned = None; bk._sess_err = ""; bk._badges_owed = set(); bk._sess_recovered = 0
        bk._wd_uncounted = {}; bk._sess_retry = float("inf"); bk._restart_retry = 0.0
        bk._xp = 0; bk._xp_dirty = False; bk._badges = set(); bk._air = None
        bk._loot_frozen = bk._backup_busy = False; bk._app_dir = d; bk._game_restart = False
        bk._user_home = lambda: d; bk._thread = lambda f, n: f()
        return bk

    def backups(d): return sorted(f for f in os.listdir(d) if f.startswith("wdgo-backup"))
    sync, write, load = LM._fsync_file, LM.LootManager._atomic_write_lines, LM.LootManager._wd_load_index
    try:
        # 5: progress from before the first session, a passing read error, a broken file
        with tempfile.TemporaryDirectory() as d:
            bk = backend(d); bk.gain_xp(50); bk.earn_badge("skywatch")
            ok(bk._save_xp(), "saved without a session")
            lm = LM.LootManager(d)
            ok(lm.load_xp() == 50 and lm.load_badges() == {"skywatch"}, "the first session keeps XP and badges")
            lm.close()
            db = json.load(open(os.path.join(d, "loot", "loot_db.json")))
            ok(db["xp"] == 50 and db["badges"] == ["skywatch"] and db["version"] == 2, "on the disk too")
            real = open

            def eio(p, *a, **k):
                if str(p).endswith("loot_db.json"): raise OSError(5, "I/O error")
                return real(p, *a, **k)
            LM.open = eio
            try:
                LM.LootManager(d); ok(False, "an unreadable database must stop the session")
            except OSError: ok(True, "")
            finally: del LM.open
            ok(json.load(open(os.path.join(d, "loot", "loot_db.json")))["xp"] == 50, "and is left alone")
            with open(os.path.join(d, "loot", "loot_db.json"), "wb") as f: f.write(b'{"xp": 50, \xff')
            LM.LootManager(d).close()
            ok(open(os.path.join(d, "loot", "loot_db.json.bad"), "rb").read().startswith(b'{"xp": 50'),
               "a broken database is kept aside")

        # 3: a record cut off by a power loss, in every place
        whole = wigle.row16(A1, "caf\u00e9, \"x\"", "[WPA2]", "2026-01-01 10:00:00", 6, -70, 1.5, 2.5, 3, 4).encode()
        for cut in range(1, len(whole)):
            with tempfile.TemporaryDirectory() as d:
                lm = LM.LootManager(d); lm._gps_tag = lambda: (10.5, 20.5, 1.0, 1.0)
                lm._backup_stop = True; os.sync, old_sync = (lambda: None), os.sync
                try:
                    p = lm._session / "wardriving.csv"
                    p.write_bytes((wigle.PRE_HEADER + wigle.HEADER).encode() + whole[:cut])
                    lm.append_wardrive_wigle(raw(A2, -60)); lm.append_wardrive_wigle(raw(A3, -61))
                    got = disk(lm._session)
                    ok(A2 in got and A3 in got and lm.persist(), "cut at %d: later rows are whole" % cut)
                    ok((A1 in got) == (cut == len(whole) - 1), "cut at %d: only a whole record stays" % cut)
                    if A1 not in got:
                        ok((lm._session / "wardriving.csv.damaged").read_bytes() == whole[:cut] + b"\n", "kept aside")
                finally: os.sync = old_sync

        with tempfile.TemporaryDirectory() as d:
            lm = LM.LootManager(d); lm._gps_tag = lambda: (10.5, 20.5, 1.0, 1.0); bk = backend(d, lm)
            # 4: the first name and time survive a stronger hidden sighting while unreadable
            def unreadable(*a): raise OSError(5, "I/O error")
            LM.LootManager._wd_load_index = unreadable
            now = LM.datetime
            t1, t2 = now(2026, 1, 1, 10), now(2026, 1, 1, 11)
            lm.append_wardrive_observed(raw(A1, -80, "home"), (1.0, 2.0, 3.0, 4.0), t1)
            lm.append_wardrive_observed(raw(A1, -60, ""), (1.1, 2.0, 3.0, 4.0), t2)
            lm.append_wardrive_observed(raw(A2, -60, ""), (1.0, 2.0, 3.0, 4.0), t1)
            lm.append_wardrive_observed(raw(A2, -80, "late"), (1.0, 2.0, 3.0, 4.0), t2)
            for i in range(50): lm.append_wardrive_observed(raw("BB:00:00:00:00:%02X" % i, -60), None, t1)
            LM.LootManager._wd_load_index = load
            calls = []
            LM.LootManager._atomic_write_lines = staticmethod(lambda *a: (calls.append(1), write(*a)))
            LM._fsync_file = lambda *a, **k: (calls.append(1), sync(*a, **k))
            ok(lm.flush_wardrive() and len(calls) == 2, "the queue is one write: %d" % len(calls))
            LM.LootManager._atomic_write_lines = staticmethod(write); LM._fsync_file = sync
            got = disk(lm._session)
            ok(got[A1][I["SSID"]] == "home" and got[A1][I["RSSI"]] == "-60" and "10:00" in got[A1][I["FirstSeen"]],
               "first name and time, best signal: %s" % got[A1])
            ok(got[A2][I["SSID"]] == "late" and got[A2][I["RSSI"]] == "-60", "a later name fills in")

            # 7: one reward for one network, whichever path hears it
            class N: bssid = A3; ssid = "n"; auth = "WPA2"; channel = "6"; rssi = "-70"
            LM._fsync_file = broken
            bk._scan_found(A3, "WIFI", 2, lambda l: l.save_wardriving_network(N)); ok(bk._xp == 0, "not on the disk: nothing")
            LM._fsync_file = sync
            bk._ingest_wardrive_row(raw(A3, -65), False); bk._save_all(); ok(bk._xp == 2, "one reward: %d" % bk._xp)
            bk._scan_found(A3, "WIFI", 2, lambda l: l.save_wardriving_network(N)); ok(bk._xp == 2, "not again by a scan")
            M = "AA:00:00:00:00:04"; N.bssid = M
            bk._scan_found(M, "WIFI", 2, lambda l: l.save_wardriving_network(N)); ok(bk._xp == 4, "a scan pays at once")
            bk._ingest_wardrive_row(raw(M, -60), False)
            ok(bk._xp == 4 and (M, "WIFI") in bk._wd_seen, "wardrive lists it, without paying twice")

            # 8: the second quit is a consent to the same loss only
            LM._fsync_file = broken
            bk._ingest_wardrive_row(raw("AA:00:00:00:00:05", -60), False); ok(not bk.quit_ok(), "first quit warns")
            LM._fsync_file = sync; ok(lm.flush_wardrive(), "the disk recovers")
            LM._fsync_file = broken_ro
            bk._ingest_wardrive_row(raw("AA:00:00:00:00:06", -60), False)
            ok(not bk.quit_ok(), "new data and another error: warned again")
            ok(bk.quit_ok(), "and then let go")
            LM._fsync_file = sync; ok(bk._save_all(), "saved")

            # 6: the first write of the export fails, the next one passes
            LM._fsync_file = broken; bk._ingest_wardrive_row(raw("AA:00:00:00:00:07", -60), False)
            LM._fsync_file = sync; xp = bk._xp; n = [0]

            def once(*a):
                n[0] += 1
                if n[0] == 1: raise OSError(28, "No space left on device")
                return write(*a)
            LM.LootManager._atomic_write_lines = staticmethod(once)
            ok(bk._save_all() and bk._xp == xp + 2 and lm.load_xp() == bk._xp, "nothing owed when it says saved")
            LM.LootManager._atomic_write_lines = staticmethod(write)

            # 9: a name the restore refuses is left out, 11: and the file is synced first
            bk._mesh = {}; bk._mc_region = "eu"; bk._save_mesh_settings()
            ok(json.load(open(os.path.join(d, B.MESH_SETTINGS_NAME))) == {"mc_region": "eu"}, "mesh settings saved")
            open(os.path.join(d, "loot", "bad\\name"), "w").close()
            order = []; real_fsync, real_replace = os.fsync, os.replace
            os.fsync = lambda fd: (order.append("sync"), real_fsync(fd))[1]
            os.replace = lambda a, b: (order.append("publish " + os.path.basename(str(b))), real_replace(a, b))[1]
            try: bk.export_userdata()
            finally: os.fsync, os.replace = real_fsync, real_replace
            at = next(i for i, o in enumerate(order) if o.startswith("publish wdgo-backup"))
            ok(order[at - 1] == "sync" and order[at + 1] == "sync", "synced before and after publishing")
            name = backups(d)[-1]
            with tarfile.open(os.path.join(d, name)) as t: names = t.getnames()
            ok(not any("\\" in x for x in names) and any("bad" in m and "NOT in" in m for m in bk.said), "left out, and said so")

            # 1 + 2: restore. A sighting that waited for the lock finds no session
            undo = os.path.join(d, "loot.pre-restore"); os.mkdir(undo); open(os.path.join(undo, "precious"), "w").close()
            sess = lm._session.name; before = disk(lm._session)
            bk._ingest_wardrive_row(raw("AA:00:00:00:00:08", -60), False)
            real_persist, k = LM.LootManager.persist, [0]

            def second_fails(self):
                k[0] += 1
                return real_persist(self) if k[0] == 1 else False
            LM.LootManager.persist = second_fails
            bk.import_userdata(); LM.LootManager.persist = real_persist
            ok(os.path.exists(os.path.join(undo, "precious")) and bk.loot is lm and not bk._game_restart,
               "a cancelled restore keeps the old undo copy")
            real_close = LM.LootManager.close; late = []

            def closing(self):
                r = real_close(self)
                late.append(threading.Thread(target=bk._ingest_wardrive_row, args=(raw(A1, -10), False)))
                late[0].start(); return r
            LM.LootManager.close = closing
            bk.import_userdata(); LM.LootManager.close = real_close; late[0].join()
            ok(bk.loot is None and bk._game_restart, "restored: %s" % bk.said[-1])
            ok(disk(os.path.join(d, "loot", sess)) == before, "exactly the backup, no late write")
            ok("AA:00:00:00:00:08" in disk(os.path.join(undo, sess)), "the newest data is in the undo copy")
            ok(not os.path.exists(undo + ".old"), "the older undo copy is gone after the success")
            ok(not lm.append_wardrive_wigle(raw(A1, -5)), "a closed session refuses writes")

        # 9: mesh settings alone can be moved to another machine
        with tempfile.TemporaryDirectory() as d:
            bk = backend(d); bk._mesh = {"stack": "x"}; bk._mc_region = "us"; bk._save_mesh_settings()
            bk.export_userdata(); os.remove(os.path.join(d, B.MESH_SETTINGS_NAME)); bk.import_userdata()
            ok(json.load(open(os.path.join(d, B.MESH_SETTINGS_NAME)))["mc_region"] == "us", "mesh only: %s" % bk.said)
    finally:
        LM._fsync_file = sync; LM.LootManager._wd_load_index = load
        LM.LootManager._atomic_write_lines = staticmethod(write)


if __name__ == "__main__":
    for t in (test_loot, test_disk_full, test_first_write, test_pace, test_prox_stop, test_backend_loot, test_snapshot, test_orphans, test_round4):
        t()
    print("power: %d checks passed" % N)
