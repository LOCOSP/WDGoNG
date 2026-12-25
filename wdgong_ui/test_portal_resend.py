"""Tests for the one-time re-send of sessions whose networks the portal lost,
and for batches the portal stores only in part.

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
p._upload_keys_lookup = lambda keys: ({}, {}, set(keys))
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
for late in ("2027-01-05 10:00:00", "2026-12-08 11:00:00"):      # no end; UTC-12 start
    line = "2026-12-01 08:00:00 [raw] x\n%s [tx] [1/1] %s: 9 nets\n" % (late, LATE)
    check(LATE in pending(sync(make(ALL, {"portal_sync.log": line}))), "sent " + late)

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
gap = ("2026-12-07 10:00:00 [tx] [1/2] %s: 5001 nets in 2 batches\n"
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

# 0.15.3 and 0.15.4 already used their re-send: this version offers the sessions again
root = make(json.dumps({"uploaded": [OLD, LATE, IN], "resent": ["nets-2026-12-19"]}), LOG)
check(pending(sync(root)) == [LATE, AIR, IN], "a second re-send after 0.15.4")
check(pending(sync(root)) == [LATE, AIR, IN], "applied once")


# ---- against a fake portal, through the real request / polling code ----
class Resp:
    headers = {}

    def __init__(self, status, body):
        self.status, self.body = status, json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]

    def geturl(self):
        return ""


class Portal:
    """has: keys stored in full. answer(rows) -> (job, receipt) for a new batch."""
    def __init__(self, p, answer):
        self.has, self.sent, self.answer, self.job = set(), [], answer, None
        p._open, p._api_key = self.open, "test"

    def open(self, req, timeout=30):
        body = json.loads(req.data) if req.data else {}
        if req.full_url.endswith("/api/upload-keys"):
            done = {k: 1 for k in body["keys"] if k in self.has}
            return Resp(200, {"ok": True, "done": done, "processing": {},
                              "missing": [k for k in body["keys"] if k not in done]})
        if "/upload-job/" in req.full_url:
            return Resp(200, self.job)
        key = req.get_header("X-idempotency-key")
        self.sent.append(key)
        wrap, rec = self.answer(len(self.sent))
        if not rec.get("partial") and not wrap.get("partial"):
            self.has.add(key)
        self.job = dict({"status": "done", "result": rec}, **wrap)
        return Resp(202, {"job_id": 5, "retry_after": 1})


clock = [1000.0]
M.time = type("T", (), {"time": staticmethod(lambda: clock[0]),
                        "monotonic": staticmethod(lambda: clock[0]),
                        "sleep": staticmethod(lambda s: clock.__setitem__(0, clock[0] + s))})
FULL = ({}, {"ok": True, "imported": 1, "receipt_id": 9})
PART = ({}, {"ok": True, "imported": 0, "partial": True, "retry_after": 30})


def fresh(answer, n=1, state=json.dumps({"uploaded": [], "resent": [RESEND_ID], "partial": {}})):
    root = make(state)
    rows = "".join("02:00:00:00:00:%02x,t%d,[WPA2-PSK],2026-12-20 10:00:00,6,2437,-60,"
                   "10.5,10.5,5,3,,,WIFI\n" % (i, i) for i in range(n))
    head = CSV.splitlines(True)[:2]
    (root / "loot" / IN / "wardriving.csv").write_text("".join(head) + rows)
    said = []
    p = sync(root, said)
    return root, p, Portal(p, answer), said


def run(p, root, wait=40):
    clock[0] += wait
    return p._upload_one_session(root / "loot" / IN, 0, 1)


root, p, srv, said = fresh(lambda n: FULL)
check(run(p, root) == (1, 1) and IN not in pending(p), "a full import closes the session")
p._uploaded_sessions.clear()
check(run(p, root) == (1, 0) and len(srv.sent) == 1, "a session the portal has is not sent again")
check(IN not in pending(p) and any("already has" in m for m in said), "and is closed again")

for wrap in (PART, ({"partial": True, "retry_after": 30}, {"ok": True, "imported": 0})):
    root, p, srv, said = fresh(lambda n, w=wrap: w if n == 1 else FULL)
    check(run(p, root) == (0, 0) and IN in pending(p), "a partial import stays in the queue")
    run(p, root, 0)
    check(len(srv.sent) == 1 and IN in pending(p), "retry_after is respected")
    check(run(p, root) == (1, 1) and IN not in pending(p), "and is sent again later")
    check(json.loads((root / "state.json").read_text())["partial"] == {}, "the count is dropped")

root, p, srv, said = fresh(lambda n: PART)
run(p, root), run(p, root)
q = sync(root, said)                                 # the count survives a restart
srv2 = Portal(q, lambda n: PART)
check(run(q, root)[0] == 1 and len(srv2.sent) == 1, "third partial import is the last one")
check(IN not in pending(q) and IN not in pending(sync(root)), "not offered again")
check((root / "loot" / IN / "wardriving.csv").is_file(), "the session stays on the device")
check(any("keeps refusing" in m for m in said) and all(len(m) <= 80 for m in said), "player is told")

# several batches: one refused in part does not block the others or its own limit
M.BATCH_MAX_RECORDS = 2
root, p, srv, said = fresh(lambda n: PART if n == 1 else FULL, n=5)
check(run(p, root) == (0, 2) and len(srv.sent) == 3, "the other batches still go")
check(run(p, root) == (1, 1) and len(srv.sent) == 4 and srv.sent[3] == srv.sent[0],
      "only the partial batch is sent again")
bad = []
root, p, srv, said = fresh(lambda n: FULL, n=5)
real_open = srv.open


def one_bad(req, timeout=30):                        # batch 1 always partial, batch 3 offline
    key = req.get_header("X-idempotency-key")
    if key:
        bad.append(key) if key not in bad else None
        if bad.index(key) == 2 and offline[0]:
            raise OSError("offline")
        srv.answer = lambda n: PART if bad.index(key) == 0 else FULL
    return real_open(req, timeout)


p._open, offline = one_bad, [True]
for _ in range(5):
    run(p, root)
check(srv.sent.count(bad[0]) == 3 and IN in pending(p), "refused 3 times: skipped, session open")
offline[0] = False
check(run(p, root)[0] == 1 and srv.sent.count(bad[0]) == 3 and IN not in pending(p), "then closed")
M.BATCH_MAX_RECORDS = 5000

# the recording session is never closed, but its limit holds; odd counts are ignored
root, p, srv, said = fresh(lambda n: PART)
p._active_session = lambda: IN
for _ in range(5):
    run(p, root)
check(len(srv.sent) == 3 and IN in pending(p), "active session: no endless re-send")
with open(root / "loot" / IN / "wardriving.csv", "a") as f:
    f.write(CSV.splitlines()[2].replace("test", "new") + "\n")
run(p, root)
check(len(srv.sent) == 4 and sorted(v[0] for v in p._partial[IN].values()) == [1, 3], "new data is sent")
p.forget_session(IN)
check(json.loads((root / "state.json").read_text())["partial"] == {}, "deleting drops the count")
for odd in (7, [1], {IN: 3}, {IN: {"k": "3", "b": [True, 1], "c": [-2, 1], "d": [1], "e": [1, None]}}):
    p = sync(make(json.dumps({"uploaded": [IN], "resent": [RESEND_ID], "partial": odd})))
    check(not any(p._partial.values()) and IN in p._uploaded_sessions, "odd partial value")

# ---- found in the release audit ----
from urllib.error import HTTPError

# a batch split after HTTP 413: every half has its own key, count and result
M.BATCH_SPLIT_MIN = 1
root, p, srv, said = fresh(lambda n: PART, n=4)
real_open, keys = srv.open, []


def split(req, timeout=30):
    key = req.get_header("X-idempotency-key")
    if key:
        keys.append(key) if key not in keys else None
        if keys.index(key) == 0:
            raise HTTPError(req.full_url, 413, "too large", {}, None)
        if keys.index(key) == 2 and offline[0]:
            raise OSError("offline")
    return real_open(req, timeout)


p._open, offline = split, [True]
for _ in range(5):
    run(p, root)
check(srv.sent == [keys[1]] * 3 and IN in pending(p), "first half: 3 tries although the second fails")
offline[0] = False
run(p, root), run(p, root)
check(srv.sent.count(keys[2]) == 2 and IN in pending(p), "second half has its own tries")
check(run(p, root)[0] == 1 and srv.sent.count(keys[2]) == 3, "closed after both used theirs")
M.BATCH_SPLIT_MIN = 50


def during(answer, action):
    """The action runs while the client waits for the receipt."""
    root, p, srv, said = fresh(lambda n: (action(root, p), answer)[1])
    return root, p, srv, said


# rows written before the recording ended, but after the file was read
live = [IN]
root, p, srv, said = during(FULL, lambda root, p: live.__setitem__(0, ""))
p._active_session = lambda: live[0]
run(p, root)
check(IN in pending(p), "a recording that ends during the upload stays queued")
run(p, root)
check(IN not in pending(p) and len(srv.sent) == 1, "and is closed by the next sync")

for answer in (FULL, PART):                          # deleted, its name used again
    root, p, srv, said = during(answer, lambda root, p: p.forget_session(IN))
    run(p, root)
    check(IN in pending(p) and not p._partial, "a late answer does not touch a new session")

# "done" without a receipt confirms nothing
for rec in ({}, {"message": "Job finished."}, {"ok": False, "imported": 0}):
    root, p, srv, said = fresh(lambda n, rec=rec: ({}, rec))
    srv.has = type("Never", (set,), {"add": lambda self, k: None})()
    check(run(p, root) == (0, 0) and IN in pending(p), "no receipt: %s" % rec)

# contradictory or malformed key lookup: the batch is simply sent
key = p._make_batches(p._dedup_networks(p._parse_networks(root / "loot" / IN / "wardriving.csv")),
                      [], [])[0]["key"]
for odd in ({"done": {key: 0}, "missing": [key]}, {"done": {key: 5}, "missing": [key]},
            {"done": {key: None}}, {"done": {key: True}}, {"done": {key: "5"}}, {"done": [key]},
            {"done": {key: 5}, "processing": {key: 5}}, {"done": 7}, {"missing": 7}, {"processing": {key: 0}}):
    p._open = lambda req, timeout=30: Resp(200, dict({"ok": True}, **odd))
    check(p._upload_keys_lookup([key]) == ({}, {}, {key}), "odd lookup %s" % odd)
p._open = lambda req, timeout=30: Resp(200, {"ok": True, "done": {key: 5}, "processing": {}, "missing": []})
check(p._upload_keys_lookup([key]) == ({key: 5}, {}, set()), "a clear answer is used")

# the longest retry_after counts, also after a restart; a changed clock does not block
LONG = ({"partial": True, "retry_after": 30}, {"ok": True, "imported": 0, "retry_after": 300})
root, p, srv, said = fresh(lambda n: LONG)
run(p, root), run(p, root, 60)
check(len(srv.sent) == 1, "the longer wait counts")
q = sync(root)
srv2 = Portal(q, lambda n: LONG)
run(q, root)
check(not srv2.sent, "the wait survives a restart")
run(q, root, -90000)
check(len(srv2.sent) == 1, "a clock set back does not block the batch")

# odd optional fields do not hide a partial import; an oversized answer is not read
for badges in (None, 7, {"a": 1}, [None, 3, ["x"]]):
    root, p, srv, said = fresh(lambda n: ({}, dict(PART[1], new_badges=badges)))
    run(p, root)
    check([v[0] for v in p._partial[IN].values()] == [1], "new_badges: %r" % (badges,))
M.ANSWER_MAX_BYTES = 2000
root, p, srv, said = fresh(lambda n: ({}, {"ok": True, "imported": 1, "x": "y" * 3000}))
srv.has = type("Never", (set,), {"add": lambda self, k: None})()
run(p, root)
check(IN in pending(p), "an oversized answer confirms nothing")
M.ANSWER_MAX_BYTES = 4 * 1024 * 1024

# ---- second audit round ----
for rec in ({"imported": None}, {"imported": "1"}, {"imported": True}, {"receipt_id": 0},
            {"ok": "false", "imported": 1}, {"ok": False, "partial": True}, {"idempotent_replay": "no"}):
    check(not PortalSync._is_receipt(rec), "not a receipt: %s" % rec)
for rec in ({"imported": 0}, {"receipt_id": 9}, {"receipt_id": "a1"}, {"idempotent_replay": True},
            {"ok": True, "partial": True}):
    check(PortalSync._is_receipt(rec), "a receipt: %s" % rec)
for wrap in ({"job_id": 6}, {"ok": "false"}, {"ok": False}):
    root, p, srv, said = fresh(lambda n, w=wrap: (w, FULL[1]))
    srv.has = type("Never", (set,), {"add": lambda self, k: None})()
    run(p, root)
    check(IN in pending(p), "answer about another job or not ok: %s" % wrap)
root, p, srv, said = fresh(lambda n: (dict(job_id=5, ok=True), FULL[1]))
check(run(p, root) == (1, 1), "answer about this job")
for ok in ("false", "true", 1, None):
    p._open = lambda req, timeout=30: Resp(200, {"ok": ok, "done": {key: 5}})
    check(p._upload_keys_lookup([key]) == ({}, {}, {key}), "lookup ok=%r" % ok)

# halves that were stored are never sent again, also in the recording session; the
# split is remembered, so the whole batch cannot jump over the wait of one half
M.BATCH_SPLIT_MIN = 1
root, p, srv, said = fresh(lambda n: ({}, dict(PART[1], retry_after=300)) if n == 1 else FULL, n=4)
p._active_session = lambda: IN
real_open, posts = srv.open, []


def once(req, timeout=30):
    k = req.get_header("X-idempotency-key")
    if k:
        posts.append(k)
        if len(posts) == 1:
            raise HTTPError(req.full_url, 413, "too large", {}, None)
    return real_open(req, timeout)


p._open = once
for _ in range(4):
    run(p, root)
check(len(posts) == 3 and len(set(posts)) == 3, "stored half and waiting half are left alone")
q = sync(root)
q._active_session, q._api_key, q._open = (lambda: IN), "test", once
run(q, root, 300)
check(len(posts) == 4 and posts[3] == posts[1], "after the wait only the partial half is sent")
for _ in range(3):
    run(q, root, 300)
check(len(posts) == 4 and IN in pending(q), "recording session: nothing is sent again")
q._active_session = lambda: ""
check(run(q, root)[0] == 1 and len(posts) == 4 and IN not in pending(q), "closed after the recording")
M.BATCH_SPLIT_MIN = 50


class Body:
    closed = False

    def close(self):
        self.closed = True


fp = Body()
new = M._SameOriginRedirect().redirect_request(
    M.Request("https://wdgwars.pl/a"), fp, 302, "", {}, "https://wdgwars.pl/b")
check(new.full_url.endswith("/b") and fp.closed, "a redirect body is not read")

# ---- third audit round ----
# an import that takes longer than one sync waits, then turns out partial
def slow(p, srv, seconds, last):
    """Jobs finish after `seconds`; a job of the past answers `last`."""
    born = {}

    def open_(req, timeout=30):
        if "/upload-job/" in req.full_url:
            job = int(req.full_url.rsplit("/", 1)[1])
            if clock[0] - born[job] < seconds:
                return Resp(200, {"ok": True, "job_id": job, "status": "processing", "retry_after": 2})
            return Resp(200, dict({"ok": True, "job_id": job, "status": "done"}, **last))
        key = req.get_header("X-idempotency-key")
        if key:
            srv.sent.append(key)
            born[len(srv.sent)] = clock[0]
            return Resp(202, {"job_id": len(srv.sent), "retry_after": 2})
        return srv.open(req, timeout)
    return open_


for restart in (False, True):
    root, p, srv, said = fresh(lambda n: PART)
    p._open = opener = slow(p, srv, 190, {"result": PART[1]})
    for i in range(12):
        if IN not in pending(p):
            break
        run(p, root)
        if restart:
            p = sync(root, said)
            p._open, p._api_key = opener, "test"
    check(len(srv.sent) == 3 and IN not in pending(p), "slow partial import: 3 tries, restart=%s" % restart)
    check(json.loads((root / "state.json").read_text())["jobs"] == {}, "no job left in the state")

root, p, srv, said = fresh(lambda n: FULL)
p._open = slow(p, srv, 190, {"result": FULL[1]})
run(p, root)
check(IN in pending(p) and p._jobs[IN], "slow full import: waiting")
check(run(p, root) == (1, 1) and len(srv.sent) == 1, "its receipt is booked without sending again")

for last in ({"status": "failed", "error": "x"}, {"result": {}}):        # over, nothing stored
    root, p, srv, said = fresh(lambda n: FULL)
    p._open = slow(p, srv, 190, last)
    run(p, root), run(p, root)
    check(len(srv.sent) == 2 and IN in pending(p), "a job that is over is sent again: %s" % last)
root, p, srv, said = fresh(lambda n: FULL)
p._open = slow(p, srv, 10 ** 9, {})
run(p, root), run(p, root)
check(len(srv.sent) == 1 and not p._jobs[IN], "a dead job is given up")
run(p, root)
check(len(srv.sent) == 2, "and the batch is sent again")
p.forget_session(IN)
check(IN not in p._jobs, "deleting drops the job")
for odd in (7, [1], {IN: 3}, {IN: {"a": 0, "b": True, "c": "", "d": None}}):
    p = sync(make(json.dumps({"uploaded": [IN], "resent": [RESEND_ID], "partial": {}, "jobs": odd})))
    check(not any(p._jobs.values()) and IN in p._uploaded_sessions, "odd jobs value")

# 0.15.4 wrote the state in between (no "partial" field): the sessions are offered again
root = make(json.dumps({"uploaded": [OLD, LATE, IN], "resent": [RESEND_ID]}), LOG)
check(pending(sync(root)) == [LATE, AIR, IN], "back from an older version")
p = sync(root)
p._mark_uploaded(root / "loot" / IN)
check(IN not in pending(sync(root)), "and only once")

# the XP goes with the first batch that is really sent, and only with that one
M.BATCH_MAX_RECORDS = 2
root, p, srv, said = fresh(lambda n: FULL, n=5)
sent_xp = []
real = p._post_session
p._post_session = lambda *a, **k: (sent_xp.append(k["include_xp"]), real(*a, **k))[1]
run(p, root)
check(sent_xp == [True, False, False], "XP once per session")
M.BATCH_MAX_RECORDS = 5000

# ---- fourth audit round ----
# the count and the end of the job are one write: a full disk cannot count a receipt twice
root, p, srv, said = fresh(lambda n: PART)
run(p, root)
saves, real_save = [], M.PortalSync._save_state


def spy(self):
    ok = real_save(self)
    st = json.loads((root / "state.json").read_text())
    saves.append((list(st["partial"].get(IN, {}).values())[0][0], bool(st["jobs"].get(IN))))
    return ok


M.PortalSync._save_state = spy
run(p, root)
M.PortalSync._save_state = real_save
check(saves == [(1, True), (2, False)], "partial import booked in one write: %s" % saves)

# job numbers learnt from a 409 answer and from the key lookup are remembered too
import io
root, p, srv, said = fresh(lambda n: PART)
real_open = srv.open


def busy(req, timeout=30):
    if req.get_header("X-idempotency-key"):
        raise HTTPError(req.full_url, 409, "", {}, io.BytesIO(b'{"job_id": 77}'))
    return real_open(req, timeout)


p._open = busy
run(p, root)
check(list(p._jobs[IN].values()) == [77] and IN in pending(p), "job number from a 409")
for body in (b"", b"[]", b"7", b'{"job_id": "x"}'):
    root, p, srv, said = fresh(lambda n: PART)
    p._open = lambda req, timeout=30: (_ for _ in ()).throw(
        HTTPError(req.full_url, 409, "", {}, io.BytesIO(body)))
    run(p, root)
    check(not p._jobs.get(IN) and IN in pending(p), "odd 409 body")
root, p, srv, said = fresh(lambda n: PART)
key = p._make_batches(p._dedup_networks(p._parse_networks(root / "loot" / IN / "wardriving.csv")),
                      [], [])[0]["key"]
p._open = lambda req, timeout=30: Resp(200, {"ok": True, "processing": {key: 8}, "status": "processing"})
run(p, root)
check(p._jobs[IN] == {key: 8}, "job number from the lookup")

# a sync without a connection keeps the number
p._open = lambda req, timeout=30: (_ for _ in ()).throw(OSError("offline"))
run(p, root)
check(p._jobs[IN] == {key: 8} and IN in pending(p), "offline: the job is kept")

print("portal resend: %d checks passed" % _n)
