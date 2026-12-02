"""Offline-map pack downloader for WatchDogsGo-NG.

A pack is a continent (Europe, Asia, ...) stored as `<game>/maps/wmp/<id>/`
with a `pack.json` manifest (per-file `bytes` + `sha256`, the reader uses the
same file) and the WMPR1/WMPL1/WMPT1 block files beside it.

Catalogue flow (what the Offline Maps screen uses):
  * `installed(app_dir)`  -> packs already on disk (scanned, with sizes).
  * `catalog(timeout)`    -> packs offered for download (a signed index.json at
                             config.MAPS_CATALOG_URL; a bundled placeholder list
                             is returned when the URL is unset or unreachable, so
                             the screen always has content).
  * `Download(...)`       -> a background worker: fetch pack.json, then each file,
                             verify sha256, atomically move into place. Progress is
                             readable every frame; it is cancelable.
  * `delete_pack(...)`    -> remove an installed pack (only ever a real dir that is
                             a direct child of maps/wmp; never a symlink).

Trust model (reviewed 2026-12-02): the pack.json fetched from a pack host is
UNTRUSTED. Every field that reaches the filesystem (`id`, each file `name`) is
validated to a strict charset with no path separators before any write, and the
destination is re-checked to stay inside a private staging dir. When the catalogue
is signed (a pubkey is configured) the signed index must pin each pack's pack.json
sha256, and every file entry must carry a sha256 that is verified on the written
bytes; an unsigned catalogue is accepted but flagged `signed=False`, and installs
from an unsigned source require WDGO_MAPS_ALLOW_UNSIGNED=1. Downloads never run as
a privileged step: the game writes into maps/wmp (chowned to the game user); nothing
here uses sudo.
"""
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request

try:
    from . import config as _cfg
except Exception:                                    # top-level import (ctos_ui style)
    import config as _cfg


class _HTTPSOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only when it stays on https. A redirect to http (or any
    non-https scheme) is refused, so a compromised or misconfigured hop can't
    downgrade the transfer to plaintext. Integrity is already pinned by sha256
    (files) + the ed25519 signature (catalogue); this closes the downgrade gap."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not str(newurl).lower().startswith("https://"):
            raise urllib.error.HTTPError(newurl, code, "refused non-https redirect", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Shared opener: every map fetch (catalogue + pack files) goes through it so the
# https-only redirect policy applies uniformly.
_OPENER = urllib.request.build_opener(_HTTPSOnlyRedirect())

CATALOG_URL = getattr(_cfg, "MAPS_CATALOG_URL", "") or ""
PUBKEY_HEX = getattr(_cfg, "MAPS_CATALOG_PUBKEY", "") or ""
UA = getattr(_cfg, "MAPS_USER_AGENT", "WatchDogsGo-NG")
ALLOW_UNSIGNED = os.environ.get("WDGO_MAPS_ALLOW_UNSIGNED", "") == "1"

_CHUNK = 1 << 20                                     # 1 MiB read blocks
MAX_CATALOG_BYTES = 4 << 20                          # 4 MiB cap on index.json
MAX_MANIFEST_BYTES = 8 << 20                         # 8 MiB cap on a pack.json
MAX_FILES = 256                                      # files per pack
MAX_PACK_BYTES = 64 << 30                            # 64 GiB sanity cap on a whole pack
DL_DEADLINE = 6 * 3600                               # whole download must finish in 6 h
DISK_HEADROOM = 512 << 20                            # keep at least this much free after install
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_RESERVED = {"pack.json", "pack.json.tmp", ".", ".."}
_RESERVED_IDS = {"cache"}                            # dir names maps/wmp uses itself
# roles the renderer understands (a pack must carry at least one)
_KNOWN_ROLES = {"roads", "area.L0", "area.L1", "area.L2", "line.L1", "line.L2",
                "bld", "places", "labels"}

# Continents we know how to offer even before a live catalogue exists, so the
# screen is never empty. base_url "" => not yet downloadable (placeholder).
_PLACEHOLDER = [
    {"id": "europe", "name": "Europe", "continent": "Europe", "release": "", "total_bytes": 7_385_592_000, "base_url": ""},
    {"id": "asia", "name": "Asia", "continent": "Asia", "release": "", "total_bytes": 0, "base_url": ""},
    {"id": "africa", "name": "Africa", "continent": "Africa", "release": "", "total_bytes": 0, "base_url": ""},
    {"id": "north-america", "name": "North America", "continent": "North America", "release": "", "total_bytes": 0, "base_url": ""},
    {"id": "south-america", "name": "South America", "continent": "South America", "release": "", "total_bytes": 0, "base_url": ""},
    {"id": "oceania", "name": "Oceania", "continent": "Oceania", "release": "", "total_bytes": 0, "base_url": ""},
]

# one lock per pack id guards its staging dir + install dir against a second
# download or a concurrent delete.
_id_locks = {}
_id_locks_guard = threading.Lock()


def _lock_for(pid):
    with _id_locks_guard:
        lk = _id_locks.get(pid)
        if lk is None:
            lk = _id_locks[pid] = threading.Lock()
        return lk


def _safe_name(nm):
    """A pack file name is one path component of a strict charset: no separators,
    no '..', not reserved. Returns the name or raises ValueError."""
    if not isinstance(nm, str) or not _NAME_RE.match(nm) or nm in _RESERVED:
        raise ValueError("unsafe file name %r" % (nm,))
    return nm


def _safe_id(pid):
    if not isinstance(pid, str) or not _ID_RE.match(pid) or pid in _RESERVED_IDS:
        raise ValueError("unsafe pack id %r" % (pid,))
    return pid


def maps_dir(app_dir):
    return os.path.join(app_dir, "maps", "wmp")


def disk_free(app_dir):
    """Free bytes on the filesystem that holds maps/wmp (0 if it can't be read)."""
    try:
        d = maps_dir(app_dir)
        os.makedirs(d, exist_ok=True)
        st = os.statvfs(d)
        return st.f_bavail * st.f_frsize
    except OSError:
        return 0


def _dir_bytes(d):
    tot = 0
    for root, _dirs, files in os.walk(d):
        for fn in files:
            try:
                tot += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    return tot


def installed(app_dir):
    """Packs already on disk: [{id, name, release, bytes, roles, complete, dir,
    dirname}]. `dirname` is the on-disk folder name (the delete authority); `id`
    is the manifest id (may differ, and is only shown)."""
    out = []
    base = maps_dir(app_dir)
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        d = os.path.join(base, name)
        pj = os.path.join(d, "pack.json")
        # skip hidden, the mesh cache, staging dirs, symlinks and non-packs
        if name.startswith(".") or name == "cache" or os.path.islink(d) or not os.path.isfile(pj):
            continue
        try:
            with open(pj, encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        files = [fe for fe in meta.get("files", []) if isinstance(fe, dict)]
        req = [fe for fe in files if fe.get("required", True)]
        complete = bool(req) and all(
            isinstance(fe.get("name"), str) and _NAME_RE.match(fe["name"] or "")
            and os.path.isfile(os.path.join(d, fe["name"])) for fe in req)
        out.append({
            "id": str(meta.get("id", name)),
            "name": str(meta.get("name", name)),
            "release": str(meta.get("release", "?")),
            "bytes": _dir_bytes(d),
            "roles": len(files),
            "complete": complete,
            "dir": d,
            "dirname": name,
        })
    return out


def _verify_sig(raw, sig_hex):
    """True if the index signature checks out. Only called when PUBKEY_HEX is set."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        pk = Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBKEY_HEX))
        pk.verify(bytes.fromhex(sig_hex), raw)
        return True
    except Exception:
        return False


def _read_capped(resp, cap):
    """Read a urllib response into memory, raising if it exceeds `cap`."""
    buf = resp.read(cap + 1)
    if len(buf) > cap:
        raise ValueError("response exceeds %d bytes" % cap)
    return buf


def catalog(timeout=8.0):
    """Return (packs, info). packs: available packs merged over the placeholder
    set. info: {'source','signed','url','err'}. Never raises. A signed catalogue
    must carry per-pack `pack_sha256`; entries without it are dropped (can't be
    authenticated)."""
    info = {"source": "placeholder", "signed": False, "url": CATALOG_URL, "err": ""}
    packs = {p["id"]: dict(p) for p in _PLACEHOLDER}
    if not CATALOG_URL:
        info["err"] = "catalog URL not set"
        return list(packs.values()), info
    if not CATALOG_URL.lower().startswith("https://"):
        info["err"] = "catalog URL must be https"
        return list(packs.values()), info
    try:
        req = urllib.request.Request(CATALOG_URL, headers={"User-Agent": UA})
        with _OPENER.open(req, timeout=timeout) as r:
            raw = _read_capped(r, MAX_CATALOG_BYTES)
        doc = json.loads(raw)
        sig = doc.get("sig", "")
        payload = json.dumps(doc.get("packs", []), separators=(",", ":"), sort_keys=True).encode()
        if PUBKEY_HEX:
            if not sig or not _verify_sig(payload, sig):
                info["err"] = "bad signature"
                return list(packs.values()), info
            info["signed"] = True
        entries = doc.get("packs", [])
        if not isinstance(entries, list) or len(entries) > 4096:
            raise ValueError("bad packs list")
        for p in entries:
            if not isinstance(p, dict):
                continue
            try:
                pid = _safe_id(str(p.get("id", "")))
            except ValueError:
                continue
            base_url = str(p.get("base_url", ""))
            if base_url and not base_url.lower().startswith("https://"):
                base_url = ""                             # only https hosts are downloadable
            psha = str(p.get("pack_sha256", "")).lower()
            if info["signed"] and (not _HEX64_RE.match(psha) or not base_url):
                continue                                  # signed catalogue w/o a pinned manifest hash: unusable
            packs[pid] = {
                "id": pid,
                "name": str(p.get("name", pid))[:64],
                "continent": str(p.get("continent", p.get("name", pid)))[:64],
                "release": str(p.get("release", ""))[:32],
                "total_bytes": max(0, int(p.get("total_bytes", 0) or 0)),
                "base_url": base_url,
                "pack": _safe_name(str(p.get("pack", "pack.json"))) if str(p.get("pack", "pack.json")) != "pack.json" else "pack.json",
                "pack_sha256": psha if _HEX64_RE.match(psha) else "",
                "signed": info["signed"],
            }
        info["source"] = "live"
    except Exception as e:
        info["err"] = str(e)[:80]
    return list(packs.values()), info


class _Canceled(Exception):
    pass


class Download:
    """Background download of one pack. Poll `progress()` each frame."""

    def __init__(self, app_dir, entry):
        self.app_dir = app_dir
        self.entry = entry                           # a catalog pack dict (needs base_url)
        self.id = entry["id"]
        self.state = "queued"                        # queued|manifest|downloading|verifying|installing|done|error|canceled
        self.err = ""
        self.file = ""
        self.done_bytes = 0
        self.total_bytes = int(entry.get("total_bytes", 0))
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._th = threading.Thread(target=self._run, name="wmp-dl-%s" % self.id, daemon=True)

    def start(self):
        self._th.start()
        return self

    def cancel(self):
        self._cancel.set()

    def alive(self):
        return self._th.is_alive()

    def progress(self):
        with self._lock:
            frac = (self.done_bytes / self.total_bytes) if self.total_bytes else 0.0
            return {"state": self.state, "err": self.err, "file": self.file,
                    "done_bytes": self.done_bytes, "total_bytes": self.total_bytes,
                    "frac": min(1.0, max(0.0, frac))}

    def _set(self, **kw):
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def _fetch(self, url, dest, expect_bytes, expect_sha, deadline, max_bytes):
        """Download `url` to `dest`. `expect_bytes` (0 = unknown) is the exact size
        to require; `max_bytes` is a hard write cap that ALWAYS applies (so a
        0-byte or unknown-size entry can't write unbounded). Returns the hex
        digest and verifies `expect_sha` when given."""
        cap = expect_bytes if expect_bytes else max_bytes
        if not str(url).lower().startswith("https://"):
            raise ValueError("refused non-https url for %s" % os.path.basename(dest))
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        h = hashlib.sha256()
        written = 0
        with _OPENER.open(req, timeout=60) as r:
            clen = r.headers.get("Content-Length")
            if clen is not None and expect_bytes and int(clen) != expect_bytes:
                raise ValueError("size mismatch on %s (hdr %s, want %d)" % (os.path.basename(dest), clen, expect_bytes))
            if clen is not None and int(clen) > cap:
                raise ValueError("declared size over cap on %s" % os.path.basename(dest))
            with open(dest, "wb") as out:
                while True:
                    if self._cancel.is_set():
                        raise _Canceled()
                    if time.time() > deadline:
                        raise TimeoutError("download exceeded time budget")
                    b = r.read(_CHUNK)
                    if not b:
                        break
                    written += len(b)
                    if written > cap:                    # hard cap, independent of expect_bytes
                        raise ValueError("oversized file %s" % os.path.basename(dest))
                    out.write(b)
                    h.update(b)
                    with self._lock:
                        self.done_bytes += len(b)
        if expect_bytes and written != expect_bytes:
            raise ValueError("short file %s (%d/%d)" % (os.path.basename(dest), written, expect_bytes))
        digest = h.hexdigest()
        if expect_sha and digest != expect_sha:
            raise ValueError("sha256 mismatch on %s" % os.path.basename(dest))
        return digest

    def _validate_manifest(self, meta):
        """Return a sanitized [(name, bytes, sha, required)] list or raise. Rejects
        unsafe names, duplicates, missing/!hex sha256, oversize totals."""
        pid = _safe_id(self.id)
        if _safe_id(str(meta.get("id", pid))) != pid:
            raise ValueError("manifest id does not match catalogue id")
        files = meta.get("files", [])
        if not isinstance(files, list) or not files or len(files) > MAX_FILES:
            raise ValueError("bad files list")
        seen = set()
        roles = set()
        out = []
        total = 0
        for fe in files:
            if not isinstance(fe, dict):
                raise ValueError("bad file entry")
            nm = _safe_name(str(fe.get("name", "")))
            if nm in seen:
                raise ValueError("duplicate file %s" % nm)
            seen.add(nm)
            role = fe.get("role")
            if role is not None and not isinstance(role, str):
                raise ValueError("non-string role for %s" % nm)
            if isinstance(role, str) and role in _KNOWN_ROLES:
                if role in roles:
                    raise ValueError("duplicate role %s" % role)
                roles.add(role)
            nb = int(fe.get("bytes", 0) or 0)
            if nb < 0 or nb > MAX_PACK_BYTES:
                raise ValueError("bad size for %s" % nm)
            sha = str(fe.get("sha256", "")).lower()
            if not _HEX64_RE.match(sha):               # every file MUST be hash-pinned
                raise ValueError("missing/!hex sha256 for %s" % nm)
            total += nb
            out.append((nm, nb, sha, bool(fe.get("required", True))))
        if not (roles & _KNOWN_ROLES):                 # a pack the renderer can't use
            raise ValueError("manifest has no usable map role")
        if total > MAX_PACK_BYTES:
            raise ValueError("pack too large")
        free = disk_free(self.app_dir)
        if free and total + DISK_HEADROOM > free:
            raise ValueError("not enough disk space (%d MB free, need %d MB)"
                             % (free >> 20, (total + DISK_HEADROOM) >> 20))
        with self._lock:
            self.total_bytes = total or self.total_bytes
            self.done_bytes = 0
        return out

    def _run(self):
        base = self.entry.get("base_url", "")
        signed = bool(self.entry.get("signed"))
        pack_sha = str(self.entry.get("pack_sha256", "")).lower()
        if not base or not base.lower().startswith("https://"):
            self._set(state="error", err="not downloadable yet (no https URL in catalog)")
            return
        if not signed and not ALLOW_UNSIGNED:
            self._set(state="error", err="unsigned catalogue (set WDGO_MAPS_ALLOW_UNSIGNED=1 to allow)")
            return
        if signed and not _HEX64_RE.match(pack_sha):
            self._set(state="error", err="signed catalogue has no pinned manifest hash")
            return
        try:
            pid = _safe_id(self.id)
        except ValueError as e:
            self._set(state="error", err=str(e))
            return
        if not base.endswith("/"):
            base += "/"
        deadline = time.time() + DL_DEADLINE
        lock = _lock_for(pid)
        if not lock.acquire(blocking=False):
            self._set(state="error", err="another operation on this pack is in progress")
            return
        base_dir = maps_dir(self.app_dir)
        final = os.path.join(base_dir, pid)
        staging = None
        bak = None
        try:
            os.makedirs(base_dir, exist_ok=True)
            _recover_bak(base_dir, pid, final)           # restore a copy orphaned by a prior crash/retry
            staging = tempfile.mkdtemp(prefix=".dl-%s-" % pid, dir=base_dir)
            real_stage = os.path.realpath(staging)
            # 1) manifest (verify its hash first when the catalogue pinned it)
            self._set(state="manifest", file="pack.json")
            self._fetch(base + self.entry.get("pack", "pack.json"),
                        os.path.join(staging, "pack.json"),
                        0, pack_sha, deadline, MAX_MANIFEST_BYTES)
            with open(os.path.join(staging, "pack.json"), encoding="utf-8") as f:
                meta = json.loads(_read_text_capped(f, MAX_MANIFEST_BYTES))
            files = self._validate_manifest(meta)
            # 2) each block file, name-checked, size+sha-pinned
            for nm, nb, sha, _req in files:
                if self._cancel.is_set():
                    raise _Canceled()
                dest = os.path.join(staging, nm)
                if os.path.realpath(dest) != os.path.join(real_stage, nm):
                    raise ValueError("path escapes staging: %s" % nm)   # defence in depth
                self._set(state="downloading", file=nm)
                self._fetch(base + nm, dest, nb, sha, deadline, MAX_PACK_BYTES)
            # 3) atomic swap; keep the old install until the new one is in place.
            # bak has a UNIQUE leading-dot name (per attempt) so a retry can never
            # clobber a copy preserved by an earlier failed attempt; a scan skips it.
            self._set(state="installing", file="")
            bak = os.path.join(base_dir, ".bak-%s-%d-%d" % (pid, os.getpid(), time.monotonic_ns()))
            had_old = os.path.isdir(final)
            if had_old:
                os.rename(final, bak)
            try:
                os.rename(staging, final)
            except OSError:
                if had_old and not os.path.isdir(final):   # restore the previous install
                    try:
                        os.rename(bak, final)
                        bak = None                         # restored: nothing left to clean
                    except OSError:
                        pass                               # keep bak: it is the ONLY surviving copy
                raise
            staging = None                               # consumed by the rename
            self._set(state="done")
        except _Canceled:
            self._set(state="canceled")
        except Exception as e:
            self._set(state="error", err=str(e)[:120])
        finally:
            if staging:
                shutil.rmtree(staging, ignore_errors=True)
            # only drop bak when `final` is a good install; if final is missing,
            # bak is the last surviving copy and MUST be kept for recovery.
            if bak and os.path.isdir(bak) and os.path.isdir(final):
                shutil.rmtree(bak, ignore_errors=True)
            lock.release()


def _recover_bak(base_dir, pid, final):
    """If `final` is missing but a `.bak-<pid>-<pid#>-<ns>` copy survived a
    crashed/aborted install, restore the newest one so a retry never destroys the
    last good copy. Prunes older bak copies for this exact pack. The id is matched
    EXACTLY (numeric suffix), so pack 'region' never picks up 'region-west'."""
    if os.path.isdir(final):
        return
    bak_re = re.compile(r"^\.bak-" + re.escape(pid) + r"-\d+-\d+$")
    baks = []
    try:
        for nm in os.listdir(base_dir):
            if bak_re.match(nm):
                p = os.path.join(base_dir, nm)
                if os.path.isdir(p) and not os.path.islink(p):
                    try: baks.append((os.stat(p).st_mtime, p))
                    except OSError: pass
    except OSError:
        return
    if not baks:
        return
    baks.sort()
    newest = baks[-1][1]
    try:
        os.rename(newest, final)
    except OSError:
        return
    for _mt, p in baks[:-1]:
        shutil.rmtree(p, ignore_errors=True)


def _read_text_capped(fh, cap):
    data = fh.read(cap + 1)
    if len(data) > cap:
        raise ValueError("manifest exceeds %d bytes" % cap)
    return data


def delete_pack(app_dir, dirname):
    """Delete an installed pack by its on-disk FOLDER name. Returns (ok, msg).
    Refuses anything that is not a real directory that is a direct, non-symlink
    child of maps/wmp (never '..', a symlink, or the mesh cache)."""
    base = os.path.realpath(maps_dir(app_dir))
    if not isinstance(dirname, str) or "/" in dirname or "\\" in dirname \
            or dirname in (".", "..", "cache") or dirname.startswith("."):
        return False, "invalid pack"
    d = os.path.join(base, dirname)
    # the entry itself must not be a symlink, and must resolve to a direct child of base
    if os.path.islink(d) or not os.path.isdir(d):
        return False, "invalid pack"
    rd = os.path.realpath(d)
    if os.path.dirname(rd) != base or rd == base:
        return False, "invalid pack"
    lock = _lock_for(dirname)
    if not lock.acquire(blocking=False):
        return False, "pack is busy"
    try:
        shutil.rmtree(rd)
        return True, "deleted %s" % dirname
    except OSError as e:
        return False, str(e)[:80]
    finally:
        lock.release()
