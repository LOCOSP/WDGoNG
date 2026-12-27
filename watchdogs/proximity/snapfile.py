"""Where the proximity radio leaves its snapshot for the game, and how to read it.

The files used to sit under fixed names in the shared /tmp, where any local account
could put something else in their place. Now they live in a directory only this
user can enter, and a reader never blocks on, follows or swallows anything odd."""

import json
import os
import stat
import tempfile

MAX_BYTES = 256 * 1024


def _private(path):
    """Create `path` if needed; True only if it is a real directory of ours, closed to others."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError:
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o077


def runtime_dir():
    """A private directory in memory: /run for root, the user's own runtime directory
    otherwise, else a fresh random one."""
    base = "/run" if os.geteuid() == 0 else os.environ.get("XDG_RUNTIME_DIR", "")
    if base and os.path.isdir(base):
        path = os.path.join(base, "wdgong-prox")
        if _private(path):
            return path
    return tempfile.mkdtemp(prefix="wdgong-prox-")


def read_json(path):
    """(data, mtime) of a regular file we own, at most MAX_BYTES; raises OSError/ValueError."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_size > MAX_BYTES:
            raise ValueError("not our snapshot")
        raw = b""
        while len(raw) <= MAX_BYTES:
            part = os.read(fd, 65536)
            if not part:
                return json.loads(raw.decode("utf-8")), st.st_mtime
            raw += part
        raise ValueError("snapshot too large")
    finally:
        os.close(fd)
