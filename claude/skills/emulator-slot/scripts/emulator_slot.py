#!/usr/bin/env python3
"""Emulator slots for agents (NFX-336): at most two read-only instances of one base AVD, never a new AVD per ticket.

Python 3.11+, standard library only. macOS and Linux. Usage and exit codes: the emulator-slot skill's SKILL.md.

Every slot boots the AVD `agent-base` with -read-only, so each instance writes to its own throwaway overlay in the
emulator's temp folder and nothing an app does survives a restart or reaches the other slot (spike on NFX-336).

State: one folder per port in <user cache>/nousfx/emulator-slots (NOUSFX_EMULATOR_SLOT_DIR overrides it), holding
lease.json: worktree, emulator PID, the acquiring PID and a boot deadline while booting, and the expiry. The caller's
shell PID is not used, because the emulator outlives it.

Every decision on a lease (take a port, judge it stale, extend it) runs under one short flock on <state>/.lock, which
the kernel drops if the holder dies. Freeing a slot renames its folder to port-<n>.freeing-<time>-<pid> under that
lock, then stops the emulator outside it. While that folder exists the port counts as draining and no acquire takes
it, so a new emulator never starts on a port the old one still holds. The emulator is stopped only when the PID's
command line still says `-avd agent-base -port <port>`, so a reused PID is never killed.

Environment (tests and tuning): NOUSFX_EMULATOR_SLOT_DIR, NOUSFX_EMULATOR_SLOT_WAIT (seconds to wait for a busy
slot, default 75), NOUSFX_EMULATOR_SLOT_BOOT_TIMEOUT (default 240), ANDROID_HOME or ANDROID_SDK_ROOT,
ANDROID_AVD_HOME, ANDROID_TMP.
"""
import argparse
import contextlib
import fcntl
import glob
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

AVD = "agent-base"
IMAGE = "system-images;android-34;google_apis_playstore;arm64-v8a"
DEVICE = "pixel_9"
PORTS = (5570, 5572)
FLAGS = ("-read-only", "-no-snapshot-save", "-no-boot-anim", "-no-audio", "-no-window")
SNAPSHOT_SAVING_SETUP_FLAGS = ("-no-boot-anim", "-no-audio", "-no-window")
IDLE_SECONDS = 50 * 60
POLL_SECONDS = 2
OVERLAY_MIN_AGE_SECONDS = 5 * 60
STOP_WAIT_SECONDS = 30
GRACE_SECONDS = 60
SETTLE_BEFORE_SNAPSHOT_SECONDS = 30

ENV_DIR = "NOUSFX_EMULATOR_SLOT_DIR"
ENV_WAIT = "NOUSFX_EMULATOR_SLOT_WAIT"
ENV_BOOT = "NOUSFX_EMULATOR_SLOT_BOOT_TIMEOUT"

OK, NOTHING, NO_SETUP, BUSY, BOOT_FAILED, WRITABLE = 0, 1, 2, 3, 4, 5
MISSING_IMAGE, MISSING_AVD, MISSING_SNAPSHOT = "image", "avd", "snapshot"


def home_dir():
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError):
        return os.path.expanduser("~")


def state_dir(env=None):
    env = os.environ if env is None else env
    if env.get(ENV_DIR):
        return env[ENV_DIR]
    if sys.platform == "darwin":
        base = os.path.join(home_dir(), "Library", "Caches")
    else:
        base = env.get("XDG_CACHE_HOME") or os.path.join(home_dir(), ".cache")
    return os.path.join(base, "nousfx", "emulator-slots")


def env_seconds(name, default):
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value >= 0 else default


def alive(pid):
    if not pid:
        return False
    try:
        if os.waitpid(pid, os.WNOHANG)[0]:
            return False  # kill(pid, 0) succeeds on an exited child until it is waited on, so reap it first
    except ChildProcessError:
        pass
    except OSError:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def well_formed(lease):
    """A lease whose fields have the types the code compares and signals with; anything else counts as unreadable."""
    if not isinstance(lease, dict) or not isinstance(lease.get("worktree"), str):
        return False
    timed = ("started", "expires", "boot_deadline") if lease.get("state") == "booting" else ("started", "expires")
    numbers = all(isinstance(lease.get(k), (int, float)) and not isinstance(lease.get(k), bool) for k in timed)
    pids = all(lease.get(k) is None or (isinstance(lease.get(k), int) and not isinstance(lease.get(k), bool))
               for k in ("pid", "acquirer"))
    return numbers and pids and lease.get("state") in ("booting", "ready")


def emulator_args(command):
    """(avd, port, read_only) from an emulator command line, or None when it names no AVD."""
    words = (command or "").split()
    pairs = dict(zip(words, words[1:]))
    if "-avd" not in pairs:
        return None
    return pairs["-avd"], pairs.get("-port"), "-read-only" in words


def is_slot_command(command, port):
    """True when a command line is the emulator for agent-base on this port."""
    args = emulator_args(command)
    return bool(args) and args[0] == AVD and args[1] == str(port)


class System:
    """Everything that touches the SDK, adb or other processes. Tests replace it."""

    def __init__(self):
        env = os.environ
        default = ("Library", "Android", "sdk") if sys.platform == "darwin" else ("Android", "Sdk")
        self.sdk = env.get("ANDROID_HOME") or env.get("ANDROID_SDK_ROOT") or os.path.join(home_dir(), *default)
        self.avd_home = env.get("ANDROID_AVD_HOME") or os.path.join(home_dir(), ".android", "avd")

    def tool(self, *parts):
        return os.path.join(self.sdk, *parts)

    def setup_problem(self):
        """None when the base AVD and its clean snapshot are there, else (MISSING_*, message)."""
        image = self.tool("system-images", *IMAGE.split(";")[1:])
        if not os.path.isdir(image):
            return MISSING_IMAGE, f"system image {IMAGE} is not installed ({image})"
        if not os.path.isfile(os.path.join(self.avd_home, f"{AVD}.ini")):
            return MISSING_AVD, f"AVD {AVD} does not exist"
        if not os.path.isdir(os.path.join(self.avd_home, f"{AVD}.avd", "snapshots", "default_boot")):
            return MISSING_SNAPSHOT, f"AVD {AVD} has no clean default_boot snapshot"
        return None

    def writable_pids(self):
        """PIDs running agent-base without -read-only (for example from Android Studio)."""
        out = subprocess.run(["ps", "-ww", "-axo", "pid=,command="], capture_output=True, text=True).stdout
        pids = []
        for line in out.splitlines():
            pid, _, command = line.strip().partition(" ")
            args = emulator_args(command)
            if pid.isdigit() and args and args[0] == AVD and not args[2]:
                pids.append(int(pid))
        return pids

    def command(self, pid):
        if not pid:
            return None
        out = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True,
                             text=True).stdout.strip()
        return out or None

    def start(self, port, log_path, flags=FLAGS):
        with open(log_path, "wb") as log:
            proc = subprocess.Popen([self.tool("emulator", "emulator"), "-avd", AVD, "-port", str(port), *flags],
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        return proc.pid

    def adb(self, port, *args, timeout=10):
        try:
            return subprocess.run([self.tool("platform-tools", "adb"), "-s", f"emulator-{port}", *args],
                                  capture_output=True, text=True, timeout=timeout).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def booted(self, port):
        return self.adb(port, "shell", "getprop", "sys.boot_completed") == "1"

    def ask_stop(self, port):
        self.adb(port, "emu", "kill")

    def overlay_dir(self):
        user = os.environ.get("USER") or os.path.basename(home_dir())
        return os.environ.get("ANDROID_TMP") or os.path.join("/tmp", f"android-{user}")

    def open_paths(self, paths):
        """The subset of paths some process holds open. A path lsof cannot answer for counts as held."""
        held = set()
        for path in paths:
            try:
                r = subprocess.run(["lsof", "-t", "--", path], capture_output=True, text=True)
            except OSError:
                return set(paths)
            if r.stdout.strip() or r.returncode != 1 or r.stderr.strip():
                held.add(path)
        return held

    def create_avd(self):
        return subprocess.run([self.tool("cmdline-tools", "latest", "bin", "avdmanager"), "create", "avd",
                               "-n", AVD, "-k", IMAGE, "-d", DEVICE], input="no\n", text=True).returncode


class Slots:
    def __init__(self, system, root=None, out=None, now=time.time):
        self.sys = system
        self.root = root or state_dir()
        self.out = out or sys.stderr
        self.now = now

    def say(self, text):
        print(text, file=self.out, flush=True)

    def folder(self, port):
        return os.path.join(self.root, f"port-{port}")

    @contextlib.contextmanager
    def locked(self):
        """The short lock every lease decision runs under; never held while an emulator boots or stops."""
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(self.root, ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def read(self, port):
        try:
            with open(os.path.join(self.folder(port), "lease.json"), encoding="utf-8") as f:
                lease = json.load(f)
        except (OSError, ValueError):
            return None
        return lease if well_formed(lease) else None

    def write(self, port, lease):
        folder = self.folder(port)
        fd, tmp = tempfile.mkstemp(prefix=".lease-", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(lease, f)
            os.replace(tmp, os.path.join(folder, "lease.json"))
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(tmp)
            raise

    def stale_reason(self, port):
        """Why this taken slot should be freed, or None to keep it. Call under the lock."""
        if not os.path.isdir(self.folder(port)):
            return None
        lease = self.read(port)
        if lease is None:
            return "no readable lease"
        if lease.get("state") == "booting":
            if not alive(lease.get("acquirer")):
                return "its acquire stopped while booting"
            if self.now() > lease.get("boot_deadline", 0) + GRACE_SECONDS:
                return "its boot never finished"
            return None
        if not is_slot_command(self.sys.command(lease.get("pid")), port):
            return "its emulator is gone"
        if not os.path.isdir(lease.get("worktree") or ""):
            return "its worktree no longer exists"
        if lease.get("expires", 0) < self.now():
            return "its lease expired"
        return None

    def take(self, port):
        """Under the lock: move the slot folder aside, marking the port draining. (lease, folder) or None."""
        lease = self.read(port) or {}
        claimed = f"{self.folder(port)}.freeing-{int(self.now())}-{os.getpid()}"
        try:
            os.rename(self.folder(port), claimed)
        except OSError:
            return None
        return lease, claimed

    def finish(self, port, taken, reason):
        """Outside the lock: stop the emulator if it is still ours, then end the draining."""
        lease, claimed = taken
        pid = lease.get("pid")
        if pid and is_slot_command(self.sys.command(pid), port):
            self.stop(port, pid)
        elif pid and alive(pid):
            self.say(f"emulator-{port}: PID {pid} is no longer that emulator; not killing it")
        shutil.rmtree(claimed, ignore_errors=True)
        self.say(f"freed emulator-{port} ({lease.get('worktree') or 'unknown owner'}): {reason}")

    def free(self, port, reason):
        with self.locked():
            taken = self.take(port)
        if taken:
            self.finish(port, taken, reason)
        return bool(taken)

    def draining(self, port):
        """True while a freed emulator on this port may still be stopping. Call under the lock."""
        for path in glob.glob(f"{self.folder(port)}.freeing-*"):
            try:
                since = int(os.path.basename(path).split(".freeing-")[1].split("-")[0])
            except (IndexError, ValueError):
                since = 0
            if self.now() - since <= STOP_WAIT_SECONDS + GRACE_SECONDS:
                return True
            shutil.rmtree(path, ignore_errors=True)
        return False

    def stop(self, port, pid):
        self.sys.ask_stop(port)
        end = time.monotonic() + STOP_WAIT_SECONDS
        while alive(pid) and time.monotonic() < end:
            time.sleep(0.2)
        if alive(pid) and is_slot_command(self.sys.command(pid), port):
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)

    def reap_slots(self):
        freed = []
        with self.locked():
            for port in PORTS:
                reason = self.stale_reason(port)
                taken = self.take(port) if reason else None
                if taken:
                    freed.append((port, taken, reason))
        for port, taken, reason in freed:
            self.finish(port, taken, reason)

    def reap(self):
        self.reap_slots()
        self.reap_overlays()

    def reap_overlays(self):
        """Delete overlays a killed emulator left behind: no process holds them and they are not fresh."""
        old = []
        for path in glob.glob(os.path.join(self.sys.overlay_dir(), "emulator-*.qcow2")):
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and self.now() - st.st_mtime > OVERLAY_MIN_AGE_SECONDS:
                old.append(path)
        held = self.sys.open_paths(old)
        for path in old:
            if path not in held:
                try:
                    os.remove(path)
                    self.say(f"deleted orphan overlay {path}")
                except OSError:
                    pass

    def owned_by(self, worktree):
        for port in PORTS:
            lease = self.read(port)
            if lease and lease.get("worktree") == worktree:
                return port, lease
        return None, None

    def owners(self):
        lines = []
        for port in PORTS:
            lease = self.read(port) or {}
            age = f"{(self.now() - lease['started']) / 60:.0f} min" if "started" in lease else "unknown age"
            lines.append(f"  emulator-{port}: {lease.get('worktree', 'unknown owner')} ({age})")
        return "\n".join(lines)

    def claim(self, port, lease):
        """Under the lock: take a free, not draining port for this lease. False when it is not free."""
        if self.draining(port):
            return False
        try:
            os.mkdir(self.folder(port), 0o700)
        except FileExistsError:
            return False
        self.write(port, lease)
        return True

    def new_lease(self, port, worktree, boot_seconds):
        started = self.now()
        return {"port": port, "worktree": worktree, "pid": None, "acquirer": os.getpid(), "state": "booting",
                "started": started, "boot_deadline": started + boot_seconds, "expires": started + IDLE_SECONDS}

    def own_slot(self, worktree):
        """Under the lock: ('reuse', port) | ('booting', port) | ('stale', port, taken, reason) | None."""
        port, lease = self.owned_by(worktree)
        if port is None:
            return None
        reason = self.stale_reason(port)
        if reason:
            taken = self.take(port)
            return ("stale", port, taken, reason) if taken else None
        if lease.get("state") == "ready":
            lease["expires"] = self.now() + IDLE_SECONDS
            self.write(port, lease)
            return "reuse", port
        return "booting", port

    def acquire(self, worktree):
        with self.locked():
            own = self.own_slot(worktree)
        if own and own[0] == "reuse":
            self.say(f"reusing emulator-{own[1]}; lease extended")
            print(f"emulator-{own[1]}")
            return OK
        if own and own[0] == "booting":
            self.say(f"another acquire for {worktree} is still booting emulator-{own[1]}; wait for it")
            return BUSY
        if own:
            self.finish(own[1], own[2], own[3])
        problem = self.sys.setup_problem()
        if problem:
            self.say(f"{problem[1]}. Ask Cesar to run: python3 ~/.agents/skills/emulator-slot/scripts/emulator_slot.py setup")
            return NO_SETUP
        writable = self.sys.writable_pids()
        if writable:
            self.say(f"{AVD} is open writable (PID {', '.join(map(str, writable))}), probably from Android Studio. "
                     "Close it: slots only boot it read-only.")
            return WRITABLE
        boot_seconds = env_seconds(ENV_BOOT, 240)
        deadline = time.monotonic() + env_seconds(ENV_WAIT, 75)
        self.reap_overlays()
        said = False
        while True:
            self.reap_slots()
            with self.locked():
                mine = self.owned_by(worktree)[0]
                port = None if mine is not None else self.claim_any(worktree, boot_seconds)
            if mine is not None:
                self.say(f"another acquire for {worktree} took emulator-{mine} meanwhile; run acquire again to reuse it")
                return BUSY
            if port is not None:
                lease = self.read(port)
                return self.boot(port, lease, boot_seconds)
            left = deadline - time.monotonic()
            if left <= 0:
                self.say(f"both emulator slots are busy:\n{self.owners()}")
                return BUSY
            if not said:
                self.say("both emulator slots are busy; waiting")
                said = True
            time.sleep(min(POLL_SECONDS, left))

    def claim_any(self, worktree, boot_seconds):
        """Under the lock: the first port claimed for this worktree, or None when both are taken or draining."""
        for port in PORTS:
            if self.claim(port, self.new_lease(port, worktree, boot_seconds)):
                return port
        return None

    def log_path(self, port):
        """The last boot log of a port, kept outside the slot folder so it outlives a failed boot."""
        return os.path.join(self.root, f"emulator-{port}.log")

    def boot(self, port, lease, boot_seconds):
        pid = self.sys.start(port, self.log_path(port))
        end = time.monotonic() + boot_seconds
        state = "pid"
        while True:
            try:
                if state == "pid":
                    lease["pid"] = pid
                    self.write(port, lease)
                    state = "booting"
                if not alive(pid):
                    self.free(port, "its emulator exited while booting")
                    self.say(f"boot log: {self.log_path(port)}")
                    return BOOT_FAILED
                if self.sys.booted(port):
                    lease.update(state="ready", expires=self.now() + IDLE_SECONDS)
                    self.write(port, lease)
                    print(f"emulator-{port}")
                    return OK
            except FileNotFoundError:
                self.stop(port, pid)
                self.say(f"emulator-{port} was released while it booted")
                return BOOT_FAILED
            if time.monotonic() >= end:
                self.free(port, "boot timed out")
                self.say(f"boot log: {self.log_path(port)}")
                return BOOT_FAILED
            time.sleep(min(POLL_SECONDS, max(0.0, end - time.monotonic())))

    def refresh(self, worktree):
        with self.locked():
            port, lease = self.owned_by(worktree)
            reason = self.stale_reason(port) if port is not None else None
            taken = self.take(port) if reason else None
            if port is not None and not reason:
                lease["expires"] = self.now() + IDLE_SECONDS
                self.write(port, lease)
        if port is None:
            self.say(f"no emulator slot for {worktree}")
            return NOTHING
        if reason:
            if taken:
                self.finish(port, taken, reason)
            self.say(f"emulator-{port} was no longer usable ({reason}); acquire a new one")
            return NOTHING
        self.say(f"emulator-{port}: lease extended by {IDLE_SECONDS // 60} min")
        return OK

    def release(self, worktree):
        with self.locked():
            port, lease = self.owned_by(worktree)
            booting = port is not None and lease.get("state") == "booting" and not self.stale_reason(port)
            taken = self.take(port) if port is not None and not booting else None
        if port is None:
            self.say(f"no emulator slot for {worktree}")
            return NOTHING
        if booting:
            self.say(f"emulator-{port} is still booting for {worktree}; release it once acquire returns")
            return BUSY
        if taken:
            self.finish(port, taken, "released")
        return OK

    def hold_all_ports(self, boot_seconds):
        """Claim every port for setup, or none: the writable boot must be the only agent-base running."""
        with self.locked():
            held = [p for p in PORTS if self.claim(p, self.new_lease(p, "setup", boot_seconds))]
            if len(held) == len(PORTS):
                return True
            for p in held:
                shutil.rmtree(self.folder(p), ignore_errors=True)
            return False

    def setup(self):
        problem = self.sys.setup_problem()
        if problem is None:
            self.say(f"{AVD} is ready")
            return OK
        kind, message = problem
        if kind == MISSING_IMAGE:
            self.say(f"{message}. Install it: {self.sys.tool('cmdline-tools', 'latest', 'bin', 'sdkmanager')} "
                     f"\"{IMAGE}\"")
            return NO_SETUP
        if self.sys.writable_pids():
            self.say(f"{AVD} is already open writable; close it first")
            return WRITABLE
        if kind == MISSING_AVD and self.sys.create_avd() != 0:
            self.say(f"avdmanager could not create {AVD}")
            return NO_SETUP
        boot_seconds = env_seconds(ENV_BOOT, 240) * 2 + SETTLE_BEFORE_SNAPSHOT_SECONDS
        if not self.hold_all_ports(boot_seconds):
            self.say("a slot is in use; release it before saving the base snapshot")
            return BUSY
        port = PORTS[0]
        log = os.path.join(self.root, "setup.log")
        pid = self.sys.start(port, log, SNAPSHOT_SAVING_SETUP_FLAGS)
        lease = self.read(port)
        lease["pid"] = pid
        self.write(port, lease)
        end = time.monotonic() + boot_seconds - SETTLE_BEFORE_SNAPSHOT_SECONDS
        ok = True
        while not self.sys.booted(port):
            if time.monotonic() > end or not alive(pid):
                self.say(f"the setup boot failed; see {log}")
                ok = False
                break
            time.sleep(POLL_SECONDS)
        if ok:
            time.sleep(SETTLE_BEFORE_SNAPSHOT_SECONDS)
        for p in PORTS:
            self.free(p, "setup done")  # a clean `emu kill` of the writable boot saves default_boot
        if not ok:
            return BOOT_FAILED
        problem = self.sys.setup_problem()
        self.say(problem[1] if problem else f"{AVD} is ready")
        return NO_SETUP if problem else OK


def worktree_of(path):
    path = os.path.realpath(path)
    try:
        top = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True).stdout.strip()
    except OSError:
        top = ""
    return os.path.realpath(top) if top else path


USAGE, CRASHED = 64, 70


class Parser(argparse.ArgumentParser):
    """Exits USAGE on a bad command line, so it never reads as one of the documented outcomes."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(USAGE, f"{self.prog}: error: {message}\n")


def main(argv=None, system=None):
    parser = Parser(description="Read-only emulator slots for agents (agent-base, ports 5570, 5572)")
    parser.add_argument("command", choices=["setup", "acquire", "refresh", "release", "reap"])
    parser.add_argument("--worktree", default=os.getcwd(), help="owner of the slot (default: this git worktree)")
    args = parser.parse_args(argv)
    slots = Slots(system or System())
    if args.command == "setup":
        return slots.setup()
    if args.command == "reap":
        slots.reap()
        return OK
    return getattr(slots, args.command)(worktree_of(args.worktree))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(CRASHED)
