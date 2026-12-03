#!/usr/bin/env python3
"""Tests for the emulator slots (NFX-336). Run: python3 -B -m unittest discover -s scripts -p 'test_emulator_slot.py'

Seam: emulator_slot.System. FakeSystem starts a sleeping Python process whose command line carries
`-avd agent-base -port <port> -read-only`, so the real command-line check, alive() and SIGKILL run against it.
Every test uses a temp state folder and a temp overlay folder; nothing touches the real slots or SDK.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SKILL_SCRIPTS = os.path.join(ROOT, "claude", "skills", "emulator-slot", "scripts")
sys.path.insert(0, SKILL_SCRIPTS)
sys.dont_write_bytecode = True
import emulator_slot as es  # noqa: E402

SLEEPER = "__import__('time').sleep(600)"


def sleeper(*words):
    """A process that sleeps, with `words` on its command line."""
    return subprocess.Popen([sys.executable, "-c", SLEEPER, *words], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def gone(pid, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
            if done:
                return True
        except ChildProcessError:
            pass
        if not es.alive(pid):
            return True
        time.sleep(0.05)
    return False


def forget_reaped(proc):
    """Let a Popen learn that alive() already reaped its process, so it does not warn it is still running."""
    proc.poll()


class FakeSystem(es.System):
    """No SDK: emulators are sleepers, boot is instant unless FAKE_BOOT=never."""
    popen_handles = []

    def __init__(self, overlay_dir=None, setup_problem=None, writable=()):
        self._overlays = overlay_dir or tempfile.gettempdir()
        self._problem = setup_problem
        self._writable = list(writable)
        self.sdk = "/nonexistent-sdk"

    def setup_problem(self):
        return self._problem

    def writable_pids(self):
        return self._writable

    def start(self, port, log_path, flags=es.FLAGS):
        open(log_path, "ab").close()
        proc = sleeper("qemu-fake", "-avd", es.AVD, "-port", str(port), *flags)
        FakeSystem.popen_handles.append(proc)
        return proc.pid

    def booted(self, port):
        return os.environ.get("FAKE_BOOT") != "never"

    def ask_stop(self, port):
        for proc in FakeSystem.popen_handles:
            if es.is_slot_command(" ".join(proc.args), port) and proc.poll() is None:
                proc.kill()
                proc.wait()

    def overlay_dir(self):
        return self._overlays


CHILD = ("import sys; sys.path[:0] = [sys.argv[1], sys.argv[2]]; import emulator_slot as e, test_emulator_slot as t\n"
         "sys.exit(e.main(['acquire', '--worktree', sys.argv[3]], system=t.FakeSystem(sys.argv[4])))\n")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = os.path.realpath(self._tmp.name)
        self.state = os.path.join(self.tmp, "state")
        self.overlays = os.path.join(self.tmp, "overlays")
        os.makedirs(self.overlays)
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ[es.ENV_DIR] = self.state
        os.environ[es.ENV_WAIT] = "1"
        os.environ[es.ENV_BOOT] = "5"
        self.addCleanup(self.kill_leftovers)
        self.stop_wait = es.STOP_WAIT_SECONDS
        es.STOP_WAIT_SECONDS = 0.5
        self.addCleanup(lambda: setattr(es, "STOP_WAIT_SECONDS", self.stop_wait))

    def kill_leftovers(self):
        while FakeSystem.popen_handles:
            proc = FakeSystem.popen_handles.pop()
            proc.kill()
            proc.wait()
        for port in es.PORTS:
            for path in (os.path.join(self.state, f"port-{port}", "lease.json"),):
                try:
                    with open(path, encoding="utf-8") as f:
                        pid = json.load(f).get("pid")
                    if pid and es.is_slot_command(es.System.command(None, pid), port):
                        os.kill(pid, 9)
                except (OSError, ValueError):
                    pass

    def worktree(self, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(path, exist_ok=True)
        return path

    def slots(self, system=None, now=time.time):
        self.err = io.StringIO()
        return es.Slots(system or FakeSystem(self.overlays), root=self.state, out=self.err, now=now)

    def acquire(self, worktree, system=None):
        out = io.StringIO()
        old = sys.stdout
        sys.stdout = out
        try:
            code = self.slots(system).acquire(worktree)
        finally:
            sys.stdout = old
        return code, out.getvalue().strip()

    def lease(self, port):
        with open(os.path.join(self.state, f"port-{port}", "lease.json"), encoding="utf-8") as f:
            return json.load(f)

    def edit_lease(self, port, **changes):
        lease = self.lease(port)
        lease.update(changes)
        with open(os.path.join(self.state, f"port-{port}", "lease.json"), "w", encoding="utf-8") as f:
            json.dump(lease, f)


class ParallelAcquire(Base):
    def test_parallel_acquires_never_share_a_port_and_a_third_fails_naming_both_owners(self):
        for attempt in range(3):
            with self.subTest(attempt=attempt):
                trees = [self.worktree(f"wt-{attempt}-{i}") for i in range(3)]
                procs = [subprocess.Popen([sys.executable, "-B", "-c", CHILD, SKILL_SCRIPTS, HERE, tree, self.overlays],
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                         for tree in trees]
                results = [(p.wait(timeout=60), p.stdout.read().strip(), p.stderr.read()) for p in procs]
                for p in procs:
                    p.stdout.close()
                    p.stderr.close()
                won = [r for r in results if r[0] == es.OK]
                lost = [r for r in results if r[0] != es.OK]
                self.assertEqual(sorted(r[1] for r in won), ["emulator-5570", "emulator-5572"], results)
                self.assertEqual(len(lost), 1, results)
                self.assertEqual(lost[0][0], es.BUSY)
                winners = [self.lease(p)["worktree"] for p in es.PORTS]
                for owner in winners:
                    self.assertIn(owner, lost[0][2])
                self.assertIn("min", lost[0][2])
                for port in es.PORTS:
                    self.slots().free(port, "test cleanup")


class RepeatAcquire(Base):
    def test_a_repeat_acquire_from_one_worktree_returns_the_same_serial_and_extends_the_lease(self):
        tree = self.worktree("wt")
        code, serial = self.acquire(tree)
        self.assertEqual((code, serial), (es.OK, "emulator-5570"))
        self.edit_lease(5570, expires=time.time() + 10)
        before = self.lease(5570)
        code, again = self.acquire(tree)
        self.assertEqual((code, again), (es.OK, serial))
        after = self.lease(5570)
        self.assertEqual(after["pid"], before["pid"])
        self.assertGreater(after["expires"], before["expires"] + 60)
        self.assertFalse(os.path.exists(os.path.join(self.state, "port-5572")))

    def test_a_repeat_acquire_whose_emulator_died_boots_a_fresh_one(self):
        tree = self.worktree("wt")
        self.acquire(tree)
        old = self.lease(5570)["pid"]
        os.kill(old, 9)
        self.assertTrue(gone(old))
        code, serial = self.acquire(tree)
        self.assertEqual(code, es.OK)
        self.assertNotEqual(self.lease(int(serial.split("-")[1]))["pid"], old)


class Reap(Base):
    def setUp(self):
        super().setUp()
        self.live_tree = self.worktree("live")
        self.dead_tree = self.worktree("dead")
        self.assertEqual(self.acquire(self.live_tree)[0], es.OK)
        self.assertEqual(self.acquire(self.dead_tree)[0], es.OK)
        self.live_pid = self.lease(5570)["pid"]
        self.dead_pid = self.lease(5572)["pid"]

    def reap_and_check(self):
        self.slots().reap()
        self.assertTrue(os.path.isdir(os.path.join(self.state, "port-5570")), "the live slot was freed")
        self.assertTrue(es.alive(self.live_pid))
        self.assertFalse(os.path.exists(os.path.join(self.state, "port-5572")), "the stale slot is still taken")

    def test_frees_a_slot_whose_emulator_pid_is_gone(self):
        os.kill(self.dead_pid, 9)
        self.assertTrue(gone(self.dead_pid))
        self.reap_and_check()
        self.assertIn("its emulator is gone", self.err.getvalue())

    def test_frees_a_slot_whose_worktree_no_longer_exists_and_stops_its_emulator(self):
        os.rmdir(self.dead_tree)
        self.reap_and_check()
        self.assertTrue(gone(self.dead_pid))
        self.assertIn("worktree no longer exists", self.err.getvalue())

    def test_frees_a_slot_whose_lease_expired_and_stops_its_emulator(self):
        self.edit_lease(5572, expires=time.time() - 1)
        self.reap_and_check()
        self.assertTrue(gone(self.dead_pid))
        self.assertIn("lease expired", self.err.getvalue())

    def test_a_reused_pid_that_is_not_the_emulator_is_never_killed(self):
        other = sleeper("some-other-program")
        self.addCleanup(lambda: (other.kill(), other.wait()))
        os.kill(self.dead_pid, 9)
        self.assertTrue(gone(self.dead_pid))
        self.edit_lease(5572, pid=other.pid, expires=time.time() - 1)
        self.reap_and_check()
        self.assertIsNone(other.poll(), "reap killed a process that is not the emulator")

    def test_keeps_a_booting_slot_while_its_acquirer_lives_and_frees_it_after(self):
        self.edit_lease(5572, state="booting", acquirer=os.getpid(), expires=time.time() - 1)
        self.slots().reap()
        self.assertTrue(os.path.isdir(os.path.join(self.state, "port-5572")))
        dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True,
                              text=True).stdout.strip()
        self.edit_lease(5572, acquirer=int(dead))
        self.reap_and_check()


class Failures(Base):
    def test_boot_timeout_kills_the_instance_and_frees_the_slot(self):
        os.environ["FAKE_BOOT"] = "never"
        os.environ[es.ENV_BOOT] = "1"
        started = []
        system = FakeSystem(self.overlays)
        real_start = system.start
        system.start = lambda port, log: started.append(real_start(port, log)) or started[-1]
        code, serial = self.acquire(self.worktree("wt"), system)
        self.assertEqual((code, serial), (es.BOOT_FAILED, ""))
        self.assertTrue(gone(started[0]))
        self.assertFalse(os.path.exists(os.path.join(self.state, "port-5570")))

    def test_missing_base_names_the_setup_step(self):
        missing = FakeSystem(self.overlays, setup_problem=(es.MISSING_AVD, "AVD agent-base does not exist"))
        code, _ = self.acquire(self.worktree("wt"), missing)
        self.assertEqual(code, es.NO_SETUP)
        self.assertIn("emulator_slot.py setup", self.err.getvalue())

    def test_a_base_open_writable_fails_with_a_clear_message(self):
        code, _ = self.acquire(self.worktree("wt"), FakeSystem(self.overlays, writable=[4242]))
        self.assertEqual(code, es.WRITABLE)
        self.assertIn("open writable", self.err.getvalue())

    def test_the_writable_check_reads_real_command_lines(self):
        writable = sleeper("qemu-fake", "-avd", es.AVD, "-port", "5554")
        readonly = sleeper("qemu-fake", "-avd", es.AVD, "-port", "5570", "-read-only")
        other = sleeper("qemu-fake", "-avd", "Animus_Shots", "-port", "5556")
        for p in (writable, readonly, other):
            self.addCleanup(lambda p=p: (p.kill(), p.wait()))
        pids = es.System.writable_pids(es.System())
        self.assertIn(writable.pid, pids)
        self.assertNotIn(readonly.pid, pids)
        self.assertNotIn(other.pid, pids)


class RefreshRelease(Base):
    def test_refresh_extends_the_lease_and_release_stops_the_emulator(self):
        tree = self.worktree("wt")
        self.acquire(tree)
        self.edit_lease(5570, expires=time.time() + 5)
        self.assertEqual(self.slots().refresh(tree), es.OK)
        self.assertGreater(self.lease(5570)["expires"], time.time() + 60)
        pid = self.lease(5570)["pid"]
        self.assertEqual(self.slots().release(tree), es.OK)
        self.assertTrue(gone(pid))
        self.assertFalse(os.path.exists(os.path.join(self.state, "port-5570")))

    def test_refresh_and_release_without_a_slot_say_so(self):
        tree = self.worktree("wt")
        self.assertEqual(self.slots().refresh(tree), es.NOTHING)
        self.assertEqual(self.slots().release(tree), es.NOTHING)


class Overlays(Base):
    def overlay(self, name, age):
        path = os.path.join(self.overlays, name)
        with open(path, "wb") as f:
            f.write(b"x")
        os.utime(path, (time.time() - age, time.time() - age))
        return path

    def test_deletes_only_old_overlays_no_process_holds(self):
        orphan = self.overlay("emulator-AAAA.qcow2", 3600)
        fresh = self.overlay("emulator-BBBB.qcow2", 5)
        held = self.overlay("emulator-CCCC.qcow2", 3600)
        other = self.overlay("keep-me.qcow2", 3600)
        system = FakeSystem(self.overlays)
        system.open_paths = lambda paths: {p for p in paths if p == held}
        self.slots(system).reap_overlays()
        self.assertFalse(os.path.exists(orphan))
        for path in (fresh, held, other):
            self.assertTrue(os.path.exists(path), path)

    def test_open_paths_sees_a_file_this_process_holds(self):
        held = self.overlay("emulator-DDDD.qcow2", 3600)
        free = self.overlay("emulator-EEEE.qcow2", 3600)
        with open(held, "rb"):
            found = es.System.open_paths(es.System(), [held, free])
        self.assertIn(held, found)
        self.assertNotIn(free, found)


class Races(Base):
    def test_a_port_whose_freed_emulator_may_still_be_stopping_is_not_taken(self):
        os.makedirs(os.path.join(self.state, f"port-5570.freeing-{int(time.time())}-1"))
        code, serial = self.acquire(self.worktree("wt"))
        self.assertEqual((code, serial), (es.OK, "emulator-5572"))

    def test_a_draining_folder_whose_freer_died_long_ago_is_cleared(self):
        old = os.path.join(self.state, f"port-5570.freeing-{int(time.time()) - 3600}-1")
        os.makedirs(old)
        code, serial = self.acquire(self.worktree("wt"))
        self.assertEqual((code, serial), (es.OK, "emulator-5570"))
        self.assertFalse(os.path.exists(old))

    def test_a_second_acquire_while_the_first_still_boots_takes_no_second_slot(self):
        tree = self.worktree("wt")
        self.assertEqual(self.acquire(tree)[0], es.OK)
        self.edit_lease(5570, state="booting", acquirer=os.getpid())
        code, serial = self.acquire(tree)
        self.assertEqual((code, serial), (es.BUSY, ""))
        self.assertFalse(os.path.exists(os.path.join(self.state, "port-5572")))

    def test_a_booting_lease_past_its_deadline_is_freed_even_if_its_acquirer_pid_lives(self):
        self.assertEqual(self.acquire(self.worktree("wt"))[0], es.OK)
        pid = self.lease(5570)["pid"]
        self.edit_lease(5570, state="booting", acquirer=os.getpid(), boot_deadline=time.time() - es.GRACE_SECONDS - 1)
        self.slots().reap()
        self.assertFalse(os.path.exists(os.path.join(self.state, "port-5570")))
        self.assertTrue(gone(pid))
        self.assertIn("boot never finished", self.err.getvalue())

    def test_refresh_of_a_slot_whose_emulator_died_frees_it_and_says_so(self):
        tree = self.worktree("wt")
        self.acquire(tree)
        pid = self.lease(5570)["pid"]
        os.kill(pid, 9)
        self.assertTrue(gone(pid))
        self.assertEqual(self.slots().refresh(tree), es.NOTHING)
        self.assertIn("acquire a new one", self.err.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.state, "port-5570")))

    def test_stopping_our_own_child_does_not_wait_for_the_timeout(self):
        es.STOP_WAIT_SECONDS = 30
        child = subprocess.Popen([sys.executable, "-c", SLEEPER, "-avd", es.AVD, "-port", "5570"],
                                 stdin=subprocess.DEVNULL)
        self.addCleanup(forget_reaped, child)
        system = FakeSystem(self.overlays)
        system.ask_stop = lambda port: os.kill(child.pid, 9)  # dies but stays a zombie until waited on
        start = time.monotonic()
        self.slots(system).stop(5570, child.pid)
        self.assertLess(time.monotonic() - start, 5)

    def test_a_malformed_lease_is_freed_instead_of_crashing_reap(self):
        tree = self.worktree("wt")
        self.acquire(tree)
        pid = self.lease(5570)["pid"]
        self.edit_lease(5570, pid="not-a-pid", expires="soon")
        self.slots().reap()
        self.assertFalse(os.path.exists(os.path.join(self.state, "port-5570")))
        self.assertIn("no readable lease", self.err.getvalue())
        self.assertTrue(es.alive(pid), "an unreadable lease must not lead to killing anything")
        os.kill(pid, 9)

    def test_a_booting_lease_with_a_bad_deadline_is_freed_instead_of_crashing_reap(self):
        self.acquire(self.worktree("wt"))
        self.edit_lease(5570, state="booting", acquirer=os.getpid(), boot_deadline=None)
        self.slots().reap()
        self.assertFalse(os.path.exists(os.path.join(self.state, "port-5570")))

    def test_two_acquires_from_one_worktree_at_once_never_hold_two_slots(self):
        tree = self.worktree("wt")
        os.environ[es.ENV_WAIT] = "3"
        procs = [subprocess.Popen([sys.executable, "-B", "-c", CHILD, SKILL_SCRIPTS, HERE, tree, self.overlays],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        results = [p.communicate(timeout=60) + (p.returncode,) for p in procs]
        owners = [p for p in es.PORTS if os.path.isdir(os.path.join(self.state, f"port-{p}"))]
        self.assertEqual(len(owners), 1, results)
        serials = {out.strip() for out, _, code in results if code == es.OK}
        self.assertEqual(serials, {f"emulator-{owners[0]}"}, results)
        self.slots().free(owners[0], "test cleanup")

    def test_release_while_another_acquire_boots_leaves_the_slot_to_it(self):
        tree = self.worktree("wt")
        self.acquire(tree)
        self.edit_lease(5570, state="booting", acquirer=os.getpid())
        pid = self.lease(5570)["pid"]
        self.assertEqual(self.slots().release(tree), es.BUSY)
        self.assertTrue(os.path.isdir(os.path.join(self.state, "port-5570")))
        self.assertTrue(es.alive(pid))

    def test_a_boot_released_meanwhile_stops_its_emulator_and_fails(self):
        system = FakeSystem(self.overlays)
        slots = self.slots(system)
        real_booted = system.booted
        system.booted = lambda port: shutil.rmtree(slots.folder(port)) or real_booted(port)
        out = io.StringIO()
        old, sys.stdout = sys.stdout, out
        try:
            code = slots.acquire(self.worktree("wt"))
        finally:
            sys.stdout = old
        self.assertEqual(code, es.BOOT_FAILED)
        self.assertTrue(gone(FakeSystem.popen_handles[-1].pid))

    def test_a_failed_boot_keeps_its_log_and_names_it(self):
        os.environ["FAKE_BOOT"] = "never"
        os.environ[es.ENV_BOOT] = "1"
        slots = self.slots()
        os.makedirs(self.state, exist_ok=True)
        self.assertEqual(self.acquire(self.worktree("wt"))[0], es.BOOT_FAILED)
        self.assertTrue(os.path.isfile(slots.log_path(5570)))
        self.assertIn(slots.log_path(5570), self.err.getvalue())

    def test_open_paths_counts_a_path_lsof_cannot_answer_for_as_held(self):
        missing = os.path.join(self.overlays, "emulator-GONE.qcow2")
        self.assertEqual(es.System.open_paths(es.System(), [missing]), {missing})


class Setup(Base):
    def test_setup_holds_both_ports_boots_writable_and_frees_both(self):
        seen = {}
        system = FakeSystem(self.overlays, setup_problem=(es.MISSING_SNAPSHOT, "no snapshot"))
        real_start = system.start

        def start(port, log, flags=es.FLAGS):
            seen["ports"] = sorted(n for n in os.listdir(self.state) if n.startswith("port-"))
            seen["flags"] = flags
            return real_start(port, log, flags)

        system.start = start
        sleep = es.time.sleep
        es.time.sleep = lambda s: sleep(min(s, 0.05))
        self.addCleanup(setattr, es.time, "sleep", sleep)
        system.setup_problem = lambda: None if seen else (es.MISSING_SNAPSHOT, "no snapshot")
        self.assertEqual(self.slots(system).setup(), es.OK)
        self.assertEqual(seen["ports"], ["port-5570", "port-5572"])
        self.assertNotIn("-read-only", seen["flags"])
        self.assertEqual([n for n in os.listdir(self.state) if n.startswith("port-")], [])

    def test_setup_refuses_while_the_base_is_open_writable(self):
        system = FakeSystem(self.overlays, setup_problem=(es.MISSING_SNAPSHOT, "no snapshot"), writable=[4242])
        self.assertEqual(self.slots(system).setup(), es.WRITABLE)


class ExitCodes(unittest.TestCase):
    def test_a_bad_command_line_and_a_crash_never_exit_with_a_documented_outcome(self):
        script = os.path.join(SKILL_SCRIPTS, "emulator_slot.py")
        usage = subprocess.run([sys.executable, "-B", script, "bogus"], capture_output=True, text=True)
        self.assertEqual(usage.returncode, es.USAGE)
        with tempfile.TemporaryDirectory() as tmp:
            state_is_a_file = os.path.join(tmp, "state")
            open(state_is_a_file, "w").close()
            crash = subprocess.run([sys.executable, "-B", script, "release", "--worktree", tmp], capture_output=True,
                                   text=True, env={**os.environ, es.ENV_DIR: state_is_a_file})
        self.assertEqual(crash.returncode, es.CRASHED, crash.stderr)
        self.assertIn("Traceback", crash.stderr)


class CommandCheck(unittest.TestCase):
    def test_is_slot_command_needs_the_avd_and_the_port(self):
        qemu = "/sdk/emulator/qemu/darwin-aarch64/qemu-system-aarch64-headless -avd agent-base -port 5570 -read-only"
        self.assertTrue(es.is_slot_command(qemu, 5570))
        self.assertFalse(es.is_slot_command(qemu, 5572))
        self.assertFalse(es.is_slot_command(qemu.replace("agent-base", "agent-base2"), 5570))
        self.assertFalse(es.is_slot_command(None, 5570))


if __name__ == "__main__":
    unittest.main()
