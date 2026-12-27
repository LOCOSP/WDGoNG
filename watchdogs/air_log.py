"""Device watch: what is around, what was around, and what deserves a word.

Fed with the batches the Bluetooth helper leaves (see proximity/peer.py). Keeps the
devices heard now in memory and a small log on disk. The log says where the player has
been, so it stays on this machine: its own 0600 file, never part of an upload, and old
rows are dropped. Nothing here touches a radio."""

import logging
import math
import os
import re
import sqlite3
import time

from . import air_id

log = logging.getLogger(__name__)

HERE_S = 30.0                # not heard for this long: gone from the screen
SAVE_S = 60.0                # the log is written at most this often
KEEP_KNOWN = 30 * 86400      # recognised devices
KEEP_FIXED = 14 * 86400      # others with a fixed address
KEEP_RANDOM = 2 * 86400      # others with a changing address: mostly passers-by's phones
ROWS_MAX = 20000
LIVE_MAX = 2000
EVENTS_MAX = 500
AWAY_S = 600.0               # a watched device is announced again after this absence
AGAIN_S = 6 * 3600           # the same device is announced again after this
ALERT_GAP_S = 60.0           # at most one announcement in this time
MAP_FIXED = ("alpr", "camera")                      # stay where they are: on the map for KEEP_KNOWN
POPUP_KINDS = set(air_id.TRACKERS) | {"drone", "glasses", "alpr", "camera", "hacker", "toy"}
MAP_MOVING = ("drone", "glasses", "hacker")         # on the map for a day, so are lost trackers
MAP_DAY, MAP_MAX = 86400, 300
# One device, many addresses: phones, tags and glasses change theirs every few minutes.
JOIN_QUIET, JOIN_WAIT, JOIN_GAP, JOIN_DB, JOIN_MAX = 10.0, 40.0, 20.0, 10.0, 50
SAME_S = 1800.0              # the same kind of changing device is one visit within this
FOLLOW_S, FOLLOW_M, FOLLOW_PLACES = 15 * 60, 250.0, 3

_SCHEMA = """CREATE TABLE IF NOT EXISTS dev(
  addr TEXT PRIMARY KEY, random INTEGER, kind TEXT, label TEXT, name TEXT, state TEXT,
  conf INTEGER, first INTEGER, last INTEGER, visits INTEGER, rssi INTEGER, lat REAL, lon REAL, acc REAL);
CREATE INDEX IF NOT EXISTS dev_last ON dev(last);
CREATE INDEX IF NOT EXISTS dev_kind ON dev(kind);
CREATE TABLE IF NOT EXISTS pick(addr TEXT PRIMARY KEY, what TEXT);
CREATE TABLE IF NOT EXISTS event(id INTEGER PRIMARY KEY, at INTEGER, addr TEXT, kind TEXT,
  title TEXT, text TEXT, lat REAL, lon REAL, acc REAL);"""


_MAC = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")


def metres(a, b) -> float:
    k = math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(a[0] - b[0], (a[1] - b[1]) * k) * 111320.0


class Device:
    __slots__ = ("addr", "random", "kind", "label", "name", "state", "conf", "extra", "first", "pos_rssi",
                 "last", "seen", "rssi", "best", "pos", "hist", "places", "since", "visits", "dirty", "why", "back",
                 "born", "joined", "popped", "pop_sev")

    def __init__(self, addr, random, wall, mono):
        self.addr, self.random = addr, random
        self.kind, self.label, self.name, self.state, self.conf = "device", "", "", "", 0
        self.extra = None
        self.first = self.last = wall            # wall clock, for the log
        self.seen = self.since = mono            # monotonic: last heard / alone since
        self.rssi, self.best = -127, -127
        self.pos, self.pos_rssi = None, -127     # (lat, lon, +-m) where it was heard best
        self.hist = []                           # (monotonic, dBm), the last minute
        self.places = []                         # where a lost tracker was heard
        self.visits, self.dirty = 1, True
        self.why = ()                            # reasons for the recognition
        self.born, self.joined = mono, False     # first heard now / took over another address
        self.popped, self.pop_sev = False, ""    # has a pop-up been shown for it, at which level
        self.back = True                         # has just appeared (or come back)

    def sign(self) -> tuple:
        """What stays the same when the address changes."""
        label = self.label.split(" (")[0] if self.kind == "device" else self.label
        return self.kind, label, self.name, self.state == air_id.SEPARATED, (self.extra or {}).get("id")

    def title(self) -> str:
        return self.name or self.label or "unknown device"


class AirLog:
    def __init__(self, path, clock=time.time, mono=time.monotonic):
        self.path, self.clock, self.mono = str(path), clock, mono
        self.live = {}                           # addr -> Device
        self.error = ""
        self._db, self._closed = None, False
        self._saved = mono()
        self._told = {}                          # addr -> monotonic time of its announcement
        self._told_last = float("-inf")
        self._told_sign = {}                     # sign() of announced changing devices -> last heard
        self._pops = []                          # notable first sightings, drained by pops()
        self._popped_sign = {}                   # sign() of popped changing devices -> last shown
        self._now = {}                           # old address -> the one it goes by now
        self._drones = {}                        # Remote ID -> address (a drone may use several)
        self._gone = []                          # (old, new) address, to be changed in the log
        self.total = self._count()
        self.picks = self._load_picks()          # addr -> "watch" | "ignore"
        self._events = []                        # announcements not on the disk yet

    # -- the log ---------------------------------------------------------------
    def _open(self):
        if self._closed:
            raise sqlite3.ProgrammingError("the device log is closed")
        if self._db is None:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            os.fchmod(fd, 0o600); os.close(fd)
            try:
                self._db = self._connect()
            except sqlite3.OperationalError:     # busy, full, unreadable: try again later
                raise
            except sqlite3.DatabaseError as exc:  # damaged: keep it aside, start a new one
                log.error("device log damaged (%s), starting a new one", exc)
                os.replace(self.path, self.path + ".bad")
                for tail in ("-journal", "-wal", "-shm"):
                    if os.path.lexists(self.path + tail):
                        os.unlink(self.path + tail)
                os.close(os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
                self._db = self._connect()
        return self._db

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=2, check_same_thread=False)
        try:
            db.execute("PRAGMA journal_mode=TRUNCATE"); db.execute("PRAGMA synchronous=NORMAL")
            if db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("failed its check")
            db.executescript(_SCHEMA)
        except sqlite3.Error:
            db.close(); raise
        return db

    def _count(self) -> int:
        try:
            if os.path.exists(self.path):
                return self._open().execute("SELECT count(*) FROM dev").fetchone()[0]
        except (OSError, sqlite3.Error) as exc:
            self.error = str(exc)
        return 0

    def _load_picks(self) -> dict:
        try:
            if os.path.exists(self.path):
                return dict(self._open().execute("SELECT addr, what FROM pick"))
        except (OSError, sqlite3.Error) as exc:
            self.error = str(exc)
        return {}

    def pick(self, addr, what) -> bool:
        """The player's word on one device: "watch", "ignore" or "" (neither)."""
        try:
            db = self._open()
            with db:
                if what:
                    db.execute("INSERT OR REPLACE INTO pick VALUES(?,?)", (addr, what))
                else:
                    db.execute("DELETE FROM pick WHERE addr=?", (addr,))
        except (OSError, sqlite3.Error) as exc:
            self.error = str(exc)
            return False
        self.picks.pop(addr, None)
        if what:
            self.picks[addr] = what
        return True

    def events(self, limit=100) -> list:
        """Announcements, newest first: (at, addr, kind, title, text, lat, lon, +-m)."""
        out = list(reversed(self._events))
        try:
            if os.path.exists(self.path):
                out += self._open().execute("SELECT at, addr, kind, title, text, lat, lon, acc FROM event "
                                            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        except (OSError, sqlite3.Error) as exc:
            self.error = str(exc)
        return out[:limit]

    def history(self, limit=200) -> list:
        """The log, newest first: (addr, kind, label, name, state, first, last, visits, rssi,
        lat, lon, +-m, how many); the position is empty without a GPS fix. Nameless
        devices with a changing address cannot be told apart later, so those of one sort
        are a single row with their number; a lost tracker always has its own."""
        self.save(force=True)
        try:
            if os.path.exists(self.path):
                return self._open().execute(
                    "SELECT addr, kind, label, name, state, f, last, v, rssi, lat, lon, acc, n FROM ("
                    " SELECT *, min(first) OVER w f, sum(visits) OVER w v, count(*) OVER w n,"
                    "  row_number() OVER (PARTITION BY g ORDER BY last DESC, addr) nr FROM ("
                    "   SELECT *, CASE WHEN random AND name='' AND state<>? AND addr NOT IN (SELECT addr FROM pick)"
                    "    THEN kind || '|' || label ELSE addr END g FROM dev)"
                    " WINDOW w AS (PARTITION BY g)) WHERE nr=1 ORDER BY kind='device', last DESC LIMIT ?",
                    (air_id.SEPARATED, limit)).fetchall()
        except (OSError, sqlite3.Error) as exc:
            self.error = str(exc)
        return []

    def points(self) -> list:
        """Finds for the map, newest last: {addr, kind, name, lat, lon, last, here}. The
        place is where the player heard it best; a drone says itself where it is."""
        day, out = self.clock() - MAP_DAY, {}
        marks = ",".join("?" * len(MAP_MOVING)), ",".join("?" * len(air_id.TRACKERS))
        try:
            if os.path.exists(self.path):
                for r in self._open().execute(
                        "SELECT addr, kind, name, label, lat, lon, last, random FROM dev WHERE lat IS NOT NULL AND conf>=? "
                        "AND (kind IN (?,?) OR (last>=? AND (kind IN (%s) OR (state=? AND kind IN (%s))))) "
                        "ORDER BY last DESC LIMIT ?" % marks,
                        (air_id.MID, *MAP_FIXED, day, *MAP_MOVING, air_id.SEPARATED, *air_id.TRACKERS, MAP_MAX)):
                    out[r[0]] = {"addr": r[0], "kind": r[1], "name": r[2] or r[3], "lat": r[4], "lon": r[5],
                                 "last": r[6], "here": False, "random": r[7]}
        except (OSError, sqlite3.Error) as exc:
            self.error = str(exc)
        mono = self.mono()
        for d in self.live.values():
            out.pop(d.addr, None)                    # memory is newer than the disk
            here = mono - d.seen <= HERE_S
            pos = d.pos
            if d.kind == "drone" and here and d.extra and "lat" in d.extra and "lon" in d.extra:
                pos = (d.extra["lat"], d.extra["lon"])
            if (pos and d.conf >= air_id.MID and (d.kind in MAP_FIXED or d.kind in MAP_MOVING
                                                  or (d.kind in air_id.TRACKERS and d.state == air_id.SEPARATED))):
                out[d.addr] = {"addr": d.addr, "kind": d.kind, "name": d.title(), "lat": pos[0], "lon": pos[1],
                               "last": d.last, "here": here, "random": d.random}
        rows, seen = [], {}
        for p in sorted(out.values(), key=lambda p: -p["last"]):         # the newest first
            if self.picks.get(p["addr"]) == "ignore":
                continue
            if p["random"] and p["kind"] in MAP_MOVING and not p["here"]:
                # the same thing under an earlier address: one marker per place
                near = seen.setdefault((p["kind"], p["name"]), [])
                if any(metres((p["lat"], p["lon"]), q) < 150.0 for q in near):
                    continue
            seen.setdefault((p["kind"], p["name"]), []).append((p["lat"], p["lon"]))
            rows.append(p)
        return rows[:MAP_MAX][::-1]

    def save(self, force=False) -> bool:
        """Changed devices go to the disk; old rows go away. After an error the changes
        stay in memory and are tried again."""
        now = self.mono()
        if not force and now - self._saved < SAVE_S:
            return True
        self._saved = now
        todo = [d for d in self.live.values() if d.dirty]
        if not todo and not self._events and not self._gone:
            return True
        wall = int(self.clock())
        try:
            db = self._open()
            with db:
                for old, new in self._gone:
                    db.execute("DELETE FROM dev WHERE addr=?", (old,))
                    db.execute("UPDATE event SET addr=? WHERE addr=?", (new, old))
                db.executemany(
                    "INSERT INTO dev VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(addr) DO UPDATE SET "
                    "kind=excluded.kind, label=excluded.label, state=excluded.state, conf=excluded.conf, "
                    "name=CASE excluded.name WHEN '' THEN name ELSE excluded.name END, last=excluded.last, "
                    "visits=excluded.visits, first=min(first, excluded.first), "
                    "lat=excluded.lat, lon=excluded.lon, acc=excluded.acc, "
                    "rssi=max(rssi, excluded.rssi)",
                    [(d.addr, int(d.random), d.kind, d.label, d.name, d.state, d.conf, int(d.first),
                      int(d.last), d.visits, d.best, *(d.pos or (None,) * 3)) for d in todo])
                db.execute("DELETE FROM dev WHERE last < CASE WHEN conf>=? AND kind!='device' THEN ? "
                           "WHEN random THEN ? ELSE ? END",
                           (air_id.MID, wall - KEEP_KNOWN, wall - KEEP_RANDOM, wall - KEEP_FIXED))
                # too many (a crowd, or somebody flooding the air): recognised ones go last
                db.execute("DELETE FROM dev WHERE addr IN (SELECT addr FROM dev ORDER BY "
                           "(conf>=? AND kind!='device') DESC, last DESC LIMIT -1 OFFSET ?)",
                           (air_id.MID, ROWS_MAX))
                db.executemany("INSERT INTO event(at,addr,kind,title,text,lat,lon,acc) VALUES(?,?,?,?,?,?,?,?)",
                               self._events)
                db.execute("DELETE FROM event WHERE at < ? OR id <= (SELECT max(id) FROM event) - ?",
                           (wall - KEEP_KNOWN, EVENTS_MAX))
                self.total = db.execute("SELECT count(*) FROM dev").fetchone()[0]
            self._events, self._gone = [], []
            for d in todo:
                d.dirty = False
            self.error = ""
            return True
        except (OSError, sqlite3.Error) as exc:
            log.error("device log: %s", exc)
            self.error = str(exc)
            return False

    def _recall(self, d):
        """A device known from an earlier visit keeps its first date and name."""
        try:
            row = self._open().execute("SELECT first, name, kind, label, conf, visits, last, rssi, lat, lon, acc FROM dev WHERE addr=?",
                                       (d.addr,)).fetchone()
        except (OSError, sqlite3.Error) as exc:
            self.error = str(exc); return
        if row:
            d.first, d.name, d.kind, d.label, d.conf = row[:5]
            d.visits = row[5] + (d.last - row[6] > 1800)
            if row[8] is not None:               # the place of the best signal stays
                d.pos, d.pos_rssi = row[8:11], row[7]

    def forget(self) -> bool:
        """The player wants an empty log. What they chose to watch or ignore stays."""
        self.live.clear(); self._told.clear(); self._events = []; self._gone = []
        self._now.clear(); self._drones.clear(); self._told_sign.clear(); self._pops = []; self._popped_sign.clear()
        for junk in (self.path + ".bad",):
            try:
                os.unlink(junk)
            except OSError:
                pass
        try:
            db = self._open()
            with db:
                db.execute("DELETE FROM dev"); db.execute("DELETE FROM event")
            db.execute("VACUUM")
            self.total, self.error = 0, ""
            return True
        except (OSError, sqlite3.Error) as exc:
            self.error = str(exc)
            return False

    def close(self) -> bool:
        done = self.save(force=True)
        if self._db is not None:
            self._db.close(); self._db = None
        self._closed = True                      # its folder may be replaced by a restore
        return done

    # -- what is heard -----------------------------------------------------------
    def feed(self, batch, pos=None):
        """batch: [{a: address, x: random address?, r: dBm, n: name, k, l, c, s, e}], pos:
        (lat, lon, +-m) now or None. Returns announcements [(kind, title, text)], usually none."""
        wall, mono, news, touched = self.clock(), self.mono(), [], {}
        for b in batch:
            try:
                addr, rssi = str(b["a"]).upper()[:17], int(b["r"])
                kind, label = str(b.get("k", "device")), str(b.get("l", ""))[:60]
                conf, state = int(b.get("c", 0)), str(b.get("s", ""))
                name = "".join(ch for ch in str(b.get("n", "")) if ch.isprintable())[:32]
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if kind not in air_id.KINDS or not -127 <= rssi <= 20 or not _MAC.match(addr):
                continue                         # a malformed address must never reach _changing
            to = self._now.get(addr)
            if to is not None:
                if kind == "drone" and to in self.live:
                    addr = to                    # its second address
                else:
                    del self._now[addr]          # back again: it was another device
            d = self.live.get(addr)
            if d is None:
                if len(self.live) >= LIVE_MAX:
                    self._drop(mono, HERE_S)
                    if len(self.live) >= LIVE_MAX:
                        # a flood of addresses must not hide what matters: nobodies make room
                        spare = None if kind == "device" else next(
                            (a for a, o in self.live.items() if o.kind == "device" and a not in self.picks), None)
                        if spare is None:
                            continue
                        del self.live[spare]
                d = self.live[addr] = Device(addr, bool(b.get("x")), wall, mono)
                self._recall(d)
            d.back = d.back or mono - d.seen > AWAY_S
            if name:
                d.name = name
            # a poorer frame (many devices alternate them) never takes a recognition back
            if conf >= d.conf or (kind == d.kind and state):
                if kind != d.kind or state != d.state:
                    d.since, d.places = mono, []
                d.kind, d.label, d.conf, d.state = kind, label or d.label, max(conf, d.conf), state or d.state
                d.why = tuple("".join(ch for ch in str(w) if ch.isprintable())[:60] for w in b.get("w") or ())[:3] or d.why
            if isinstance(b.get("e"), dict):  # id and position may come in separate frames
                d.extra = {**(d.extra or {}), **b["e"]}
            ident = d.extra.get("id") if d.kind == "drone" and d.extra else None
            if ident:
                first = self.live.get(self._drones.setdefault(ident, addr))
                if first is None or first is d:
                    self._drones[ident] = addr
                else:                            # one drone sending from two addresses
                    first.last, first.seen, first.rssi, first.dirty = wall, mono, rssi, True
                    first.extra = {**(first.extra or {}), **d.extra}
                    self._absorb(first, d)
                    continue
            d.last, d.seen, d.rssi, d.dirty = wall, mono, rssi, True
            d.hist.append((mono, rssi))
            while d.hist and mono - d.hist[0][0] > 60.0:
                d.hist.pop(0)
            if pos and (d.pos is None or rssi >= d.pos_rssi):
                d.pos, d.pos_rssi = (pos[0], pos[1], pos[2] if len(pos) > 2 else None), rssi
            d.best = max(d.best, rssi)
            item = self._announce(d, pos, mono)
            touched[d] = item                    # pop it up only after _join, so a device
            if item:                             # that just changed its address is not popped twice
                news.append(item)
                if len(self._events) < EVENTS_MAX:
                    self._events.append((int(wall), d.addr) + item
                                        + (tuple(pos[:3]) + (None,) * (3 - len(pos)) if pos else (None,) * 3))
            d.back = False
        self._join(mono)
        self._drop(mono, 600.0)
        for d, item in touched.items():
            if self.live.get(d.addr) is d:       # survived the join (not merged into another)
                pop = self._pop_for(d, item, mono)
                if pop:
                    self._pops.append(pop)
        self.save(force=bool(news))
        return news

    def current(self, addr):
        """The address a device goes by now, for a card or a hunt opened earlier."""
        for _ in range(8):
            if addr in self.live or addr not in self._now:
                break
            addr = self._now[addr]
        return addr

    @staticmethod
    def _changing(d) -> bool:
        """An address the device will later swap for another: a private, changing one (first
        byte below 0xC0; 0xC0 and up is a fixed static-random address), and not a lost
        tracker - those keep one address for about a day, so an equal one is somebody else's,
        and joining them would silence a stranger's tag."""
        return (d.random and int(d.addr[:2], 16) < 0xC0
                and not (d.kind in air_id.TRACKERS and d.state == air_id.SEPARATED))

    def _join(self, mono):
        """A device fell silent and an equal one appeared at that moment, as loud as it
        was: the same device with its new address. Only when there is exactly one such
        pair; in a crowd of equal phones nobody can tell, and they stay apart."""
        if not any(self._changing(d) and not d.joined and JOIN_QUIET <= mono - d.born <= JOIN_WAIT for d in self.live.values()):
            return
        signs = {}
        for d in self.live.values():
            if self._changing(d) and mono - d.seen <= JOIN_WAIT + JOIN_GAP:
                signs.setdefault(d.sign(), []).append(d)
        for same in signs.values():
            if not 2 <= len(same) <= JOIN_MAX:
                continue
            pairs = []
            for new in same:
                if new.joined or mono - new.born > JOIN_WAIT:
                    continue
                for old in same:
                    if (old is not new and old.born < new.born and mono - old.seen >= JOIN_QUIET
                            and -2.0 <= new.born - old.seen <= JOIN_GAP
                            and abs(sum(r for _, r in old.hist[-3:]) / max(1, len(old.hist[-3:]))
                                    - sum(r for _, r in new.hist[:3]) / max(1, len(new.hist[:3]))) <= JOIN_DB):
                        pairs.append((new, old))
            for new, old in pairs:
                if (mono - new.born >= JOIN_QUIET and sum(n is new for n, _ in pairs) == 1
                        and sum(o is old for _, o in pairs) == 1):
                    self._absorb(new, old)
                    new.joined = True

    def _absorb(self, d, old):
        """`old` was the same device as `d`: one entry, one history, one choice."""
        self.live.pop(old.addr, None)
        d.first, d.visits, d.dirty = min(d.first, old.first), max(d.visits, old.visits), True
        if old.popped and not d.popped:
            d.popped, d.pop_sev = True, old.pop_sev
        d.hist = sorted(old.hist + d.hist)
        d.best = max(d.best, old.best)
        if old.pos and (d.pos is None or old.pos_rssi > d.pos_rssi):
            d.pos, d.pos_rssi = old.pos, old.pos_rssi
        if old.state == d.state:
            d.since = min(d.since, old.since)
            d.places = (old.places + [p for p in d.places if all(metres(p, q) >= FOLLOW_M for q in old.places)])[:10]
        for tail in ("", "+"):
            if old.addr + tail in self._told:
                self._told[d.addr + tail] = max(self._told.pop(old.addr + tail),
                                                self._told.get(d.addr + tail, float("-inf")))
        what = self.picks.get(old.addr)
        if what and d.addr not in self.picks and self.pick(d.addr, what):
            self.pick(old.addr, "")
        if len(self._now) > 2000:
            self._now.clear()
        self._now[old.addr] = d.addr
        self._gone.append((old.addr, d.addr))
        self._events = [e[:1] + (d.addr,) + e[2:] if e[1] == old.addr else e for e in self._events]

    def _drop(self, mono, age):
        for a in [a for a, d in self.live.items() if mono - d.seen > age and (not d.dirty or age < 600.0)]:
            del self.live[a]

    def _pop_for(self, d, item, mono):
        """One pop-up per device, when it first becomes worth showing on the screen: a
        notable kind recognised (not a tracker sitting with its owner), or anything the
        game announces (alarm, a device you watch, a tracker travelling with you). A quiet
        find that later alarms or starts following pops once more, louder. A changing
        address is matched by its signature, so the same device under a new address does
        not pop again. Returns (sev, category, label, title, why, addr) or None."""
        loud = (bool(item) and item[0] in ("tracker", "follow")) or air_id.alarm(
            air_id.Found(d.kind, d.label, d.conf, d.state, d.extra))
        sign = d.sign() if self._changing(d) and d.kind not in air_id.TRACKERS else None
        if d.popped:                             # this very device was shown; it may grow louder
            if sign is not None:
                self._popped_sign[sign] = mono
            if loud and d.pop_sev != "alert":
                d.pop_sev = "alert"
                return self._pop(d, "alert")
            return None
        if sign is not None and mono - self._popped_sign.get(sign, float("-inf")) < SAME_S:
            self._popped_sign[sign] = mono        # the same kind under a new address: already shown
            return None
        notable = (d.conf >= air_id.MID and d.kind in POPUP_KINDS
                   and not (d.kind in air_id.TRACKERS and d.state == air_id.OWNER))
        if not (notable or item):
            return None
        d.popped = True
        d.pop_sev = "alert" if loud else "find"
        if sign is not None:
            self._popped_sign[sign] = mono
            if len(self._popped_sign) > 1000:
                self._popped_sign = {k: v for k, v in self._popped_sign.items() if mono - v < SAME_S}
        return self._pop(d, d.pop_sev)

    def _pop(self, d, sev):
        return (sev, air_id.KINDS.get(d.kind, "DEVICE"), d.label or air_id.KINDS.get(d.kind, ""),
                d.title(), (d.why[0] if d.why else ""), d.addr)

    def pops(self) -> list:
        """Drain the notable first sightings since the last call, for the screen."""
        out, self._pops = self._pops, []
        return out

    def _announce(self, d, pos, mono):
        pick = self.picks.get(d.addr)
        if pick == "ignore":
            return None
        if pick == "watch" and d.back:
            return ("watched", d.title(), "a device you watch is here")
        found = air_id.Found(d.kind, d.label, d.conf, d.state, d.extra)
        if not air_id.alarm(found):
            return None
        follows = False
        if d.kind in air_id.TRACKERS and pos:
            # A lost tracker keeps its address for about a day, so hearing the same one in
            # several places means that it travels along.
            if all(metres(pos, p) >= FOLLOW_M for p in d.places) and len(d.places) < 10:
                d.places.append((pos[0], pos[1]))
            follows = len(d.places) >= FOLLOW_PLACES and mono - d.since >= FOLLOW_S
        sign = d.sign() if self._changing(d) and d.kind not in air_id.TRACKERS else None
        if sign and mono - self._told_sign.get(sign, float("-inf")) < SAME_S:
            self._told_sign[sign] = mono             # still the same visit, whatever its address
            return None
        key = d.addr + ("+" if follows else "")
        if mono - self._told.get(key, float("-inf")) < AGAIN_S:
            return None
        if not follows and mono - self._told_last < ALERT_GAP_S:
            return None                              # tried again with the next batch
        self._told[key] = self._told_last = mono
        if sign:
            self._told_sign[sign] = mono
            if len(self._told_sign) > 1000:
                self._told_sign = {k: v for k, v in self._told_sign.items() if mono - v < SAME_S}
        if len(self._told) > 5000:
            self._told = {k: v for k, v in self._told.items() if mono - v < AGAIN_S}
        if follows:
            return ("follow", d.title(), "%s without its owner travels with you" % d.label)
        if d.kind in air_id.TRACKERS:
            return ("tracker", d.title(), "%s without its owner nearby" % d.label)
        return (d.kind, d.title(), "%s nearby" % d.label)

    # -- for the screen --------------------------------------------------------------
    def around(self):
        """Devices heard in the last HERE_S, the interesting ones first, then the near ones."""
        mono, order = self.mono(), {k: i for i, k in enumerate(air_id.KINDS)}
        rows = [d for d in self.live.values() if mono - d.seen <= HERE_S]
        rows.sort(key=lambda d: (d.state != air_id.SEPARATED or d.kind not in air_id.TRACKERS,
                                 order[d.kind], -d.rssi))
        return rows

    def trend(self, addr):
        """Fox hunt: (dBm now, change in dB, word). The mean of the last 3 s against the
        8 s before; no metres, because signal strength cannot tell them."""
        d, mono = self.live.get(addr), self.mono()
        if d is None or mono - d.seen > 7.0:
            return None, 0.0, "SILENT"
        new = [r for t, r in d.hist if mono - t <= 3.0]
        old = [r for t, r in d.hist if 3.0 < mono - t <= 11.0]
        now = sum(new) / len(new) if new else float(d.rssi)
        diff = now - sum(old) / len(old) if old else 0.0
        if now >= -48:
            return now, diff, "RIGHT HERE"
        return now, diff, "WARMER" if diff >= 4 else "COLDER" if diff <= -4 else "STEADY"
