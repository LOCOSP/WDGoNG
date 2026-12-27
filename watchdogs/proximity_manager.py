"""Host-side WDGWars proximity for WatchDogsGo.

Detects other WDGWars nodes (badges, other consoles) over BLE using the
uConsole's OWN hci0 controller — btmgmt to advertise a rotating identity, bleak
to scan — and resolves the ones we hold a key for. The maths lives in
watchdogs/proximity/prox.py, the SAME engine the Pimoroni badge runs, so the two
land in the same rotation slot and see each other.

WHY A SUBPROCESS, NOT A THREAD: the radio needs its own asyncio loop and root;
pyxel needs the main thread. Running both in one process fought the controller
and crashed the render loop. So the radio runs as a child process (peer.py) that
writes a JSON snapshot every window, and the game just reads and draws it. The
window can never take the radio down and vice versa.

CONTROLLER SHARING: the ESP32 BT features (scan_bt, sniffer, evil twin) use the
ESP32's radio over serial and do NOT touch hci0 — but the HOST BT features
(bt_ducky, race_attack, the watch link) do. Call pause() before those and
resume() after, so proximity yields hci0 for the duration.
"""

import json
import os
import subprocess
import sys
import time

from .proximity import snapfile

_HERE = os.path.dirname(os.path.abspath(__file__))
PEER_SCRIPT = os.path.join(_HERE, "proximity", "peer.py")

_CFG_DIR = os.path.expanduser("~/.watchdogs")
SECRET_FILE = os.path.join(_CFG_DIR, "prox_secret")
KEYS_FILE = os.path.join(_CFG_DIR, "prox_keys.json")
ENABLED_FILE = os.path.join(_CFG_DIR, "prox_enabled")

# No built-in shared secret: a hardcoded default would give every unconfigured
# install the SAME predictable BLE identity. Instead each device mints its own
# random secret on first use (unique identity), and the WDGWars portal can drop
# the real team secret + resolution keys into ~/.watchdogs to join a team.
INSTALL_SECRET_FILE = os.path.join(_CFG_DIR, "prox_install_secret")
DEFAULT_KNOWN = {}

ADV_SECS = "3"
SCAN_SECS = "6"
STALE_S = 20.0            # snapshot older than this = radio not really reporting
POLL_MIN_S = 0.4         # re-read the snapshot at most this often


class ProximityManager:
    def __init__(self, snapshot=None):
        run = os.path.dirname(snapshot) if snapshot else snapfile.runtime_dir()
        self.snapshot = snapshot or os.path.join(run, "snap.json")
        self.log_path = os.path.join(run, "peer.log")
        self.proc = None            # scanner (scan-only) process
        self._adv_proc = None       # BlueZ dbus advertiser process
        self.enabled = False            # proximity: be visible to other players and see them
        self.devices = False            # device watch: recognise everything around (listens only)
        self.paused = False             # the adapter is not ours now: nothing runs
        self.quiet = False              # stopped by the player: listening only, no advertising
        self.air_path = os.path.join(run, "devices.json")
        self._air_mtime = 0.0
        self._snap = {}
        self._snap_mtime = 0.0
        self._last_poll = 0.0
        self._last_spawn = 0.0
        self._respawn_backoff = 5.0     # don't relaunch a dying child faster than this

    # ── config ───────────────────────────────────────────────────────────
    def _secret(self):
        # A configured team secret (from the portal) takes priority.
        try:
            s = open(SECRET_FILE).read().strip()
            if s:
                return s
        except Exception:
            pass
        return self._install_secret()

    @staticmethod
    def _install_secret():
        """This device's own random proximity secret: stable across runs but
        UNIQUE per install, so an unconfigured device never broadcasts a shared,
        predictable identity. Generated once and persisted 0600."""
        try:
            s = open(INSTALL_SECRET_FILE).read().strip()
            if s:
                return s
        except Exception:
            pass
        import secrets as _secrets
        s = _secrets.token_hex(16)
        try:
            os.makedirs(_CFG_DIR, exist_ok=True)
            fd = os.open(INSTALL_SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(s)
        except Exception:
            pass
        return s

    def _known(self):
        try:
            with open(KEYS_FILE) as f:
                d = json.load(f)
            if isinstance(d, dict) and d:
                return {str(k): str(v) for k, v in d.items()}
        except Exception:
            pass
        return dict(DEFAULT_KNOWN)

    def wanted(self):
        """Persisted on/off preference (default ON)."""
        try:
            return open(ENABLED_FILE).read().strip() != "0"
        except Exception:
            return True

    def _remember(self, on):
        try:
            os.makedirs(_CFG_DIR, exist_ok=True)
            with open(ENABLED_FILE, "w") as f:
                f.write("1" if on else "0")
        except Exception:
            pass

    # ── process control ──────────────────────────────────────────────────
    def _spawn(self):
        """Bring the two child processes in line with what is wanted now."""
        if self.running():
            if not self._want_adv():
                self._end(self._adv_proc); self._adv_proc = None
            return
        # running() is True only when every WANTED proc lives; if one died we must clear the
        # survivor before respawning, or we orphan it and leak processes fighting hci0.
        self._kill()
        if self.paused or not (self.enabled or self.devices):
            return
        self._last_spawn = time.time()
        # SCANNER: scan-only (continuous, reliable) -> sees peers + writes the snapshot.
        # We no longer advertise from the peer: btmgmt add-adv is unusable on this UART
        # controller (never registers an instance). Advertising runs in a SECOND process
        # via the BlueZ D-Bus API (dbus_adv), which BlueZ can do alongside the scan.
        # Secrets (ours AND the resolution keys of other players) never go into
        # argv -- /proc/<pid>/cmdline is world-readable. Both children get them as
        # JSON / one line on a private stdin pipe instead.
        args = [sys.executable, PEER_SCRIPT, "--scan-only", "--config-stdin",
                "--snapshot", self.snapshot]
        if self.devices:
            args += ["--devices", self.air_path]
        self._scan_air = self.devices
        cfg = json.dumps({"secret": self._secret(), "know": self._known()})
        # Sanitize the env: the game runs under `sudo -E` so the child would inherit
        # XDG_RUNTIME_DIR=/run/user/1000 (the login user's) while running as root, which
        # makes dbus/bleak hang on controller setup — the scan never starts and no
        # snapshot is ever written. Point the child at root's runtime dir and a sane
        # PATH (btmgmt lives in /usr/bin), and drop the Wayland/display vars it never needs.
        env = dict(os.environ)
        for _k in ("XDG_RUNTIME_DIR", "WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY",
                   "DBUS_SESSION_BUS_ADDRESS"):
            env.pop(_k, None)
        env["WDG_GAME_PID"] = str(os.getpid())   # the children end when this process is gone
        env["PYTHONUNBUFFERED"] = "1"            # so the peer log flushes (diagnosis)
        _path = env.get("PATH", "")
        if "/usr/bin" not in _path:
            env["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin" + ((":" + _path) if _path else "")
        _repo = os.path.dirname(os.path.dirname(os.path.dirname(PEER_SCRIPT)))
        # The advertiser echoes the fingerprints the scanner hears (snapshot "echo").
        adv_args = [sys.executable, "-m", "watchdogs.proximity.dbus_adv",
                    "--secret-stdin", "--echo-file", self.snapshot]
        _log = None
        try:
            _log = self._open_log()
            self.proc = subprocess.Popen(
                args, stdin=subprocess.PIPE, stdout=_log, stderr=_log,
                close_fds=True, env=env)
            self._feed(self.proc, cfg + "\n")
            if self._want_adv():
                self._adv_proc = subprocess.Popen(
                    adv_args, stdin=subprocess.PIPE, stdout=_log, stderr=_log,
                    close_fds=True, env=env, cwd=_repo)
                self._feed(self._adv_proc, self._secret() + "\n")
        except Exception:
            # A partial start must not orphan the child that did start: end (and
            # reap) whatever is running before dropping the handles.
            self._kill()
        finally:
            if _log is not None:
                try: _log.close()    # children kept their own dup; don't leak the parent's fd
                except Exception: pass

    def _open_log(self):
        """The shared child log, opened without following a symlink and kept 0600.
        Truncated on the first spawn of a game run so output of older builds
        (which printed the secret) does not linger."""
        flags = (os.O_WRONLY | os.O_CREAT | os.O_APPEND
                 | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
        if not getattr(self, "_log_reset", False):
            flags |= os.O_TRUNC
        fd = os.open(self.log_path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        self._log_reset = True
        return os.fdopen(fd, "a")

    @staticmethod
    def _feed(p, text):
        """Hand a child its config on stdin, then close the pipe."""
        try:
            p.stdin.write(text.encode("utf-8"))
        finally:
            try:
                p.stdin.close()
            except Exception:
                pass

    @staticmethod
    def _end(p):
        if p is not None:
            try:
                p.terminate()
                try:
                    p.wait(timeout=2)
                except Exception:
                    p.kill()
                    p.wait(timeout=2)        # reap it: no zombie, hci0 really free
            except Exception:
                pass

    def _kill(self):
        self._end(self.proc)
        self._end(getattr(self, "_adv_proc", None))
        self.proc = None
        self._adv_proc = None

    def running(self):
        scan_ok = self.proc is not None and self.proc.poll() is None
        adv = getattr(self, "_adv_proc", None)
        adv_ok = adv is not None and adv.poll() is None
        return scan_ok and (adv_ok or not self._want_adv()) and self._scan_air == self.devices

    def _want_adv(self):
        return self.enabled and not self.quiet

    _scan_air = False                   # the running scanner was started for the device watch

    # ── public API ───────────────────────────────────────────────────────
    def start(self, spawn=True):
        """Turn proximity on (and remember it). spawn=False: the adapter is not free
        now, so it stays paused until resume()."""
        self.enabled = True
        self.paused = not spawn
        self._remember(True)
        self._spawn() if spawn else self._kill()

    def stop(self):
        """Turn proximity off (and remember it)."""
        self.enabled = False
        self._remember(False)
        if self.devices and not self.paused:
            self._spawn()                        # the device watch keeps listening
        else:
            self.paused = self.paused and self.devices
            self._kill()

    def toggle(self):
        if self.enabled:
            self.stop()
        else:
            self.start()
        return self.enabled

    def pause(self):
        """Yield hci0 to a host-BT operation; stays 'enabled' so resume() knows."""
        if (self.enabled or self.devices) and not self.paused:
            self.paused = True
            self._kill()

    def resume(self, quiet=False):
        """The adapter is ours (again). quiet: listen for devices, but do not advertise."""
        if not (self.enabled or self.devices):
            return
        if self.paused or quiet != self.quiet:
            self.paused, self.quiet = False, quiet
            self._spawn()

    def watch_devices(self, on, spawn=True):
        """Device watch on/off, next to proximity. spawn=False: the adapter is busy."""
        self.devices = on
        if on and not spawn:
            self.paused = True
            self._kill()
        elif not self.paused:
            self._spawn()
        if not on and not self.enabled:
            self.paused = False
            self._kill()

    def heard(self):
        """The devices of the last second, once; [] when there is nothing new."""
        if not self.devices or self.paused:
            return []
        try:
            mtime = os.stat(self.air_path, follow_symlinks=False).st_mtime
            if mtime == self._air_mtime or abs(time.time() - mtime) > 10.0:   # old: another run
                return []
            data, self._air_mtime = snapfile.read_json(self.air_path)
            return data["list"] if isinstance(data.get("list"), list) else []
        except (OSError, ValueError, KeyError, AttributeError):
            return []

    def shutdown(self):
        """Kill the child on app exit WITHOUT changing the on/off preference."""
        self._kill()

    def tick(self, now=None):
        """Call once per frame. Keeps the child alive when it should be, and
        refreshes the snapshot at a modest rate. Cheap; safe to call at 30 fps."""
        now = now or time.time()
        if ((self.enabled or self.devices) and not self.paused and not self.running()
                and now - self._last_spawn >= self._respawn_backoff):
            # respawn a died child; ever more slowly when it keeps dying (no adapter)
            self._respawn_backoff = min(300.0, self._respawn_backoff * 2)
            self._spawn()
        elif now - self._last_spawn > 60.0 and self.running():
            self._respawn_backoff = 5.0
        if now - self._last_poll >= POLL_MIN_S:
            self._last_poll = now
            try:
                if os.stat(self.snapshot, follow_symlinks=False).st_mtime != self._snap_mtime:
                    snap, mtime = snapfile.read_json(self.snapshot)
                    if isinstance(snap, dict):
                        self._snap = snap
                    self._snap_mtime = mtime
            except Exception:
                pass

    # ── view for drawing ─────────────────────────────────────────────────
    def fresh(self):
        return bool(self._snap) and (time.time() - self._snap_mtime) < STALE_S

    def rows(self):
        return self._snap.get("rows", []) if self.fresh() else []

    def my_ident(self):
        return self._snap.get("my_ident", "") if self.fresh() else ""

    def meeting(self):
        return self._snap.get("meet") if self.fresh() else None

    def strangers(self):
        """Unresolved peers as display rows (<Model>-XXXX), strongest first."""
        return self._snap.get("strangers", []) if self.fresh() else []

    def unknown(self):
        return self._snap.get("unknown", 0) if self.fresh() else 0

    def status_text(self):
        if not self.enabled:
            return "PROX OFF"
        if self.paused or self.quiet:
            return "PROX HOLD"
        if not self.fresh():
            return "PROX ..."
        rows = self.rows()
        near = sum(1 for r in rows if r.get("mutual"))
        if not rows:
            return "PROX SCAN"
        return "PROX %d/%d" % (near, len(rows))
