"""What is this Bluetooth LE device? Pure functions over one advertisement: no radio,
no state, no clock, so every rule can be tested with bytes.

Sources of the rules (facts only, all public):
  * Unwanted-tracker format 0xFCB2: IETF draft-ietf-dult-accessory-protocol
  * Google Find Hub frames 0xFEAA / 0x40, 0x41: Find Hub Network accessory specification
  * Apple Find My frame 0x12: Heinrich et al., "Who Can Find My Devices?" (PETS 2021);
    device-type bits as documented by the AirGuard project (TU Darmstadt)
  * Samsung 0xFD5A: Yu et al., "Privacy Analysis of Samsung's Crowd-Sourced Bluetooth
    Location Tracking System", table 12
  * Drones 0xFFFA: ASTM F3411 / ASD-STAN 4709-002 Open Drone ID
  * Company names: Nordic Semiconductor's bluetooth-numbers-database

A result says how sure it is. A company id says who made the radio, not what the thing is,
so it is a hint (LOW / MID) that raises no alarm - except for the few makers whose id is
used for one sort of product only (Luxottica glasses, Flipper)."""

import os
import struct
from collections import namedtuple

LOW, MID, HIGH = 1, 2, 3                       # confidence

# where a tracker's owner is, as far as the tracker itself says
OWNER, LEFT, SEPARATED, UNKNOWN = "owner", "left", "separated", ""

# kind: machine name; label: what the player reads; state: trackers only;
# extra: drone telemetry {"id", "lat", "lon", "alt"} or None
# why: short reasons for the player
Found = namedtuple("Found", "kind label conf state extra why", defaults=((),))

TRACKERS = ("airtag", "findmy", "smarttag", "findhub", "tile", "chipolo", "tracker")
KINDS = {                                      # order = how interesting it is on the screen
    "airtag": "TRACKER", "findmy": "TRACKER", "smarttag": "TRACKER", "findhub": "TRACKER",
    "tile": "TRACKER", "chipolo": "TRACKER", "tracker": "TRACKER",
    "drone": "DRONE", "glasses": "GLASSES", "alpr": "CAMERA", "camera": "CAMERA",
    "hacker": "HACK TOOL", "toy": "ADULT TOY", "module": "MODULE", "wdg": "PLAYER", "beacon": "BEACON",
    "audio": "AUDIO", "wearable": "WEARABLE", "phone": "PHONE", "computer": "COMPUTER",
    "input": "INPUT", "device": "DEVICE",
}

_BASE = "-0000-1000-8000-00805f9b34fb"


def short_uuid(u) -> int:
    """16-bit number of a Bluetooth SIG UUID, or -1 for a private 128-bit one."""
    u = str(u).lower()
    if len(u) == 4 or (len(u) == 36 and u.startswith("0000") and u.endswith(_BASE)):
        try:
            return int(u[-4:] if len(u) == 4 else u[4:8], 16)
        except ValueError:
            pass
    return -1


_names = None


def company(cid: int) -> str:
    """Registered name of a company id, '' if unknown."""
    global _names
    if _names is None:
        names = {}
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "ble_companies.txt"), encoding="utf-8") as f:
                for line in f:
                    code, tab, name = line.rstrip("\n").partition("\t")
                    if tab and not line.startswith("#"):
                        names[int(code, 16)] = name
        except (OSError, ValueError):
            pass
        _names = names
    return _names.get(cid, "")


def _tlvs(data: bytes):
    """Apple packs several messages into one field: type, length, value."""
    i = 0
    while i + 2 <= len(data):
        t, n = data[i], data[i + 1]
        yield t, data[i + 2:i + 2 + n], n
        i += 2 + n


def _apple(data: bytes):
    other, parts = None, list(_tlvs(data))
    if any(t == 0x07 for t, _, _ in parts):
        # headphones in use send this next to a Find My message that looks like a tag's
        state = next((SEPARATED if n == 25 == len(v) else OWNER for t, v, n in parts if t == 0x12), UNKNOWN)
        return Found("audio", "AirPods", HIGH if state else MID, state, None)
    for t, val, n in parts:
        if t == 0x12 and val:
            # 25 bytes carry the public key of a lost item; 2 bytes: its owner is around
            state = SEPARATED if n == 25 and len(val) == 25 else OWNER if n == 2 else UNKNOWN
            what = val[0] >> 4 & 3
            if what == 1:
                return Found("airtag", "AirTag", HIGH, state, None)
            if what == 2:
                return Found("findmy", "Find My tag", HIGH, state, None)
            if what == 3:
                return Found("audio", "AirPods", HIGH, state, None)
            return Found("device", "Apple device (Find My)", MID, state, None)
        if t == 0x02 and n == 21:
            other = Found("beacon", "iBeacon", HIGH, UNKNOWN, None)
    return other or Found("device", "Apple device", MID, UNKNOWN, None)


def drone(data: bytes):
    """Telemetry in one Open Drone ID advertisement (application code 0x0D), or None.
    The operator's position is in the standard too; it is a person's, so it is not read."""
    if len(data) < 3 or data[0] != 0x0D:
        return None
    msgs, body = [], data[2:]
    if body[0] >> 4 == 0xF and len(body) >= 3 and body[1] == 25:         # message pack
        msgs = [body[3 + i * 25:28 + i * 25] for i in range(min(body[2], 9))]
    else:
        msgs = [body[:25]]
    out = {}
    for m in msgs:
        if len(m) < 17:
            continue
        if m[0] >> 4 == 0 and len(m) >= 22:                              # Basic ID
            ident = m[2:22].split(b"\0")[0].decode("ascii", "ignore")
            ident = "".join(ch for ch in ident if ch.isalnum() or ch in "-_")
            if ident:
                out["id"] = ident
        elif m[0] >> 4 == 1:                                             # Location
            lat, lon = struct.unpack_from("<ii", m, 5)
            alt = struct.unpack_from("<H", m, 15)[0]
            if (lat or lon) and abs(lat) <= 900000000 and abs(lon) <= 1800000000:
                out["lat"], out["lon"] = lat / 1e7, lon / 1e7
                if alt:
                    out["alt"] = round(alt * 0.5 - 1000)
    return out


def _service_data(sd: dict):
    for u, val in sd.items():
        n, val = short_uuid(u), bytes(val)
        if n == 0xFFFA:
            got = drone(val)
            if got is not None:
                return Found("drone", "Drone", HIGH, UNKNOWN, got or None)
        elif n == 0xFCB2 and len(val) >= 2:
            return Found("tracker", "Tracker", HIGH, OWNER if val[1] & 1 else SEPARATED, None)
        elif n == 0xFEAA and val:
            # phones and earbuds use these frames too, hence not "tag"
            # type, a 20 or 32 byte identifier, and sometimes one byte of flags
            if val[0] in (0x40, 0x41) and len(val) in (21, 22, 33, 34):
                return Found("findhub", "Google Find Hub item", HIGH,
                             SEPARATED if val[0] == 0x41 else UNKNOWN, None)
            if val[0] in (0x00, 0x10, 0x20, 0x30):
                return Found("beacon", "Eddystone beacon", HIGH, UNKNOWN, None)
        elif n == 0xFD5A and val:
            # 1: just disconnected, 2: alone for 15 min, 3: for a day, 4-6: with a phone
            s = val[0] & 7
            state = LEFT if s == 1 else SEPARATED if s in (2, 3) else OWNER if 4 <= s <= 6 else UNKNOWN
            return Found("smarttag", "Samsung SmartTag", HIGH, state, None)
        elif n == 0xFEED:
            return Found("tile", "Tile", HIGH, UNKNOWN, None)
        elif n == 0xFE33:
            return Found("chipolo", "Chipolo", HIGH, UNKNOWN, None)
    return None


# company id -> (kind, label, confidence)
_MAKERS = {
    0x0D53: ("glasses", "Ray-Ban / Oakley smart glasses", HIGH),
    0x03C2: ("glasses", "Snap Spectacles", MID),
    0x01AB: ("glasses", "Meta glasses or headset", MID),
    0x058E: ("glasses", "Meta glasses or headset", MID),
    0x02F2: ("camera", "GoPro camera", MID),
    0x0C19: ("camera", "Arlo camera", MID),
    0x0870: ("camera", "Wyze device", LOW),
    0x08AA: ("camera", "DJI device", MID),
    0x0E29: ("hacker", "Flipper Zero", HIGH),
    0x0006: ("computer", "Windows device", MID),
}

# service number -> the same
_SERVICES = {
    0xFEED: ("tile", "Tile", HIGH), 0xFE33: ("chipolo", "Chipolo", HIGH),
    0xFD5F: ("glasses", "Meta glasses or headset", MID),
    0x1812: ("input", "Keyboard / mouse / pad", MID),
    0x180D: ("wearable", "Heart rate sensor", HIGH), 0x1826: ("wearable", "Fitness machine", HIGH),
    0x1816: ("wearable", "Bike sensor", HIGH), 0x1818: ("wearable", "Bike power meter", HIGH),
    0xFE2C: ("audio", "Fast Pair accessory", LOW), 0x184E: ("audio", "Bluetooth audio", MID),
    0x1853: ("audio", "Bluetooth audio", MID),
}

# name beginning (lower case) -> the same
_NAMES = (
    ("flipper ", ("hacker", "Flipper Zero", HIGH)),
    ("fs ext battery", ("alpr", "Flock camera battery", HIGH)),
    ("flock", ("alpr", "Flock camera", MID)),
    ("gopro ", ("camera", "GoPro camera", HIGH)),
    ("insta360", ("camera", "Insta360 camera", HIGH)),
    ("ray-ban", ("glasses", "Ray-Ban smart glasses", HIGH)),
    # cheap serial modules: hobby projects mostly, but card skimmers use them too
    ("hc-05", ("module", "Serial module HC-05", LOW)), ("hc-06", ("module", "Serial module HC-06", LOW)),
    ("hc-08", ("module", "Serial module HC-08", LOW)), ("jdy-", ("module", "Serial module JDY", LOW)),
)

# Raven acoustic gunshot sensors advertise several of these at once
_RAVEN = {0x3100, 0x3200, 0x3300, 0x3400, 0x3500}

# GAP appearance category -> the same
_APPEARANCE = {1: ("phone", "Phone", MID), 2: ("computer", "Computer", MID),
               3: ("wearable", "Watch", MID), 13: ("wearable", "Heart rate sensor", MID),
               15: ("input", "Input device", MID), 33: ("audio", "Speaker", MID),
               37: ("audio", "Headphones", MID)}


_VR = ("quest", "oculus")
_CARRIED = ("audio", "phone", "computer", "wearable")


# Bluetooth adult toys, from the public Buttplug device-config (facts only: vendor
# service UUIDs and advertised-name prefixes). Distinctive 128-bit services are reliable;
# names are a weaker clue. Recognising one never raises an alarm and it gets no map marker.
# vendor-OWN suffixes only - never a shared chip base. (The Texas Instruments base
# f000xxxx-0451-4000-b000-000000000000 was deliberately NOT used: countless TI SensorTags
# and dev boards share it; a We-Vibe is matched by its full UUID below instead.)
_TOY_UUID_SUFFIX = (
    "-4bd4-bbd5-a6920e4c5653",       # Lovense (the prefix varies, this tail does not)
    "-110c-478b-b74b-6f403b364a9c",  # MysteryVibe
    "-aace-0002a5d5c51b",            # Kiiroo v2 family
    "-4c16-4ba7-977a-d394920e13a3",  # Kiiroo v2.1 vibrator / OhMiBod
    "-63ec-4b7f-8ce7-712efd55b90e",  # Vorze SA
)
_TOY_UUID_FULL = ("d44bc439-abfd-45a2-b575-925416129600",       # Youcups
                  "02962ac9-e86f-4094-989d-231d69995fc2",       # Kiiroo v2
                  "f000bb03-0451-4000-b000-000000000000")       # We-Vibe (full: bb03 is theirs)
_TOY_UUID_HEAD = ("78667579",)                                   # Magic Motion
# distinctive advertised-name beginnings (generic words left out to avoid false guesses)
_TOY_NAMES = (
    ("lvs-", "Lovense toy"),
    ("smart mini vibe", "Magic Motion toy"), ("mv crescendo", "MysteryVibe toy"),
    ("vibratissimo", "Vibratissimo toy"), ("vx001_", "Youou toy"), ("aogu ble", "PrettyLove toy"),
    ("realov", "Realov toy"), ("zalo-", "Zalo toy"), ("sayberx", "SayberX toy"),
    ("love_nuts", "LoveNuts toy"), ("bodikang", "TwerkingButt"), ("twerking", "TwerkingButt"),
    ("picobong", "Picobong toy"),
    ("vorzepiston", "Vorze toy"), ("cycsa", "Vorze toy"), ("ufosa", "Vorze toy"),
    ("bach smart", "Vorze toy"), ("wb-zdb", "Muse toy"), ("wb-tdd", "Muse toy"), ("cliona", "Kiiroo toy"),
)


def _toy(low, uuids) -> "Found":
    """An adult toy, by a vendor service UUID (sure) or a distinctive name (likely)."""
    for u in uuids:
        u = str(u).lower()
        if (u in _TOY_UUID_FULL or any(u.endswith(s) for s in _TOY_UUID_SUFFIX)
                or any(u.startswith(h) for h in _TOY_UUID_HEAD)):
            return Found("toy", "Adult toy", HIGH, UNKNOWN, None)
    for start, label in _TOY_NAMES:
        if low.startswith(start):
            return Found("toy", label, MID, UNKNOWN, None)
    return None


def identify(name="", mfr=None, sdata=None, uuids=(), appearance=0) -> Found:
    """The best explanation of one advertisement. mfr: {company id: bytes}, sdata:
    {uuid: bytes}, uuids: advertised service uuids. Never raises on odd input.

    Every rule adds a clue: (origin, Found, reason). Clues of different origin that agree
    make the result surer; two traces of the same maker count once."""
    mfr, sdata = mfr or {}, sdata or {}
    low = (name or "").strip().lower()
    if low.startswith("wdg-") or any(short_uuid(u) == 0xFFF0 and len(v) == 4 for u, v in sdata.items()):
        return Found("wdg", "WDGWars player", HIGH, UNKNOWN, None, ("game beacon",))
    clues = []

    def clue(origin, found, why):
        if found is not None:
            clues.append((origin, found, why))

    clue("frame", _service_data(sdata), "its own data format")
    if 0x004C in mfr:
        clue("frame", _apple(bytes(mfr[0x004C])), "Apple data format")
    for start, what in _NAMES:
        if low.startswith(start):
            clue("name", Found(*what, UNKNOWN, None), "name '%s'" % name.strip()[:16])
    clue("service" if any(str(u).lower() in _TOY_UUID_FULL or str(u).lower().endswith(s)
                          for u in uuids for s in _TOY_UUID_SUFFIX) else "name",
         _toy(low, uuids), "an adult-toy signature")
    nums = {short_uuid(u) for u in uuids}
    if len(nums & _RAVEN) >= 2:
        clue("service", Found("alpr", "Raven acoustic sensor", MID, UNKNOWN, None), "its set of services")
    for n in sorted(nums):
        if n in _SERVICES:
            clue("maker" if n >= 0xFC00 else "service", Found(*_SERVICES[n], UNKNOWN, None), "service %04X" % n)
    for cid in mfr:
        if cid in _MAKERS:
            clue("maker", Found(*_MAKERS[cid], UNKNOWN, None), "made by %s" % (company(cid) or "%04X" % cid))
    if appearance >> 6 in _APPEARANCE:
        clue("look", Found(*_APPEARANCE[appearance >> 6], UNKNOWN, None), "says what it looks like")
    if any(w in low for w in _VR):                # the same maker ids as the camera glasses
        clues = [c for c in clues if c[1].kind != "glasses"]
        clue("name", Found("wearable", "VR headset", HIGH, UNKNOWN, None), "name '%s'" % name.strip()[:16])
    if not clues:
        maker = next((company(c) for c in mfr if company(c)), "")
        return Found("device", maker, LOW if maker else 0, UNKNOWN, None,
                     ("made by %s" % maker,) if maker else ())

    best = max(clues, key=lambda c: (c[1].conf, c[1].kind != "device"))[1]
    if best.kind == "findhub":                    # phones and earbuds join Find Hub as well
        other = [c for c in clues if c[1].kind in _CARRIED]
        if other:
            best = other[0][1]._replace(state=best.state, conf=max(MID, other[0][1].conf))
    agree = [c for c in clues if c[1].kind == best.kind]
    conf = best.conf
    if conf < HIGH and len({c[0] for c in agree}) > 1:
        conf += 1
    return best._replace(conf=conf, why=tuple(dict.fromkeys(c[2] for c in agree))[:3])


def alarm(found: Found) -> bool:
    """Worth interrupting the player: only when the device itself says what it is."""
    if found.conf < HIGH:
        return False
    if found.kind in TRACKERS:
        return found.state == SEPARATED
    return found.kind in ("drone", "glasses", "alpr", "hacker")
