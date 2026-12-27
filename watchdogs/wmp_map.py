"""WMP offline vector maps for the NG map view.

Installed packs live in <game dir>/maps/wmp/<id>/ (pack.json + the WMPR1 / WMPL1 / WMPT1
files). Blocks are read and turned into GPU meshes ONCE, in worker threads (numpy, zstd,
shapely release the GIL for the heavy parts); every frame only draws the cached meshes with
the game's own projection (geo2scr): pixel = (ox, oy) + (kx, ky) * (lon - lon0, lat - lat0).

Mesh vertices are local (lon, lat) offsets from the block corner (float32 is exact enough
inside one block). Lines are extruded to a constant PIXEL width in the vertex shader from a
direction (texcoord) and side * half-width (normal.x * normal.y); fills have no extrusion.

Only the render thread touches GL. Nothing here writes outside maps/wmp/ (the mesh cache).
"""
import json
import math
import os
import re
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

PREC = 25
WORLD = float(1 << PREC)
MAGIC_R = b"WMPR1\0\0\0"
MAGIC_T = b"WMPT1\0\0\0"
IDX_DT = np.dtype([("bi", "u1"), ("bz", "u1"), ("bx", "<u4"), ("by", "<u4"), ("off", "<u8"), ("len", "<u4")])
ALG = 2                                         # mesh cache algorithm version (bump = old cache ignored)
CACHE_MAX = 1 << 30                             # on-disk mesh cache cap (oldest files go first)

# ---- look (Offline Nav palette, docs: fable-maps-ux-spec) ----
def _c(h, a=1.0):
    h = h.lstrip("#"); return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(round(a * 255)))

LAND = _c("#0e1622")
AREA_COL = {0: _c("#0b2a44"), 1: _c("#0b1a13", .55), 2: _c("#0b160f", .55), 3: _c("#0a1014", .55),
            4: _c("#12140c", .55), 5: _c("#0c1c14", .5)}           # water, forest, grass, farmland, sand, green
AREA_ORDER = (3, 2, 4, 1, 5, 0)                                     # painter order, water last
SHORE = _c("#155e79")
LINE_STYLE = {0: (_c("#155e79"), 1.0), 1: (_c("#155e79"), .75), 2: (_c("#155e79"), .5),
              3: (_c("#8a4bd6", .8), .75), 4: (_c("#8a4bd6", .5), .5)}   # river canal stream country region
BLD_FILL, BLD_LINE = _c("#101c2b", .85), _c("#1c9fb0", .55)
# roads: band -> (core colour, core half-width px); band B sub 0 ferry, 3 rail
ROAD = {0: (_c("#6cf9ff"), 1.1), 1: (_c("#27d6e6"), 1.0), 2: (_c("#159fb0"), .9), 3: (_c("#175866"), .8), 4: (_c("#175866"), .7)}
RAIL, FERRY = _c("#4a4f6a"), _c("#155e79")
GLOW = (0.0, 229 / 255.0, 1.0)
MAP_DIM = 60                                                        # veil under the game markers
# labels: place kind -> (from z, size px, colour); kinds city town suburb village quarter neighbourhood hamlet isolated
PLACE_STYLE = {0: (6.0, 18, _c("#7ffcff")), 1: (9.0, 16, _c("#7ffcff")), 2: (12.0, 15, _c("#3aa7b8")),
               3: (12.0, 15, _c("#7ffcff", .85)), 4: (14.0, 15, _c("#3aa7b8")), 5: (15.0, 15, _c("#3aa7b8"))}
STREET_Z, STREET_COL, STREET_PX = 15.0, _c("#7ffcff", .9), 15
HALO_COL = _c("#02060a")
LABEL_MAX, STREET_MAX, LABEL_EVERY = 64, 24, 0.15
LABEL_CPS = list(range(32, 127)) + list(range(160, 0x250)) + list(range(0x370, 0x400)) + list(range(0x400, 0x530))

# ---- levels: role -> (block zoom, first z, last z) ----
ROAD_BANDS = [(0, 6, 3.0), (1, 8, 7.0), (2, 10, 10.0), (3, 12, 12.0), (4, 12, 13.0)]   # bi, bz, from z
AREA_LV = [("area.L0", 5, 3.0, 8.0), ("area.L1", 8, 8.0, 12.0), ("area.L2", 11, 12.0, 99.0)]
LINE_LV = [("line.L1", 8, 8.0, 12.0), ("line.L2", 11, 12.0, 99.0)]
BLD_Z, BLD_LINE_Z = 14.0, 15.0
MAX_WANT = 700                                   # blocks of one role in one view (else: too far out)
LEAD_FRAMES = 10                                 # prefetch look-ahead: centre delta x this many updates
TEXT_MAX_BYTES = 32 << 20                         # cap on a decompressed text sub-block (bomb guard)
TEXT_MAX_LABELS = 500000                          # sanity cap on labels per sub-block


# ------------------------------------------------------------------ codec
def _unvarint(b, count):
    b = np.asarray(b, np.uint8)
    if count == 0:
        return np.zeros(0, np.uint64), 0
    ends = np.nonzero(b < 128)[0][:count]
    used = int(ends[-1]) + 1
    b = b[:used].astype(np.uint64)
    starts = np.concatenate([[0], ends[:-1] + 1])
    lens = ends - starts + 1
    shifts = (np.arange(used) - np.repeat(starts, lens)).astype(np.uint64) * np.uint64(7)
    vals = (b & np.uint64(127)) << shifts
    return np.add.reduceat(vals, starts).astype(np.uint64), used


def _unzigzag(u):
    u = u.astype(np.int64)
    return (u >> 1) ^ -(u & 1)


def decode_block(bz, bx, by, raw):
    """decompressed block bytes -> (xs, ys, n, sub, flags) (same as wmp_store.decode_block)."""
    raw = np.frombuffer(raw, np.uint8)
    head, used = _unvarint(raw, 6)
    npc = int(head[0]); pos = used; st = []
    for L in (int(v) for v in head[1:]):
        st.append(raw[pos:pos + L]); pos += L
    hdr, _ = _unvarint(st[0], npc)
    n = (hdr >> np.uint64(7)).astype(np.int64)
    sub = ((hdr >> np.uint64(4)) & np.uint64(7)).astype(np.int64)
    flags = (hdr & np.uint64(15)).astype(np.int64)
    dsx = _unzigzag(_unvarint(st[1], npc)[0]); dsy = _unzigzag(_unvarint(st[2], npc)[0])
    m1 = n - 1; nvd = int(m1.sum())
    dvx = _unzigzag(_unvarint(st[3], nvd)[0]); dvy = _unzigzag(_unvarint(st[4], nvd)[0])
    shift = PREC - bz
    dpos = np.cumsum(m1) - m1
    if nvd:
        span_x = np.where(m1 > 0, np.add.reduceat(dvx, np.minimum(dpos, nvd - 1)), 0)
        span_y = np.where(m1 > 0, np.add.reduceat(dvy, np.minimum(dpos, nvd - 1)), 0)
    else:
        span_x = np.zeros(npc, np.int64); span_y = np.zeros(npc, np.int64)
    prev_x = np.concatenate([[0], np.cumsum(span_x)[:-1]]); prev_y = np.concatenate([[0], np.cumsum(span_y)[:-1]])
    stx = (bx << shift) + np.cumsum(dsx) + prev_x
    sty = (by << shift) + np.cumsum(dsy) + prev_y
    tot = int(n.sum()); pst = np.cumsum(n) - n
    inc_x = np.zeros(tot, np.int64); inc_y = np.zeros(tot, np.int64)
    vpos = np.repeat(pst + 1, m1) + (np.arange(nvd) - np.repeat(dpos, m1))
    inc_x[vpos] = dvx; inc_y[vpos] = dvy
    inc_x[pst] = stx - np.concatenate([[0], (stx + span_x)[:-1]])
    inc_y[pst] = sty - np.concatenate([[0], (sty + span_y)[:-1]])
    return np.cumsum(inc_x), np.cumsum(inc_y), n, sub, flags


def merc(lon, lat):
    lat = np.clip(lat, -85.05112878, 85.05112878)
    x = (np.asarray(lon, float) + 180.0) / 360.0 * WORLD
    s = np.sin(np.radians(lat))
    y = (0.5 - np.log((1 + s) / (1 - s)) / (4 * math.pi)) * WORLD
    return x, y


def unmerc(x, y):
    lon = np.asarray(x, float) / WORLD * 360.0 - 180.0
    lat = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * np.asarray(y, float) / WORLD))))
    return lon, lat


# ------------------------------------------------------------------ pack files
class BlockFile:
    """One WMPR1 (or WMPT1) file: header index as a sorted numpy table, thread-safe pread."""

    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDONLY)
        try:
            magic = os.pread(self.fd, 8, 0)
            if magic == MAGIC_R:
                prec, n = struct.unpack("<II", os.pread(self.fd, 8, 8)); hdr = 16
                if prec != PREC:
                    raise ValueError("%s: precision %d" % (path, prec))
            elif magic == MAGIC_T:
                n, = struct.unpack("<I", os.pread(self.fd, 4, 8)); hdr = 12
            else:
                raise ValueError("%s: not a WMP file" % path)
            size = os.fstat(self.fd).st_size
            # bound the index count by the file BEFORE reading it, so a corrupt
            # header can't trigger a multi-GB allocation in pread.
            if n < 0 or hdr + n * IDX_DT.itemsize > size:
                raise ValueError("%s: short index" % path)
            raw = os.pread(self.fd, n * IDX_DT.itemsize, hdr)
            if len(raw) != n * IDX_DT.itemsize:
                raise ValueError("%s: short index" % path)
            idx = np.frombuffer(raw, IDX_DT)
            if n and int((idx["off"].astype(np.uint64) + idx["len"]).max()) > size:
                raise ValueError("%s: index points past the end" % path)
            key = (idx["bi"].astype(np.uint64) << np.uint64(56)) | (idx["bx"].astype(np.uint64) << np.uint64(28)) \
                | idx["by"].astype(np.uint64)
            order = np.argsort(key, kind="stable")
            self.key = key[order]; self.idx = idx[order]
        except BaseException:
            os.close(self.fd); self.fd = -1              # never leak the fd on a bad file
            raise

    def close(self):
        if getattr(self, "fd", -1) >= 0:
            try: os.close(self.fd)
            except OSError: pass
            self.fd = -1

    @staticmethod
    def _k(bi, bx, by):
        return (int(bi) << 56) | (int(bx) << 28) | int(by)

    def entries(self, bi, bx, by):
        k = np.uint64(self._k(bi, bx, by))
        a = int(np.searchsorted(self.key, k, "left")); b = int(np.searchsorted(self.key, k, "right"))
        return self.idx[a:b]

    def keys_in(self, bi, bx0, bx1, by0, by1):
        """existing (bx, by) of band bi inside the rectangle (inclusive)."""
        out = []
        for bx in range(bx0, bx1 + 1):
            a = int(np.searchsorted(self.key, np.uint64(self._k(bi, bx, by0)), "left"))
            b = int(np.searchsorted(self.key, np.uint64(self._k(bi, bx, by1)), "right"))
            if b > a:
                sl = self.idx[a:b]
                out.extend(zip(sl["bx"].tolist(), sl["by"].tolist()))
        return out

    def read(self, e):
        return os.pread(self.fd, int(e["len"]), int(e["off"]))


class Pack:
    def __init__(self, folder):
        self.folder = folder
        with open(os.path.join(folder, "pack.json"), encoding="utf-8") as f:
            self.meta = json.load(f)
        # id/release feed the on-disk cache path, so keep them to a safe charset
        # (a hand-copied or downloaded pack.json is not trusted to be path-clean)
        def _slug(s, dflt):
            s = re.sub(r"[^A-Za-z0-9._-]", "_", str(s))[:64].strip("._-")
            return s or dflt
        self.id = _slug(self.meta.get("id", os.path.basename(folder)), "pack")
        self.release = _slug(self.meta.get("release", "?"), "0")
        self.files = {}
        for fe in self.meta.get("files", []):
            if not isinstance(fe, dict):
                continue
            role, name = fe.get("role"), fe.get("name")
            # role/name may be any JSON type in an untrusted pack.json: require str
            if (not isinstance(role, str) or not isinstance(name, str) or not role or not name
                    or "/" in name or "\\" in name or role.startswith("manifest")):
                continue
            p = os.path.join(folder, name)
            if os.path.isfile(p) and os.path.getsize(p) == int(fe.get("bytes", -1)):
                try:
                    self.files[role] = BlockFile(p)
                except (OSError, ValueError):
                    pass


def find_packs(app_dir):
    base = os.path.join(app_dir, "maps", "wmp")
    packs = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return packs
    for name in names:
        d = os.path.join(base, name)
        if name.startswith(".") or name == "cache" or not os.path.isfile(os.path.join(d, "pack.json")):
            continue
        try:
            p = Pack(d)
            if p.files:
                packs.append(p)
        except (OSError, ValueError):
            pass
    packs.sort(key=lambda p: int(p.meta.get("continent_priority", 9)))
    return packs


# ------------------------------------------------------------------ mesh building (worker threads)
def _block_origin(bz, bx, by):
    span = 1 << (PREC - bz)
    lon0, lat0 = unmerc(np.array([bx * span], float), np.array([(by + 1) * span], float))
    lon1, lat1 = unmerc(np.array([(bx + 1) * span], float), np.array([by * span], float))
    return float(lon0[0]), float(lat0[0]), float(lon1[0]), float(lat1[0])


class Geo:
    """Growing vertex arrays for one mesh: pos (x, y, 0), dir (texcoord), ext (side, halfw, 0), rgba."""

    def __init__(self):
        self.p, self.d, self.e, self.c = [], [], [], []

    def fill(self, tri, col):                          # tri: (3T, 2) local lon/lat
        if len(tri) == 0: return
        m = len(tri)
        self.p.append(np.column_stack([tri, np.zeros(m)]).astype(np.float32))
        self.d.append(np.zeros((m, 2), np.float32)); self.e.append(np.zeros((m, 3), np.float32))
        self.c.append(np.tile(np.array(col, np.uint8), (m, 1)))

    def lines(self, a, b, halfw, col, noglow=None):    # segments a->b (S, 2); halfw scalar or (S,)
        S = len(a)
        if S == 0: return
        P = np.stack([a, a, b, a, b, b], 1).reshape(-1, 2)
        D = np.repeat(b - a, 6, 0)
        side = np.tile(np.array([-1, 1, 1, -1, 1, -1], np.float32), S)
        hw = np.repeat(np.broadcast_to(np.asarray(halfw, np.float32), (S,)), 6)
        self.p.append(np.column_stack([P, np.zeros(len(P))]).astype(np.float32))
        self.d.append(D.astype(np.float32))
        ng = np.zeros(len(P), np.float32) if noglow is None else np.repeat(np.asarray(noglow, np.float32), 6)
        self.e.append(np.column_stack([side, hw, ng]).astype(np.float32))
        cc = np.asarray(col, np.uint8)
        self.c.append(np.repeat(cc, 6, 0) if cc.ndim == 2 else np.tile(cc, (len(P), 1)))

    def arrays(self):
        if not self.p: return None
        return (np.concatenate(self.p), np.concatenate(self.d), np.concatenate(self.e), np.concatenate(self.c))


def _segments(lon, lat, n, keep=None):
    """polyline vertices -> segment endpoints a, b (no segment across two pieces); keep(i) filters."""
    if len(lon) < 2: return np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0, int)
    st = np.cumsum(n) - n
    ok = np.ones(len(lon) - 1, bool)
    ends = st + n - 1
    ok[ends[ends < len(lon) - 1]] = False
    piece = np.repeat(np.arange(len(n)), n)[:-1]
    i = np.nonzero(ok)[0]
    if keep is not None:
        i = i[keep[i]]
    return np.column_stack([lon[i], lat[i]]), np.column_stack([lon[i + 1], lat[i + 1]]), piece[i]


def _triangulate(shapely, rings_xy, ring_poly, ring_n):
    """vectorised: flat ring coords (V,2) + per-ring polygon id -> triangles (3T, 2)."""
    if len(ring_n) == 0: return np.zeros((0, 2))
    ring_id = np.repeat(np.arange(len(ring_n)), ring_n)
    rings = shapely.linearrings(rings_xy, indices=ring_id)
    polys = shapely.polygons(rings, indices=ring_poly)
    bad = ~shapely.is_valid(polys)
    if bad.any():
        polys[bad] = shapely.make_valid(polys[bad])
    tri = shapely.constrained_delaunay_triangles(polys)
    parts = shapely.get_parts(tri)
    parts = parts[shapely.get_type_id(parts) == 3]
    c = shapely.get_coordinates(parts)
    if c.size == 0: return np.zeros((0, 2))
    return c.reshape(-1, 4, 2)[:, :3, :].reshape(-1, 2)


def _rings(xs, ys, n, fl, lon0, lat0, bz, bx, by, sel):
    """selected rings -> local coords, polygon ids (exterior starts a polygon), and
    shoreline segments that are NOT on the block's cut edge."""
    st = np.cumsum(n) - n
    rid = np.nonzero(sel)[0]
    if rid.size == 0: return None
    lens = n[rid]
    vi = np.repeat(st[rid], lens) + (np.arange(int(lens.sum())) - np.repeat(np.cumsum(lens) - lens, lens))
    lon, lat = unmerc(xs[vi], ys[vi]); lon -= lon0; lat -= lat0
    ext = (fl[rid] & 1) == 0
    pid = np.cumsum(ext) - 1
    good = pid >= 0                                   # a hole before any exterior is dropped
    return lon, lat, lens, pid, good, xs[vi], ys[vi]


def build_area(f, bz, bx, by, shapely):
    """area block -> one Geo (land rect, fills in painter order, water shore lines)."""
    e = f.entries(0, bx, by)
    if len(e) == 0: return None
    lon0, lat0, lon1, lat1 = _block_origin(bz, bx, by)
    g = Geo()
    w, h = lon1 - lon0, lat1 - lat0
    g.fill(np.array([[0, 0], [w, 0], [w, h], [0, 0], [w, h], [0, h]], float), LAND)
    import zstandard
    dz = zstandard.ZstdDecompressor()
    xs, ys, n, sub, fl = _concat([decode_block(int(x["bz"]), bx, by, dz.decompress(f.read(x))) for x in e])
    shift = PREC - bz; bx0, by0 = bx << shift, by << shift; span = 1 << shift
    for kind in AREA_ORDER:
        r = _rings(xs, ys, n, fl, lon0, lat0, bz, bx, by, sub == kind)
        if r is None: continue
        lon, lat, lens, pid, good, rx, ry = r
        if not good.all():
            keepv = np.repeat(good, lens)
            lon, lat, rx, ry = lon[keepv], lat[keepv], rx[keepv], ry[keepv]; lens, pid = lens[good], pid[good]
        g.fill(_triangulate(shapely, np.column_stack([lon, lat]), pid, lens), AREA_COL[kind])
        if kind == 0:                                   # shoreline, minus the block's cut edges
            on_edge = lambda X, Y: (X == bx0) | (X == bx0 + span) | (Y == by0) | (Y == by0 + span)
            nn = len(lon)
            if nn > 1:
                cut = on_edge(rx[:-1], ry[:-1]) & on_edge(rx[1:], ry[1:]) & ((rx[:-1] == rx[1:]) | (ry[:-1] == ry[1:]))
                a, b, _ = _segments(lon, lat, lens, ~cut)
                g.lines(a, b, 0.75, SHORE)
    return g


def build_lines(f, bz, bx, by):
    e = f.entries(0, bx, by)
    if len(e) == 0: return None
    import zstandard
    dz = zstandard.ZstdDecompressor()
    xs, ys, n, sub, fl = _concat([decode_block(int(x["bz"]), bx, by, dz.decompress(f.read(x))) for x in e])
    lon0, lat0, _, _ = _block_origin(bz, bx, by)
    lon, lat = unmerc(xs, ys); lon -= lon0; lat -= lat0
    a, b, piece = _segments(lon, lat, n)
    k = sub[piece]
    cols = np.array([LINE_STYLE.get(int(v), LINE_STYLE[0])[0] for v in range(5)], np.uint8)
    hws = np.array([LINE_STYLE.get(int(v), LINE_STYLE[0])[1] for v in range(5)], np.float32)
    k = np.clip(k, 0, 4)
    g = Geo(); g.lines(a, b, hws[k], cols[k])
    return g


def build_bld(f, bz, bx, by, shapely):
    e = f.entries(0, bx, by)
    if len(e) == 0: return None
    import zstandard
    dz = zstandard.ZstdDecompressor()
    xs, ys, n, sub, fl = _concat([decode_block(int(x["bz"]), bx, by, dz.decompress(f.read(x))) for x in e])
    lon0, lat0, _, _ = _block_origin(bz, bx, by)
    r = _rings(xs, ys, n, fl, lon0, lat0, bz, bx, by, np.ones(len(n), bool))
    if r is None: return None
    lon, lat, lens, pid, good, _, _ = r
    fill = Geo(); fill.fill(_triangulate(shapely, np.column_stack([lon, lat]), np.arange(len(lens)), lens), BLD_FILL)
    line = Geo(); a, b, _ = _segments(lon, lat, lens); line.lines(a, b, 0.5, BLD_LINE)
    return fill, line


ROAD_FULL_LOD = 14                               # from this z on: the stored geometry as is


def build_roads(f, bi, bz, bx, by, lod, shapely=None):
    e = f.entries(bi, bx, by)
    if len(e) == 0: return None
    import zstandard
    dz = zstandard.ZstdDecompressor()
    xs, ys, n, sub, fl = _concat([decode_block(int(x["bz"]), bx, by, dz.decompress(f.read(x))) for x in e])
    lon0, lat0, _, _ = _block_origin(bz, bx, by)
    lon, lat = unmerc(xs, ys); lon -= lon0; lat -= lat0
    if shapely is not None and lod < ROAD_FULL_LOD and len(n):
        # zoomed out: ramps go below z9; the pieces (cut at every junction) of one class are
        # glued back into long lines (GEOS line_merge) below z11, then Douglas-Peucker to
        # ~0.4 px at this level - all vectorised in GEOS
        tol = 0.4 * 360.0 / (256.0 * (1 << max(0, lod)))
        if lod < 9:
            links = {0: (1, 3), 1: (2, 5)}.get(bi, ())
            keep = ~np.isin(sub, links)
            if not keep.all():
                sel = np.repeat(keep, n); lon, lat = lon[sel], lat[sel]; n = n[keep]; sub = sub[keep]
        ls = shapely.linestrings(np.column_stack([lon, lat]), indices=np.repeat(np.arange(len(n)), n))
        if lod < 11 and len(n) > 1:
            merged, msub = [], []
            for k in np.unique(sub):
                ml = shapely.line_merge(shapely.multilinestrings(ls[sub == k]))
                parts = shapely.get_parts(ml)
                merged.append(parts); msub.append(np.full(len(parts), k))
            ls = np.concatenate(merged); sub = np.concatenate(msub)
        ls = shapely.simplify(ls, tol, preserve_topology=False)
        c, ci = shapely.get_coordinates(ls, return_index=True)
        n2 = np.bincount(ci, minlength=len(ls))
        keep = n2 >= 2
        if not keep.all():                               # a piece simplified away entirely
            sel = np.repeat(keep, n2); c = c[sel]; n2 = n2[keep]; sub = sub[keep]
        lon, lat, n = c[:, 0], c[:, 1], n2
    a, b, piece = _segments(lon, lat, n)
    s = sub[piece]
    col, hw = ROAD[bi]
    cols = np.tile(np.array(col, np.uint8), (len(a), 1)); hws = np.full(len(a), hw, np.float32)
    if bi == 0:                                          # *_link: a little thinner
        hws[(s == 1) | (s == 3)] *= .75
    if bi == 1:
        rail = s == 3; ferry = s == 0
        cols[rail] = RAIL; hws[rail] = .5; cols[ferry] = FERRY; hws[ferry] = .5
        hws[(s == 2) | (s == 5)] *= .75
    noglow = ((s == 3) | (s == 0)) if bi == 1 else None   # rail / ferry never glow
    g = Geo(); g.lines(a, b, hws, cols, noglow)
    return g


def build_text(f, layer, bz, bx, by):
    """WMPT1 block -> (lon, lat, kind, angle, p, names) or None.

    Hardened: every column is coerced to the X/Y length so a corrupt block can't
    produce ragged arrays that later crash `_labels` on the render thread; the
    decompressed JSON is size-capped against a decompression bomb."""
    e = f.entries(layer, bx, by)
    if len(e) == 0: return None
    import zstandard
    dz = zstandard.ZstdDecompressor()

    def _col(src, m, dtype, fill):
        arr = np.asarray(src if src is not None else [], dtype)
        if len(arr) >= m: return arr[:m]
        pad = np.full(m - len(arr), fill, dtype)
        return np.concatenate([arr, pad]) if len(arr) else pad

    lon, lat, k, a, p, n = [], [], [], [], [], []
    for x in e:
        bzz = int(x["bz"]); sh = PREC - bzz
        try:
            d = json.loads(dz.decompress(f.read(x), max_output_size=TEXT_MAX_BYTES))
        except (zstandard.ZstdError, ValueError):
            continue                                     # skip a corrupt / oversized sub-block, keep the rest
        if not isinstance(d, dict): continue
        X = (bx << sh) + np.asarray(d.get("x", []), np.float64)
        Y = (by << sh) + np.asarray(d.get("y", []), np.float64)
        m = min(len(X), len(Y))
        if m == 0 or m > TEXT_MAX_LABELS: continue
        X = X[:m]; Y = Y[:m]
        lo, la = unmerc(X, Y); lon.append(lo); lat.append(la)
        k.append(_col(d.get("k"), m, np.int64, 0))
        a.append(_col(d.get("a"), m, np.float64, 0.0))
        p.append(_col(d.get("p"), m, np.float64, 0.0))
        nm = [str(v) for v in (d.get("n") or [])][:m]
        nm += [""] * (m - len(nm))
        n.extend(nm)
    if not n: return None
    return (np.concatenate(lon), np.concatenate(lat), np.concatenate(k), np.concatenate(a), np.concatenate(p), n)


def _concat(parts):
    if len(parts) == 1: return parts[0]
    return tuple(np.concatenate([p[i] for p in parts]) for i in range(5))


# ------------------------------------------------------------------ GPU side (render thread only)
_VS = """{ver}
{a} vec3 vertexPosition;
{a} vec2 vertexTexCoord;
{a} vec3 vertexNormal;
{a} vec4 vertexColor;
uniform vec4 uXf;
uniform vec2 uVp;
uniform float uAdd;
{v} vec4 vCol;
{v} float vSide;
void main() {{
    vec2 p = vec2(uXf.z + uXf.x * vertexPosition.x, uXf.w + uXf.y * vertexPosition.y);
    vec2 d = vec2(uXf.x * vertexTexCoord.x, uXf.y * vertexTexCoord.y);
    float L = length(d);
    vec2 nn = L > 0.0 ? vec2(-d.y, d.x) / L : vec2(0.0);
    float hw = vertexNormal.y > 0.0 ? vertexNormal.y + uAdd : 0.0;
    if (uAdd > 0.0 && vertexNormal.z > 0.5) hw = 0.0;
    p += nn * vertexNormal.x * hw;
    vCol = vertexColor;
    vSide = vertexNormal.x;
    gl_Position = vec4(2.0 * p.x / uVp.x - 1.0, 1.0 - 2.0 * p.y / uVp.y, 0.0, 1.0);
}}"""
_FS = """{ver}
{v} vec4 vCol;
{v} float vSide;
uniform vec4 uTint;
uniform float uSoft;
{fdecl}
void main() {{
    vec4 c = uTint.a < 0.0 ? vCol : vec4(uTint.rgb, uTint.a * mix(1.0, 1.0 - abs(vSide), uSoft));
    {fout} = c;
}}"""


class _GpuMesh:
    __slots__ = ("m", "lon0", "lat0", "verts", "bytes", "last", "bb")


class WmpMap:
    """The whole map: packs, worker pool, mesh cache, drawing. Use from the render thread."""

    def __init__(self, app_dir, rl, workers=2, gpu_budget_mb=512, upload_ms=2.0):
        self.rl = rl
        self.app_dir = app_dir
        self.packs = find_packs(app_dir)
        self.ok = bool(self.packs)
        self.cache_dir = os.path.join(app_dir, "maps", "wmp", "cache")
        self.cache_bytes = None
        self.cache_lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max(1, workers), thread_name_prefix="wmp")
        self.lock = threading.Lock()
        self.wanted = set(); self.pending = {}; self.ready = []
        self.gpu = {}                                   # key -> list of (_GpuMesh, kind) ; kind: fill/core/line/b*
        self.by_base = {}                               # key[:6] -> resident key (any level of detail)
        self.empty = set()                              # keys built with nothing to draw
        self.gpu_bytes = 0; self.gpu_budget = gpu_budget_mb << 20
        self.upload_ms = upload_ms
        self.shader = None; self.mat = None; self.loc = {}
        self.view_key = None; self.need = []
        self._pcenter = (0.0, 0.0); self._vel = (0.0, 0.0)   # prefetch: centre + smoothed velocity
        self.stats = {"decode_ms": 0.0, "q": 0, "draws": 0, "verts": 0, "frame_ms": 0.0, "upl_ms": 0.0, "built": 0}
        self.glow = True                                 # additive road glow pass
        self.mode = 0                                    # 0 all, 1 fills only, 2 roads only, 3 nothing (always 0 now)
        self.text = {}                                   # text block key -> decoded labels (CPU only)
        self.font_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                      "wdgong_ui", "assets", "JetBrainsMono-Bold.ttf")   # the game's own font
        self.font = None; self._lab = []; self._lab_t = 0.0; self._lab_z = None; self._tw = {}
        self._still = None; self._still_wh = None        # cached picture of a map that stands still
        self._still_key = None; self._still_ok = False; self._still_off = False
        try:
            import shapely
            self.shapely = shapely
        except Exception:
            self.shapely = None

    # ---- GL setup
    def _gl(self):
        if self.shader is not None: return
        rl = self.rl
        ver = rl.rl_get_version()
        tries = []
        if ver in (3, 4):
            tries.append(("#version 330", "in", "out", "in", "out vec4 finalColor;", "finalColor"))
        tries.append(("#version 120", "attribute", "varying", "varying", "", "gl_FragColor"))
        for v, a, vo, vi, fd, fo in tries:
            sh = rl.load_shader_from_memory(_VS.format(ver=v, a=a, v=vo), _FS.format(ver=v, v=vi, fdecl=fd, fout=fo))
            if sh.id > 0 and sh.id != rl.rl_get_shader_id_default():
                self.shader = sh; break
        if self.shader is None:
            self.ok = False; return
        self.loc = {k: rl.get_shader_location(self.shader, k) for k in ("uXf", "uVp", "uAdd", "uTint", "uSoft")}
        self.mat = rl.load_material_default(); self.mat.shader = self.shader
        self.ident = rl.matrix_identity()
        self._f4 = rl.ffi.new("float[4]"); self._f2 = rl.ffi.new("float[2]"); self._f1 = rl.ffi.new("float *")
        if self.font_path and os.path.isfile(self.font_path):
            cps = rl.ffi.new("int[]", LABEL_CPS)          # Latin ext, Greek, Cyrillic: European names
            self.font = rl.load_font_ex(self.font_path, 32, rl.ffi.cast("int *", cps), len(LABEL_CPS))
            rl.set_texture_filter(self.font.texture, rl.TEXTURE_FILTER_BILINEAR)

    def _upload(self, arrs, lon0, lat0):
        rl = self.rl
        pos, d, e, c = arrs
        m = rl.ffi.new("Mesh *")
        m.vertexCount = len(pos); m.triangleCount = len(pos) // 3

        def put(a, ctype):
            a = np.ascontiguousarray(a); nb = a.nbytes
            ptr = rl.mem_alloc(nb)
            if ptr == rl.ffi.NULL: raise MemoryError("MemAlloc")
            rl.ffi.memmove(ptr, rl.ffi.from_buffer(a), nb)
            return rl.ffi.cast(ctype, ptr)
        m.vertices = put(pos, "float *"); m.texcoords = put(d, "float *")
        m.normals = put(e, "float *"); m.colors = put(c, "unsigned char *")
        rl.upload_mesh(m, False)
        gm = _GpuMesh(); gm.m = m; gm.lon0 = lon0; gm.lat0 = lat0; gm.verts = len(pos)
        mn = pos[:, :2].min(0); mx = pos[:, :2].max(0)
        gm.bb = (lon0 + float(mn[0]), lat0 + float(mn[1]), lon0 + float(mx[0]), lat0 + float(mx[1]))
        gm.bytes = len(pos) * (12 + 8 + 12 + 4); gm.last = time.monotonic()
        return gm

    def _unload(self, key):
        if self.by_base.get(key[:6]) == key:
            self.by_base.pop(key[:6], None)
        for gm, _ in self.gpu.pop(key, ()):
            try:
                self.rl.unload_mesh(gm.m[0])
            except Exception:
                pass
            self.gpu_bytes -= gm.bytes

    # ---- worker job
    def _job(self, key):
        with self.lock:
            if key not in self.wanted:
                self.pending.pop(key, None); return
        t0 = time.perf_counter()
        role, pi, bi, bz, bx, by, lod = key
        f = self.packs[pi].files.get(role)
        out = None
        try:
            if role.startswith("area."):
                g = self._cached(key, lambda: build_area(f, bz, bx, by, self.shapely))
                out = [(g, "fill")] if g else None
            elif role.startswith("line."):
                g = build_lines(f, bz, bx, by); out = [(g, "line")] if g else None
            elif role == "bld":
                r = self._cached(key, lambda: build_bld(f, bz, bx, by, self.shapely), pair=True)
                out = [(r[0], "bfill"), (r[1], "bline")] if r else None
            elif role == "roads":
                g = self._cached(key, lambda: build_roads(f, bi, bz, bx, by, lod, self.shapely))
                out = [(g, "core%d" % bi)] if g else None
            elif role in ("places", "labels"):
                t = build_text(f, bi, bz, bx, by)
                out = [(t, "text")] if t else None
        except Exception as ex:                          # one bad block never stops the map
            out = None; self.stats["err"] = "%s: %s" % (type(ex).__name__, ex)
        ms = (time.perf_counter() - t0) * 1000
        lon0, lat0, _, _ = _block_origin(bz, bx, by)
        with self.lock:
            # NB: the key stays in `pending` until the upload loop consumes this
            # result, so the scheduler cannot re-submit the same block while it
            # waits in `ready` (that race double-uploaded and leaked a mesh).
            self.ready.append((key, out, lon0, lat0))
            self.stats["decode_ms"] = ms; self.stats["built"] += 1

    def _cached(self, key, build, pair=False):
        """mesh arrays cached on disk (the triangulation is the expensive part)."""
        role, pi, bi, bz, bx, by, lod = key
        p = self.packs[pi]
        d = os.path.join(self.cache_dir, "%s-%s" % (p.id, p.release), role)
        fn = os.path.join(d, "a%d_%d_%d_%d_%d_%d.npz" % (ALG, bi, bz, bx, by, lod))
        try:
            with np.load(fn, allow_pickle=False) as z:
                if pair:
                    if "e0" not in z: return None
                    return tuple(_geo_from(z, s) for s in ("0", "1"))
                return _geo_from(z, "") if "e" in z else None
        except (OSError, ValueError, KeyError):
            pass
        res = build()
        try:
            os.makedirs(d, exist_ok=True)
            tmp = fn + ".%d.tmp" % threading.get_ident()
            if pair:
                arrs = {}
                if res:
                    for s, g in zip(("0", "1"), res):
                        a = g.arrays()
                        if a is None: a = (np.zeros((0, 3), np.float32), np.zeros((0, 2), np.float32), np.zeros((0, 3), np.float32), np.zeros((0, 4), np.uint8))
                        arrs.update({"p" + s: a[0], "d" + s: a[1], "e" + s: a[2], "c" + s: a[3]})
                with open(tmp, "wb") as fh: np.savez(fh, **arrs)
            else:
                a = res.arrays() if res else None
                with open(tmp, "wb") as fh:
                    if a: np.savez(fh, p=a[0], d=a[1], e=a[2], c=a[3])
                    else: np.savez(fh)
            os.replace(tmp, fn)
            self._cache_add(os.path.getsize(fn))
        except OSError:
            pass
        return res

    def _cache_add(self, nbytes):
        """Keep the on-disk mesh cache under CACHE_MAX (prune oldest by access time).
        Uses its OWN lock (never the render lock), so a prune can't stall `draw`.
        The first call measures the tree (which already includes the just-written
        file, so nbytes is NOT re-added then); later calls add the delta, and each
        prune re-measures from disk so the counter self-corrects any drift."""
        with self.cache_lock:
            if self.cache_bytes is None:                  # first write: measure once
                self.cache_bytes = self._walk_cache()[0]
            else:
                self.cache_bytes += nbytes
            if self.cache_bytes <= CACHE_MAX:
                return
            total, files = self._walk_cache(with_list=True)
            self.cache_bytes = total                      # reconcile with reality before pruning
            files.sort()                                  # oldest access time first
            for _at, sz, pth in files:
                if self.cache_bytes <= CACHE_MAX * 0.8:
                    break
                try:
                    os.remove(pth); self.cache_bytes -= sz
                except OSError:
                    pass

    def _walk_cache(self, with_list=False):
        """(total_bytes, [(atime, size, path), ...]) for finished cache files only
        (skip another worker's in-progress .tmp)."""
        tot = 0; lst = []
        for root, _dirs, fs in os.walk(self.cache_dir):
            for fn in fs:
                if fn.endswith(".tmp"):
                    continue
                pth = os.path.join(root, fn)
                try:
                    st = os.stat(pth)
                except OSError:
                    continue
                tot += st.st_size
                if with_list:
                    lst.append((st.st_atime, st.st_size, pth))
        return (tot, lst) if with_list else (tot, None)

    # ---- per frame
    def draw_cached(self, target, mcx, mcy, clon, clat, coslat, mscale, pane, target_wh):
        """draw(), but a map that stands still is drawn once into its own texture and
        then only copied: redrawing every mesh is most of the GPU work of a frame.
        `target` is the render texture the caller is drawing into (left and re-entered
        for the one frame that fills the cache). Anything moving or loading draws live."""
        args = (mcx, mcy, clon, clat, coslat, mscale, pane, target_wh)
        key = args + (self.mode,)
        if key != self._still_key or self.ready or self.pending or self._still_off:
            self._still_key = key; self._still_ok = False
            return self.draw(*args)
        rl = self.rl
        if not self._still_ok:
            if self._still is None or self._still_wh != target_wh:
                self._drop_still()
                tex = rl.load_render_texture(int(target_wh[0]), int(target_wh[1]))
                if not tex.id:                           # no GPU memory: keep drawing live
                    self._still_off = True
                    return self.draw(*args)
                self._still = tex; self._still_wh = target_wh
            rl.end_texture_mode()
            try:
                rl.begin_texture_mode(self._still)
                rl.clear_background(rl.Color(4, 7, 11, 255))   # the background the caller draws under the map
                self._lab_t = 0.0                        # labels chosen for exactly this view
                self.draw(*args)
            finally:
                rl.end_texture_mode()
                rl.begin_texture_mode(target)
            if not self.ok: return
            self._still_ok = not (self.ready or self.pending)
        x0, y0, x1, y1 = (int(v) for v in pane)
        # a plain copy (no blending), so the result is the same picture draw() gives
        rl.rl_draw_render_batch_active(); rl.rl_disable_color_blend()
        try:
            rl.draw_texture_rec(self._still.texture,
                                rl.Rectangle(x0, int(target_wh[1]) - y1, x1 - x0, -(y1 - y0)),
                                rl.Vector2(x0, y0), rl.WHITE)
        finally:
            rl.rl_draw_render_batch_active(); rl.rl_enable_color_blend()

    def _drop_still(self):
        if self._still is not None:
            try: self.rl.unload_render_texture(self._still)
            except Exception: pass
        self._still = None; self._still_ok = False

    def draw(self, mcx, mcy, clon, clat, coslat, mscale, pane, target_wh):
        """Draw the map into the current render target. pane = (x0, y0, x1, y1) px."""
        if not self.ok: return
        rl = self.rl
        t_frame = time.perf_counter()
        self._gl()
        if not self.ok: return
        z = math.log2(max(1e-9, 360.0 * mscale * coslat / 256.0))
        kx, ky = mscale * coslat, -mscale
        x0, y0, x1, y1 = pane
        vkey = (round(z, 2), round(clon, 5), round(clat, 5), pane)
        if vkey != self.view_key:
            _same_z = self.view_key is not None and abs(self.view_key[0] - round(z, 2)) < 0.01
            self.view_key = vkey
            lon_w = clon + (x0 - mcx) / kx; lon_e = clon + (x1 - mcx) / kx
            lat_n = clat - (y0 - mcy) / mscale; lat_s = clat - (y1 - mcy) / mscale
            # prefetch in the direction of travel: smooth the per-update centre delta
            # and reach the view edge ahead by up to ~half a view, so blocks are built
            # before they scroll in (only while panning at a steady zoom).
            dlon = clon - self._pcenter[0]; dlat = clat - self._pcenter[1]
            self._pcenter = (clon, clat)
            vw_, vh_ = (lon_e - lon_w), (lat_n - lat_s)
            if not _same_z or (abs(dlon) < vw_ * 1e-3 and abs(dlat) < vh_ * 1e-3):
                self._vel = (0.0, 0.0)                    # zoom change or at rest: don't prefetch
            else:
                self._vel = (0.55 * self._vel[0] + 0.45 * dlon, 0.55 * self._vel[1] + 0.45 * dlat)
            ax = max(-vw_ * 0.4, min(vw_ * 0.4, self._vel[0] * LEAD_FRAMES))
            ay = max(-vh_ * 0.4, min(vh_ * 0.4, self._vel[1] * LEAD_FRAMES))
            lon_w += min(0.0, ax); lon_e += max(0.0, ax)
            lat_n += max(0.0, ay); lat_s += min(0.0, ay)
            self.need = self._wanted(z, lon_w, lon_e, lat_n, lat_s, clon, clat)
            with self.lock:
                self.wanted = set(k for k, _ in self.need)
                for k, _ in self.need:
                    if k not in self.gpu and k not in self.empty and k not in self.text and k not in self.pending:
                        self.pending[k] = self.pool.submit(self._job, k)
                self.stats["q"] = len(self.pending)
        # uploads within the budget (at least one per frame)
        t_up = time.perf_counter(); n_up = 0
        while True:
            with self.lock:
                if not self.ready: break
                key, out, lon0, lat0 = self.ready.pop(0)
                self.pending.pop(key, None)              # this result consumed the job
            if key in self.gpu:                          # a duplicate result slipped through: drop it
                continue
            if key not in self.wanted:
                continue
            if not out:
                self.empty.add(key); continue
            if out[0][1] == "text":
                self.text[key] = out[0][0]; self._lab_t = 0.0
                if len(self.text) > 600:                  # keep the text cache bounded
                    for k in list(self.text)[:200]:
                        if k not in self.wanted: self.text.pop(k, None)
                continue
            lst = []
            for g, kind in out:
                a = g.arrays() if isinstance(g, Geo) else g
                if a is not None and len(a[0]):
                    lst.append((self._upload(a, lon0, lat0), kind))
            old = self.by_base.get(key[:6])
            self.gpu[key] = lst; self.by_base[key[:6]] = key
            self.gpu_bytes += sum(gm.bytes for gm, _ in lst); n_up += 1
            if old is not None and old != key:
                self._unload(old)                        # the finer / current level replaced it
            if (time.perf_counter() - t_up) * 1000 > self.upload_ms: break
        self.stats["upl_ms"] = (time.perf_counter() - t_up) * 1000
        # evict least recently drawn beyond the budget (never what this view needs)
        if self.gpu_bytes > self.gpu_budget:
            shown = set(self.by_base.get(k[:6]) for k in self.wanted)
            for k in sorted(self.gpu, key=lambda k: max((gm.last for gm, _ in self.gpu[k]), default=0)):
                if self.gpu_bytes <= self.gpu_budget * 0.85: break
                if k not in self.wanted and k not in shown: self._unload(k)
        # ---- draw
        rl.begin_scissor_mode(int(x0), int(y0), int(x1 - x0), int(y1 - y0))
        rl.rl_disable_backface_culling()
        self._f2[0], self._f2[1] = target_wh
        rl.set_shader_value(self.shader, self.loc["uVp"], self._f2, rl.SHADER_UNIFORM_VEC2)
        now = time.monotonic(); draws = 0; verts = 0
        layers = self._layers(z)
        if self.mode == 1: layers = [l for l in layers if not any(k.startswith("core") for k in l[0])]
        elif self.mode == 2: layers = [l for l in layers if any(k.startswith("core") for k in l[0])]
        elif self.mode == 3: layers = []
        vw = clon + (x0 - mcx) / kx; ve = clon + (x1 - mcx) / kx       # visible lon/lat box (+ a few px)
        vn = clat - (y0 - mcy) / mscale; vs = clat - (y1 - mcy) / mscale
        pad_lon = 12.0 / kx; pad_lat = 12.0 / mscale
        for kinds, tint, soft, add, blend in layers:
            # per LAYER: tint / soft / width and the blend mode (a blend switch flushes raylib's batch)
            t4 = rl.ffi.new("float[4]", list(tint))
            rl.set_shader_value(self.shader, self.loc["uTint"], t4, rl.SHADER_UNIFORM_VEC4)
            self._f1[0] = soft; rl.set_shader_value(self.shader, self.loc["uSoft"], self._f1, rl.SHADER_UNIFORM_FLOAT)
            self._f1[0] = add; rl.set_shader_value(self.shader, self.loc["uAdd"], self._f1, rl.SHADER_UNIFORM_FLOAT)
            if blend: rl.begin_blend_mode(rl.BLEND_ADDITIVE)
            for key, _ in self.need:
                lst = self.gpu.get(key)
                if not lst:
                    alt = self.by_base.get(key[:6])           # another level of the same block
                    lst = self.gpu.get(alt) if alt is not None else None
                    if not lst: continue
                for gm, kind in lst:
                    if kind not in kinds: continue
                    b = gm.bb
                    if b[2] < vw - pad_lon or b[0] > ve + pad_lon or b[3] < vs - pad_lat or b[1] > vn + pad_lat:
                        continue                                # off screen: resident, not drawn
                    self._f4[0], self._f4[1] = kx, ky
                    self._f4[2] = mcx + (gm.lon0 - clon) * kx; self._f4[3] = mcy + (gm.lat0 - clat) * ky
                    rl.set_shader_value(self.shader, self.loc["uXf"], self._f4, rl.SHADER_UNIFORM_VEC4)
                    rl.draw_mesh(gm.m[0], self.mat, self.ident)
                    gm.last = now; draws += 1; verts += gm.verts
            if blend: rl.end_blend_mode()
        rl.rl_enable_backface_culling()
        rl.draw_rectangle(int(x0), int(y0), int(x1 - x0), int(y1 - y0), rl.Color(4, 7, 11, MAP_DIM))   # veil
        if self.mode == 0:
            t_lab = time.perf_counter()
            self._labels(z, kx, ky, mcx, mcy, clon, clat, pane)
            self.stats["lab_ms"] = (time.perf_counter() - t_lab) * 1000
        rl.end_scissor_mode()
        self.stats["q"] = len(self.pending)
        self.stats.update(draws=draws, verts=verts, z=z, frame_ms=(time.perf_counter() - t_frame) * 1000,
                          res=sum(1 for k, _ in self.need if k in self.gpu or k in self.empty or k in self.text),
                          want=len(self.need))

    def _textw(self, s, size):
        k = (s, size)
        w = self._tw.get(k)
        if w is None:
            if len(self._tw) > 20000: self._tw.clear()
            w = self._tw[k] = self.rl.measure_text_ex(self.font, s, size, 1).x
        return w

    def _labels(self, z, kx, ky, mcx, mcy, clon, clat, pane):
        """choose labels every LABEL_EVERY s (or on a level change), draw the chosen every frame"""
        if self.font is None: return
        rl = self.rl
        x0, y0, x1, y1 = pane
        now = time.monotonic()
        if now - self._lab_t > LABEL_EVERY or self._lab_z is None or abs(z - self._lab_z) > 0.25:
            self._lab_t = now; self._lab_z = z
            cand = []
            for key, _ in self.need:
                d = self.text.get(key)
                if d is None: continue
                lon, lat, k, a, p, names = d
                sx = mcx + (lon - clon) * kx; sy = mcy + (lat - clat) * ky
                inb = (sx > x0 + 4) & (sx < x1 - 4) & (sy > y0 + 4) & (sy < y1 - 4)
                if key[0] == "places":
                    for i in np.nonzero(inb)[0]:
                        st = PLACE_STYLE.get(int(k[i]))
                        if st is None or z < st[0]: continue
                        cand.append((int(k[i]), -float(p[i]), 0, float(lon[i]), float(lat[i]), names[i].upper(), st[1], st[2], 0.0, 0.0))
                else:
                    # segment length in px: p is in store units along the segment
                    seg_px = p * (360.0 / WORLD) * kx
                    for i in np.nonzero(inb & (seg_px > 40))[0]:
                        cand.append((10 + int(k[i]), -float(seg_px[i]), 1, float(lon[i]), float(lat[i]), names[i], STREET_PX,
                                     STREET_COL, float(a[i]), float(seg_px[i])))
            cand.sort(key=lambda c: (c[0], c[1]))
            occ = set(); chosen = []; streets = 0; seen = {}
            for c in cand[:400]:
                rank, _, is_st, lon_, lat_, txt, size, col, ang, seg = c
                if is_st and streets >= STREET_MAX: continue
                w = self._textw(txt, size)
                if is_st and w > seg * 0.95: continue         # does not fit along its street
                sx = mcx + (lon_ - clon) * kx; sy = mcy + (lat_ - clat) * ky
                if is_st:
                    if txt in seen and any(abs(sx - qx) + abs(sy - qy) < 180 for qx, qy in seen[txt]): continue
                    r = math.radians(ang); hw = abs(math.cos(r)) * w / 2 + 6; hh = abs(math.sin(r)) * w / 2 + size / 2 + 2
                else:
                    hw, hh = w / 2 + 6, size / 2 + 4
                cells = [(cx, cy) for cx in range(int((sx - hw) // 48), int((sx + hw) // 48) + 1)
                         for cy in range(int((sy - hh) // 48), int((sy + hh) // 48) + 1)]
                if any(cc in occ for cc in cells): continue
                occ.update(cells); chosen.append(c)
                if is_st:
                    streets += 1; seen.setdefault(txt, []).append((sx, sy))
                if len(chosen) >= LABEL_MAX: break
            self._lab = chosen
        hc = rl.Color(*HALO_COL)
        for rank, _, is_st, lon_, lat_, txt, size, col, ang, seg in self._lab:
            sx = mcx + (lon_ - clon) * kx; sy = mcy + (lat_ - clat) * ky
            w = self._textw(txt, size); c = rl.Color(*col)
            if is_st:
                a = ang
                if a > 90: a -= 180
                if a < -90: a += 180
                org = rl.Vector2(w / 2, size / 2)
                rl.draw_text_pro(self.font, txt, rl.Vector2(sx + 1, sy + 1), org, a, size, 1, hc)
                rl.draw_text_pro(self.font, txt, rl.Vector2(sx, sy), org, a, size, 1, c)
            else:
                rl.draw_text_ex(self.font, txt, rl.Vector2(sx - w / 2 + 1, sy - size / 2 + 1), size, 1, hc)
                rl.draw_text_ex(self.font, txt, rl.Vector2(sx - w / 2, sy - size / 2), size, 1, c)

    def _layers(self, z):
        """draw passes in order: (mesh kinds, tint (a<0 = vertex colour), soft, extra half-width px, additive)"""
        V = (0, 0, 0, -1.0)
        L = [({"fill"}, V, 0.0, 0.0, False), ({"line"}, V, 0.0, 0.0, False)]
        if z >= BLD_Z:
            L.append(({"bfill"}, V, 0.0, 0.0, False))
            if z >= BLD_LINE_Z: L.append(({"bline"}, V, 0.0, 0.0, False))
        if self.glow:                                    # ONE soft additive pass (fill-rate on V3D)
            L.append(({"core0", "core1", "core2"}, (GLOW[0], GLOW[1], GLOW[2], .20), 1.0, 2.5, True))
        for bi in (4, 3, 2, 1, 0):
            L.append(({"core%d" % bi}, V, 0.0, 0.0, False))
        return L

    def _wanted(self, z, lon_w, lon_e, lat_n, lat_s, clon, clat):
        """[(key, priority)] for the view; key = (role, pack, band, bz, bx, by)."""
        xw, yn = merc(np.array([lon_w]), np.array([lat_n])); xe, ys = merc(np.array([lon_e]), np.array([lat_s]))
        cx, cy = merc(np.array([clon]), np.array([clat]))
        out = []

        mfrac = 0.5 if z >= 10 else 0.15               # roads: a piece starts where its first vertex is
        mx = (xe[0] - xw[0]) * mfrac; my = (ys[0] - yn[0]) * mfrac

        def rect(bz, margin, bi=0):
            s = PREC - bz
            k = 1.0 if bi <= 1 else 0.3                  # local roads: short pieces, small margin
            ex, ey = (mx * k, my * k) if margin else (0.0, 0.0)
            return (max(0, int(xw[0] - ex) >> s), int(xe[0] + ex) >> s,
                    max(0, int(yn[0] - ey) >> s), int(ys[0] + ey) >> s)

        def add(role, pi, f, bi, bz, margin, base, lod=0):
            bx0, bx1, by0, by1 = rect(bz, margin, bi)
            if (bx1 - bx0 + 1) * (by1 - by0 + 1) > MAX_WANT * 8: return
            ks = f.keys_in(bi, bx0, bx1, by0, by1)
            s = PREC - bz
            scored = []
            for bx, by in ks:
                d = abs(((bx << s) + (1 << (s - 1))) - cx[0]) + abs(((by << s) + (1 << (s - 1))) - cy[0])
                scored.append((d, bx, by))
            if len(scored) > MAX_WANT:                    # too many (big prefetch box): keep the
                scored.sort(key=lambda t: t[0])           # ones closest to centre, drop the far ones
                del scored[MAX_WANT:]
            for d, bx, by in scored:
                out.append(((role, pi, bi, bz, bx, by, lod), base + d / float(1 << s) * 0.01))

        for pi, p in enumerate(self.packs):
            for role, bz, z0, z1 in AREA_LV:
                if z0 <= z < z1 and role in p.files: add(role, pi, p.files[role], 0, bz, 0, 0.0)
            for role, bz, z0, z1 in LINE_LV:
                if z0 <= z < z1 and role in p.files: add(role, pi, p.files[role], 0, bz, 0, 2.0)
            if z >= BLD_Z and "bld" in p.files: add("bld", pi, p.files["bld"], 0, 13, 0, 3.0)
            if z >= 6.0 and "places" in p.files: add("places", pi, p.files["places"], 0, 8, 0, 4.0)
            if z >= STREET_Z and "labels" in p.files: add("labels", pi, p.files["labels"], 1, 12, 0, 5.0)
            if "roads" in p.files:
                lod = min(ROAD_FULL_LOD, int(math.floor(z)))
                for bi, bz, zmin in ROAD_BANDS:
                    if z >= zmin: add("roads", pi, p.files["roads"], bi, bz, 1, 1.0 + bi * 0.5, lod)
        out.sort(key=lambda kv: kv[1])
        return out

    def close(self):
        # stop the workers first, then free GPU meshes, GL resources and file fds
        self.pool.shutdown(wait=True, cancel_futures=True)
        for k in list(self.gpu):
            self._unload(k)
        rl = self.rl
        self._drop_still()
        try:
            if self.font is not None:
                rl.unload_font(self.font); self.font = None
            # raylib's UnloadMaterial already unloads the material's (non-default)
            # shader, so free via the material and DON'T unload the shader again
            # (that double-freed shader.locs). Only unload the shader directly if
            # it was never attached to a material.
            if self.mat is not None:
                rl.unload_material(self.mat); self.mat = None; self.shader = None
            elif self.shader is not None:
                rl.unload_shader(self.shader); self.shader = None
        except Exception:
            pass
        for p in self.packs:                             # close every block file fd
            for bf in getattr(p, "files", {}).values():
                try: bf.close()
                except Exception: pass


def _geo_from(z, s):
    g = Geo()
    if ("p" + s) in z and len(z["p" + s]):
        g.p.append(z["p" + s]); g.d.append(z["d" + s]); g.e.append(z["e" + s]); g.c.append(z["c" + s])
    return g
