#!/usr/bin/env python3
"""iOS simulator slots for agents (NFX-341): at most two throwaway clones of two base simulators.

Python 3.11+, standard library only. macOS only. Usage and exit codes: the simulator-slot skill's SKILL.md.

`setup` makes one base per device kind and boots it once. Agents never boot a base: `acquire` clones it, boots
the clone and prints its UDID, and `release` deletes the clone, so nothing an app does survives.

State: one folder per slot in <user cache>/nousfx/simulator-slots (NOUSFX_SIMULATOR_SLOT_DIR overrides it), holding
lease.json: worktree, kind, clone name and UDID, the acquiring PID and a boot deadline while booting, and the
expiry. The name is written before `simctl clone` runs, so a clone can never exist without a record.

Every decision on a lease runs under one short flock on <state>/.lock. Freeing a slot renames its folder to
slot-<n>.freeing-<time>-<pid> under that lock, then deletes the clone outside it. A delete that fails puts the
record back, so it is retried and never forgotten. Only a simulator whose name is recorded in a lease and starts
with `agent-slot-` is ever deleted.

Environment (tests and tuning): NOUSFX_SIMULATOR_SLOT_DIR, NOUSFX_SIMULATOR_SLOT_WAIT (seconds to wait for a busy
slot, default 75), NOUSFX_SIMULATOR_SLOT_BOOT_TIMEOUT (default 240).
"""
import argparse
import contextlib
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

try:
    import fcntl
except ImportError:  # Windows: main() refuses before any lock is taken
    fcntl = None

PREFIX = "agent-slot-"
KINDS = {
    "iphone": ("agent-base-iphone", "com.apple.CoreSimulator.SimDeviceType.iPhone-17"),
    "ipad": ("agent-base-ipad", "com.apple.CoreSimulator.SimDeviceType.iPad-Pro-13-inch-M5-12GB"),
}
SLOTS = (1, 2)
IDLE_SECONDS = 50 * 60
POLL_SECONDS = 2
GRACE_SECONDS = 60
DRAIN_SECONDS = 5 * 60
SIMCTL_SECONDS = 60
SETTLE_SECONDS = 30

ENV_DIR = "NOUSFX_SIMULATOR_SLOT_DIR"
ENV_WAIT = "NOUSFX_SIMULATOR_SLOT_WAIT"
ENV_BOOT = "NOUSFX_SIMULATOR_SLOT_BOOT_TIMEOUT"

OK, NOTHING, NO_SETUP, BUSY, FAILED, BASE_BOOTED = 0, 1, 2, 3, 4, 5
USAGE, CRASHED = 64, 70
SETUP_COMMAND = "python3 ~/.agents/skills/simulator-slot/scripts/simulator_slot.py setup"


class SimError(Exception):
    """simctl failed or timed out."""


def home_dir():
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError, AttributeError):
        return os.path.expanduser("~")


def state_dir(env=None):
    env = os.environ if env is None else env
    return env.get(ENV_DIR) or os.path.join(home_dir(), "Library", "Caches", "nousfx", "simulator-slots")


def env_seconds(name, default):
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value >= 0 else default


def alive(pid):
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def version_key(text):
    return tuple(int(part) if part.isdigit() else 0 for part in str(text).split("."))


def well_formed(lease):
    """A lease whose fields have the types the code compares and deletes by; anything else counts as unreadable."""
    if not isinstance(lease, dict) or lease.get("kind") not in KINDS or lease.get("state") not in ("booting", "ready"):
        return False
    if not all(isinstance(lease.get(k), str) for k in ("worktree", "name")) or not lease["name"].startswith(PREFIX):
        return False
    timed = ("started", "expires", "boot_deadline")
    if not all(type(lease.get(k)) in (int, float) for k in timed):
        return False
    return all(lease.get(k) is None or isinstance(lease.get(k), kind)
               for k, kind in (("udid", str), ("acquirer", int)))


class System:
    """Everything that touches simctl. Tests replace it."""

    def supported(self):
        return sys.platform == "darwin" and fcntl is not None

    def simctl(self, *args, timeout=SIMCTL_SECONDS):
        try:
            r = subprocess.run(["xcrun", "simctl", *args], capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SimError(f"simctl {args[0]}: {e}") from None
        if r.returncode:
            raise SimError(f"simctl {args[0]}: {(r.stderr or r.stdout).strip()}")
        return r.stdout.strip()

    def _json(self, *args):
        try:
            return json.loads(self.simctl("list", *args, "-j"))
        except ValueError as e:
            raise SimError(f"simctl list {args[0]}: {e}") from None

    def devices(self):
        """[{udid, name, state, available}] for every simulator."""
        return [{"udid": d.get("udid"), "name": d.get("name") or "", "state": d.get("state"),
                 "available": d.get("isAvailable", True), "runtime": runtime}
                for runtime, group in self._json("devices").get("devices", {}).items() for d in group]

    def runtime_for(self, device_type):
        """The identifier of the highest installed iOS runtime that supports the device type, or None."""
        found = [r for r in self._json("runtimes").get("runtimes", [])
                 if r.get("isAvailable") and r.get("platform", "iOS") == "iOS"
                 and ".iOS-" in r.get("identifier", "")
                 and any(t.get("identifier") == device_type for t in r.get("supportedDeviceTypes", []))]
        return max(found, key=lambda r: version_key(r.get("version")))["identifier"] if found else None

    def create(self, name, device_type, runtime):
        return self.simctl("create", name, device_type, runtime)

    def clone(self, source, name, timeout):
        return self.simctl("clone", source, name, timeout=timeout)

    def boot(self, udid, timeout):
        self.simctl("bootstatus", udid, "-b", timeout=timeout)  # -b boots it first

    def shutdown(self, udid):
        self.simctl("shutdown", udid)

    def delete(self, udid):
        self.simctl("delete", udid)

    def settle(self):
        time.sleep(SETTLE_SECONDS)


class Slots:
    def __init__(self, system, root=None, out=None, now=time.time):
        self.sys = system
        self.root = root or state_dir()
        self.out = out or sys.stderr
        self.now = now

    def say(self, text):
        print(text, file=self.out, flush=True)

    def folder(self, slot):
        return os.path.join(self.root, f"slot-{slot}")

    @contextlib.contextmanager
    def locked(self):
        """The short lock every lease decision runs under; never held while a simulator clones, boots or goes."""
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(self.root, ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def read(self, slot):
        return self.read_at(self.folder(slot))

    def read_at(self, folder):
        try:
            with open(os.path.join(folder, "lease.json"), encoding="utf-8") as f:
                lease = json.load(f)
        except (OSError, ValueError):
            return None
        return lease if well_formed(lease) else None

    def write(self, slot, lease):
        folder = self.folder(slot)
        fd, tmp = tempfile.mkstemp(prefix=".lease-", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(lease, f)
            os.replace(tmp, os.path.join(folder, "lease.json"))
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(tmp)
            raise

    def update(self, slot, lease):
        """Write a booting lease back only while the slot is still this clone's. False when it was taken."""
        with self.locked():
            current = self.read(slot)
            if not current or current["name"] != lease["name"]:
                return False
            self.write(slot, lease)
            return True

    def listing(self):
        """The devices, or None when simctl cannot say: then no lease is judged by what is missing."""
        try:
            return self.sys.devices()
        except SimError as e:
            self.say(str(e))
            return None

    def stale_reason(self, slot, devices):
        """Why this taken slot should be freed, or None to keep it. Call under the lock.

        A booting lease whose acquire died with no device yet is kept until its boot deadline has passed, because
        the `simctl clone` it started may still be running.
        """
        if not os.path.isdir(self.folder(slot)):
            return None
        lease = self.read(slot)
        if lease is None:
            return "no readable lease"
        found = None if devices is None else next((d for d in devices if d["name"] == lease["name"]), None)
        late = self.now() > lease["boot_deadline"] + GRACE_SECONDS
        if lease["state"] == "booting":
            if not alive(lease.get("acquirer")):
                return "its acquire stopped while booting" if found or late else None
            return "its boot never finished" if late else None
        if devices is not None and (not found or found["state"] != "Booted"):
            return "its simulator is gone or shut down"
        if not os.path.isdir(lease["worktree"]):
            return "its worktree no longer exists"
        if lease["expires"] < self.now():
            return "its lease expired"
        return None

    def take(self, slot):
        """Under the lock: move the slot folder aside, marking the slot draining. (lease, folder) or None."""
        lease = self.read(slot)
        claimed = f"{self.folder(slot)}.freeing-{int(self.now())}-{os.getpid()}"
        try:
            os.rename(self.folder(slot), claimed)
        except OSError:
            return None
        return lease, claimed

    def remove_clone(self, name):
        """Delete the recorded clone by name. True when none is left."""
        if not name.startswith(PREFIX):
            return True
        try:
            for device in [d for d in self.sys.devices() if d["name"] == name]:
                if device["state"] != "Shutdown":
                    with contextlib.suppress(SimError):
                        self.sys.shutdown(device["udid"])
                self.sys.delete(device["udid"])
        except SimError as e:
            self.say(str(e))
            return False
        return True

    def finish(self, slot, taken, reason):
        """Outside the lock: delete the clone, then end the draining. A failed delete keeps the record."""
        lease, claimed = taken
        if lease and not self.remove_clone(lease["name"]):
            with self.locked():
                self.restore(slot, claimed)
            self.say(f"slot {slot}: could not delete {lease['name']}; its record is kept, run reap again")
            return False
        shutil.rmtree(claimed, ignore_errors=True)
        owner = f"{lease['name']}, {lease['worktree']}" if lease else "unknown owner"
        self.say(f"freed slot {slot} ({owner}): {reason}")
        return True

    def restore(self, slot, claimed):
        """Under the lock: put a record back as an expired lease, so the next reap retries the delete."""
        lease = self.read_at(claimed)
        if lease is None or os.path.exists(self.folder(slot)):
            return
        os.rename(claimed, self.folder(slot))
        lease.update(state="ready", expires=0)
        self.write(slot, lease)

    def draining(self, slot):
        """True while a freed clone of this slot may still be going. Call under the lock."""
        for path in glob.glob(f"{self.folder(slot)}.freeing-*"):
            try:
                since, pid = (int(x) for x in os.path.basename(path).split(".freeing-")[1].split("-")[:2])
            except (IndexError, ValueError):
                since, pid = 0, 0
            if alive(pid) and self.now() - since <= DRAIN_SECONDS:
                return True
            if self.read_at(path) is None:
                shutil.rmtree(path, ignore_errors=True)
                continue
            self.restore(slot, path)
            return True
        return False

    def reap_slots(self):
        freed = []
        with self.locked():
            for slot in SLOTS:
                self.draining(slot)
            devices = self.listing() if any(os.path.isdir(self.folder(s)) for s in SLOTS) else None
            for slot in SLOTS:
                reason = self.stale_reason(slot, devices)
                taken = self.take(slot) if reason else None
                if taken:
                    freed.append((slot, taken, reason))
        results = [self.finish(slot, taken, reason) for slot, taken, reason in freed]
        return all(results)

    def reap(self):
        done = self.reap_slots()
        with self.locked():
            known = {lease["name"] for lease in map(self.read, SLOTS) if lease}
            for path in glob.glob(os.path.join(self.root, "slot-*.freeing-*")):
                lease = self.read_at(path)
                known.update([lease["name"]] if lease else [])
            devices = self.listing()
        for device in devices or []:
            if device["name"].startswith(PREFIX) and device["name"] not in known:
                self.say(f"no record for {device['name']} ({device['udid']}); not deleting it, tell Cesar")
        return OK if done and devices is not None else FAILED

    def owned(self, worktree, kind=None):
        """[(slot, lease)] of this worktree, optionally of one kind."""
        pairs = ((slot, self.read(slot)) for slot in SLOTS)
        return [(s, l) for s, l in pairs if l and l["worktree"] == worktree and kind in (None, l["kind"])]

    def owners(self):
        lines = []
        for slot in SLOTS:
            lease = self.read(slot)
            lines.append(f"  slot {slot}: {lease['worktree']} ({lease['kind']}, "
                         f"{(self.now() - lease['started']) / 60:.0f} min)" if lease else f"  slot {slot}: being freed")
        return "\n".join(lines)

    def base_problem(self, kind):
        """(exit code, message) when this kind's base cannot be cloned, else None."""
        name, device_type = KINDS[kind]
        try:
            base = next((d for d in self.sys.devices() if d["name"] == name), None)
        except SimError as e:
            return FAILED, str(e)
        if not base or not base["available"]:
            return NO_SETUP, f"base simulator {name} is missing or its runtime was removed. Ask Cesar to run: {SETUP_COMMAND}"
        if base["state"] != "Shutdown":
            return BASE_BOOTED, f"base simulator {name} is {base['state']}; shut it down: slots only clone it"
        return None

    def claim(self, slot, lease):
        """Under the lock: take a free, not draining slot for this lease. False when it is not free."""
        if self.draining(slot):
            return False
        try:
            os.mkdir(self.folder(slot), 0o700)
        except FileExistsError:
            return False
        self.write(slot, lease)
        return True

    def new_lease(self, slot, worktree, kind, boot_seconds):
        started = self.now()
        return {"worktree": worktree, "kind": kind, "name": f"{PREFIX}{slot}-{kind}-{uuid.uuid4().hex[:8]}",
                "udid": None, "acquirer": os.getpid(), "state": "booting", "started": started,
                "boot_deadline": started + boot_seconds, "expires": started + IDLE_SECONDS}

    def reuse(self, worktree, kind):
        """The slot this worktree already holds for this kind: its exit code, or None when a new one is needed."""
        stale, ready, booting = [], None, None
        with self.locked():
            devices = self.listing()
            if devices is None and self.owned(worktree, kind):
                return FAILED
            for slot, lease in self.owned(worktree, kind):
                reason = self.stale_reason(slot, devices)
                if reason:
                    taken = self.take(slot)
                    if taken:
                        stale.append((slot, taken, reason))
                elif lease["state"] == "ready":
                    ready = slot, lease
                else:
                    booting = slot
            if ready:
                ready[1]["expires"] = self.now() + IDLE_SECONDS
                self.write(*ready)
        deleted = [self.finish(*item) for item in stale]
        if ready:
            self.say(f"reusing slot {ready[0]}; lease extended")
            print(ready[1]["udid"])
            return OK
        if booting:
            self.say(f"another acquire for {worktree} is still booting slot {booting}; wait for it")
            return BUSY
        return None if all(deleted) else FAILED

    def acquire(self, worktree, kind):
        code = self.reuse(worktree, kind)
        if code is not None:
            return code
        problem = self.base_problem(kind)
        if problem:
            self.say(problem[1])
            return problem[0]
        boot_seconds = env_seconds(ENV_BOOT, 240)
        deadline = time.monotonic() + env_seconds(ENV_WAIT, 75)
        said = False
        while True:
            self.reap_slots()
            claimed = None
            with self.locked():
                if self.owned(worktree, kind):
                    self.say(f"another acquire for {worktree} took a slot meanwhile; run acquire again to reuse it")
                    return BUSY
                for slot in SLOTS:
                    lease = self.new_lease(slot, worktree, kind, boot_seconds)
                    if self.claim(slot, lease):
                        claimed = slot, lease
                        break
            if claimed:
                return self.boot(*claimed, boot_seconds)
            left = deadline - time.monotonic()
            if left <= 0:
                self.say(f"both simulator slots are busy:\n{self.owners()}")
                return BUSY
            if not said:
                self.say("both simulator slots are busy; waiting")
                said = True
            time.sleep(min(POLL_SECONDS, left))

    def lost(self, lease):
        """The slot was freed while this acquire worked: remove what it made."""
        self.remove_clone(lease["name"])
        self.say(f"{lease['name']} was released while it booted")
        return FAILED

    def boot(self, slot, lease, boot_seconds):
        end = time.monotonic() + boot_seconds
        try:
            lease["udid"] = self.sys.clone(KINDS[lease["kind"]][0], lease["name"], boot_seconds)
            if not self.update(slot, lease):
                return self.lost(lease)
            self.sys.boot(lease["udid"], max(1.0, end - time.monotonic()))
        except BaseException as e:
            with self.locked():
                current = self.read(slot)
                taken = self.take(slot) if current and current["name"] == lease["name"] else None
            if taken:
                self.finish(slot, taken, "its clone or boot failed")
            if isinstance(e, SimError):
                self.say(str(e))
                return FAILED
            raise
        lease.update(state="ready", expires=self.now() + IDLE_SECONDS)
        if not self.update(slot, lease):
            return self.lost(lease)
        print(lease["udid"])
        return OK

    def refresh(self, worktree, kind=None):
        stale, extended = [], 0
        with self.locked():
            devices = self.listing()
            mine = self.owned(worktree, kind)
            for slot, lease in mine:
                reason = self.stale_reason(slot, devices)
                if reason:
                    taken = self.take(slot)
                    if taken:
                        stale.append((slot, taken, reason))
                else:
                    lease["expires"] = self.now() + IDLE_SECONDS
                    self.write(slot, lease)
                    extended += 1
        if not mine:
            self.say(f"no simulator slot for {worktree}")
            return NOTHING
        deleted = [self.finish(*item) for item in stale]
        if extended:
            self.say(f"{extended} lease(s) extended by {IDLE_SECONDS // 60} min")
        if not all(deleted):
            return FAILED
        if stale:
            self.say("a slot was no longer usable; acquire it again")
            return NOTHING
        return OK

    def release(self, worktree, kind=None):
        taken, booting = [], []
        with self.locked():
            mine = self.owned(worktree, kind)
            for slot, lease in mine:
                if lease["state"] == "booting" and not self.stale_reason(slot, self.listing()):
                    booting.append(slot)
                    continue
                item = self.take(slot)
                if item:
                    taken.append((slot, item, "released"))
        if not mine:
            self.say(f"no simulator slot for {worktree}")
            return NOTHING
        results = [self.finish(*item) for item in taken]
        for slot in booting:
            self.say(f"slot {slot} is still booting for {worktree}; release it once acquire returns")
        if not all(results):
            return FAILED
        return BUSY if booting else OK

    def setup(self):
        """Make the missing bases and boot each once. Never replaces or deletes a base that was already there."""
        worst = OK
        for kind, (name, device_type) in KINDS.items():
            try:
                runtime = self.sys.runtime_for(device_type)
                base = next((d for d in self.sys.devices() if d["name"] == name), None)
            except SimError as e:
                self.say(str(e))
                return FAILED
            if base:
                if not base["available"]:
                    self.say(f"{name}: its runtime was removed; delete that simulator yourself, then run setup")
                    worst = worst or NO_SETUP
                elif base["state"] != "Shutdown":
                    self.say(f"{name} is {base['state']}; shut it down")
                    worst = worst or BASE_BOOTED
                else:
                    newer = runtime and base.get("runtime") != runtime
                    self.say(f"{name} is ready" + (f" (a different runtime is preferred now: {runtime})" if newer else ""))
                continue
            if not runtime:
                self.say(f"no installed iOS runtime supports {device_type}; install one in Xcode")
                worst = worst or NO_SETUP
                continue
            udid = None
            try:
                udid = self.sys.create(name, device_type, runtime)
                self.sys.boot(udid, env_seconds(ENV_BOOT, 240))
                self.sys.settle()
                self.sys.shutdown(udid)
            except SimError as e:
                self.say(str(e))
                if udid:
                    with contextlib.suppress(SimError):
                        self.sys.shutdown(udid)
                    with contextlib.suppress(SimError):
                        self.sys.delete(udid)
                worst = worst or FAILED
                continue
            self.say(f"{name} is ready")
        return worst


def worktree_of(path):
    path = os.path.realpath(path)
    try:
        top = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True).stdout.strip()
    except OSError:
        top = ""
    return os.path.realpath(top) if top else path


class Parser(argparse.ArgumentParser):
    """Exits USAGE on a bad command line, so it never reads as one of the documented outcomes."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(USAGE, f"{self.prog}: error: {message}\n")


def main(argv=None, system=None):
    parser = Parser(description="Throwaway iOS simulator slots for agents (at most two clones)")
    parser.add_argument("command", choices=["setup", "acquire", "refresh", "release", "reap"])
    parser.add_argument("--device", choices=sorted(KINDS), help="required for acquire; filters refresh and release")
    parser.add_argument("--worktree", default=os.getcwd(), help="owner of the slot (default: this git worktree)")
    args = parser.parse_args(argv)
    if args.command == "acquire" and not args.device:
        parser.error("acquire needs --device iphone or --device ipad")
    system = system or System()
    if not system.supported():
        print("simulator slots need macOS with Xcode", file=sys.stderr)
        return NO_SETUP
    slots = Slots(system)
    if args.command == "setup":
        return slots.setup()
    if args.command == "reap":
        return slots.reap()
    return getattr(slots, args.command)(worktree_of(args.worktree), args.device)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(CRASHED)
