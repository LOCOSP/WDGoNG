"""Tests for the one-time re-send of sessions whose networks the portal lost.

Run: python3 wdgong_ui/test_portal_resend.py   (no network, temp folders only)
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from wdgong_ui import portal_sync as M
from wdgong_ui.portal_sync import RESEND_ID, PortalSync

M._load_secrets_conf = dict                 # never read this machine's secrets.conf

_n = 0
def check(cond, msg):
    global _n
    assert cond, "FAIL: " + msg
    _n += 1


CSV = ("WigleWifi-1.6,appRelease=1\n"
       "MAC,SSID,AuthMode,FirstSeen,Channel,Frequency,RSSI,CurrentLatitude,"
       "CurrentLongitude,AltitudeMeters,AccuracyMeters,RCOIs,MfgrId,Type\n"
       "02:00:00:00:00:01,test,[WPA2-PSK],2026-12-20 10:00:00,6,2437,-60,"
       "10.5,10.5,5,3,,,WIFI\n")
OLD, LATE, IN, AIR, GONE = ("2026-11-01_10-00-00", "2026-12-01_10-00-00",
                            "2026-12-21_10-00-00", "2026-12-20_09-00-00",
                            "2026-12-22_10-00-00")


def make(state, logs=None):
    root = Path(tempfile.mkdtemp())
    for name in (OLD, LATE, IN):
        (root / "loot" / name).mkdir(parents=True)
        (root / "loot" / name / "wardriving.csv").write_text(CSV)
    (root / "loot" / AIR).mkdir()
    (root / "loot" / AIR / "adsb_aircraft.csv").write_text("x\n")
    if state is not None:
        (root / "state.json").write_text(state)
    for name, text in (logs or {}).items():
        (root / name).write_text(text)
    return root


def sync(root, said=None):
    return PortalSync(version="0", loot_base=root / "loot", state_path=root / "state.json",
                      active_session=lambda: "",
                      log=lambda m, k: said.append(m) if said is not None else None)


def pending(p):
    return [d.name for d in p._pending_sessions()]


ALL = json.dumps({"uploaded": [OLD, LATE, IN, AIR, GONE]})
LOG = {"portal_sync.log":
       "2026-11-01 12:00:00 [tx] [1/1] %s: 9 nets\n"
       "garbage \xff line\n"
       "2026-12-20 12:00:00 [tx] [1/2] %s: 6001 nets, 3 aircraft in 2 batches\n"
       "2026-12-20 12:00:09 [tx] [2/2] %s: 4 aircraft\n" % (OLD, LATE, AIR)}

said = []
root = make(ALL, LOG)
p = sync(root, said)
check(pending(p) == [LATE, IN], "older session sent in the period and one recorded in it")
check(len(said) == 2 and "2 session(s)" in said[1], "the player is told once")
check(all(len(m) <= 80 for m in said), "messages fit a console line")
st = json.loads((root / "state.json").read_text())
check(st["resent"] == [RESEND_ID] and set(st["uploaded"]) == {OLD, AIR}, "state saved")

p._post_session = lambda *a, **k: {"ok": True, "imported": 1, "receipt_id": 1}
for name in (LATE, IN):
    p._upload_one_session(root / "loot" / name, 0, 1)
check(pending(p) == [], "sent again")
p._reload_config()
check(pending(p) == [] and pending(sync(root)) == [], "never repeated, also after a restart")

check(pending(sync(make(ALL, {"portal_sync.log.1": LOG["portal_sync.log"], "portal_sync.log": ""})))
      == [LATE, IN], "rotated log is read")
ROT = {"portal_sync.log.1": "2026-12-22 08:00:00 [raw]   <- HTTP 200\n", "portal_sync.log": ""}
check(pending(sync(make(ALL, ROT))) == [OLD, LATE, IN], "rotated past the start: all with networks")
check(pending(sync(make(ALL))) == [OLD, LATE, IN], "no log: all with networks")
check(pending(sync(make(ALL, {"portal_sync.log": "2026-12-25 08:00:00 [raw] x\n"})))
      == [OLD, LATE, IN], "a log that starts too late: all with networks")
check(pending(sync(make(ALL, {"portal_sync.log.1": LOG["portal_sync.log"]})))
      == [OLD, LATE, IN], "current log missing: all with networks")
root = make(ALL)
os.mkfifo(root / "portal_sync.log")
check(pending(sync(root)) == [OLD, LATE, IN], "a special file is not opened")
root = make(ALL, LOG)
os.chmod(root / "portal_sync.log", 0)
check(os.geteuid() == 0 or pending(sync(root)) == [OLD, LATE, IN], "unreadable log: all with networks")
for late in ("2026-12-25 13:33:00", "2026-12-19 04:29:00"):      # UTC+14 end, UTC-12 start
    line = "2026-12-01 08:00:00 [raw] x\n%s [tx] [1/1] %s: 9 nets\n" % (late, LATE)
    check(LATE in pending(sync(make(ALL, {"portal_sync.log": line}))), "time zone " + late)

# a failed save changes nothing and is retried
root, said = make(ALL, LOG), []
real, M.os.replace = os.replace, lambda *a: (_ for _ in ()).throw(OSError(28, "No space left"))
p = sync(root, said)
check(pending(p) == [] and (root / "state.json").read_text() == ALL, "failed save: old state kept")
check(len(said) == 1 and "No space left" in said[0], "failed save is reported")
M.os.replace = real
check(pending(sync(root)) == [LATE, IN], "retried on the next start")

check(sorted(f.name for f in root.iterdir()) == ["loot", "portal_sync.log", "state.json"],
      "no temporary files left")

# batches sent days apart (device asleep in between); the next sync run is separate
gap = ("2026-12-17 10:00:00 [tx] [1/2] %s: 5001 nets in 2 batches\n"
       "2026-12-20 10:00:00 [raw]   -> sending 1 nets, 1 KB, key 00000000\n"
       "2026-12-20 10:00:01 [raw] [2/2] %s: no GPS data\n" % (LATE, OLD))
check(pending(sync(make(ALL, {"portal_sync.log": gap}))) == [LATE, IN], "a late batch counts")
gap = ("2026-12-01 10:00:00 [tx] [1/1] %s: 9 nets\n"
       "2026-12-01 10:00:05 [ok] WDGWars: done 1/1 session(s), +9 networks\n"
       "2026-12-20 10:00:00 [tx] WDGWars: nothing new to upload.\n" % LATE)
check(pending(sync(make(ALL, {"portal_sync.log": gap}))) == [IN], "a finished run ends the session")

# a read error on the CSV still puts the session back
real, M.Path.is_file = M.Path.is_file, lambda self: (_ for _ in ()).throw(OSError(5, "EIO")) \
    if self.name == "wardriving.csv" else real(self)
root = make(ALL)
sync(root)
M.Path.is_file = real
check({OLD, LATE, IN} <= set(pending(sync(root))), "a read error does not skip a session")

# a confirmation that could not be saved is kept and saved later
root = make(ALL, LOG)
p = sync(root)
real, M.os.replace = os.replace, lambda *a: (_ for _ in ()).throw(OSError(30, "Read-only"))
p._mark_uploaded(root / "loot" / LATE)
p._reload_config()
check(pending(p) == [IN], "unsaved confirmation survives a reload")
M.os.replace = real
p._reload_config()
check(pending(p) == [IN] and pending(sync(root)) == [IN], "and is saved once possible")

# mode is kept; an unreadable state is never overwritten
root = make(ALL, LOG)
os.chmod(root / "state.json", 0o600)
sync(root)
check((root / "state.json").stat().st_mode & 0o777 == 0o600, "file mode kept")
if os.geteuid():
    root = make(ALL, LOG)
    os.chmod(root / "state.json", 0)
    p = sync(root)
    p._mark_uploaded(root / "loot" / IN)
    os.chmod(root / "state.json", 0o644)
    check((root / "state.json").read_text() == ALL, "unreadable state is not overwritten")
    check(pending(sync(root)) == [LATE, IN], "and is used again once readable")

# another server is not affected
M._load_secrets_conf = lambda: {"WARDRIVE_API_URL": "https://example.org/api/upload/"}
root = make(ALL, LOG)
check(pending(sync(root)) == [], "private server: nothing is re-sent")
M._load_secrets_conf = dict
check(pending(sync(root)) == [], "nor after switching servers")

# odd but readable state
check(pending(sync(make(json.dumps({"uploaded": [OLD, LATE, IN, AIR, 7], "resent": None}), LOG)))
      == [LATE, IN], "a stray value does not block the re-send")
root = make(json.dumps({"uploaded": IN}))
check(pending(sync(root)) == [OLD, LATE, AIR, IN], "a wrong type is treated as damaged")

# a reload during an upload must not undo a confirmation; deleting keeps the marker
root = make(ALL, LOG)
p = sync(root)
p._uploading = True
p._uploaded_sessions.add(LATE)
p._reload_config()
check(LATE in p._uploaded_sessions, "reload during an upload keeps confirmations")
p._uploading = False
p.forget_session(OLD)
p._mark_uploaded(root / "loot" / "deleted-meanwhile")
st = json.loads((root / "state.json").read_text())
check("deleted-meanwhile" not in st["uploaded"], "a late confirmation of a deleted session")
check(OLD not in st["uploaded"] and st["resent"] == [RESEND_ID], "forget_session")

root = make(None)
p = sync(root)
check(pending(p) == [OLD, LATE, AIR, IN], "fresh install: everything pending as before")
p._mark_uploaded(root / "loot" / IN)
check(IN not in pending(sync(root)), "fresh install never re-sends")

root = make("{broken")
p = sync(root)
check((root / "state.json").read_text() == "{broken", "damaged state is not overwritten at start")
p._mark_uploaded(root / "loot" / IN)
check(IN not in pending(sync(root)), "damaged state: confirmed once, never re-sent")
check((root / "state.json.bad").read_text() == "{broken", "damaged original is kept")
root = make("{broken")
M.os.replace = lambda *a: (_ for _ in ()).throw(OSError(28, "No space left"))
p = sync(root)
M.os.replace = real
p._mark_uploaded(root / "loot" / IN)
check((root / "state.json").read_text() == "{broken", "no copy possible: original is not overwritten")

print("portal resend: %d checks passed" % _n)
