"""NFX-341: iOS simulator slots, against a fake simctl."""
import contextlib
import importlib.util
import io
import os
import shutil
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "claude", "skills", "simulator-slot", "scripts", "simulator_slot.py")
spec = importlib.util.spec_from_file_location("simulator_slot", SCRIPT)
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)

DEAD_PID = 2 ** 22 + 12345


class FakeSystem:
    def __init__(self, bases=True):
        self.lock = threading.Lock()
        self.items = {}
        self.count = 0
        self.fail = set()
        self.deleted = []
        self.runtime = "com.apple.CoreSimulator.SimRuntime.iOS-27-0"
        if bases:
            for name, _ in ss.KINDS.values():
                self.add(name)

    def add(self, name, state="Shutdown", available=True):
        with self.lock:
            self.count += 1
            udid = f"UDID-{self.count}"
            self.items[udid] = {"udid": udid, "name": name, "state": state, "available": available,
                                "runtime": self.runtime}
            return udid

    def maybe_fail(self, step):
        if step in self.fail:
            raise ss.SimError(f"{step} failed")

    def supported(self):
        return True

    def devices(self):
        self.maybe_fail("list")
        with self.lock:
            return [dict(d) for d in self.items.values()]

    def runtime_for(self, device_type):
        return self.runtime

    def create(self, name, device_type, runtime):
        self.maybe_fail("create")
        return self.add(name)

    def clone(self, source, name, timeout):
        self.maybe_fail("clone")
        return self.add(name)

    def boot(self, udid, timeout):
        self.maybe_fail("boot")
        self.items[udid]["state"] = "Booted"

    def shutdown(self, udid):
        self.items[udid]["state"] = "Shutdown"

    def delete(self, udid):
        self.maybe_fail("delete")
        self.deleted.append(self.items.pop(udid)["name"])

    def settle(self):
        pass

    def names(self):
        return sorted(d["name"] for d in self.items.values())

    def clones(self):
        return [n for n in self.names() if n.startswith(ss.PREFIX)]


@unittest.skipIf(ss.fcntl is None, "needs fcntl")
class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.a, self.b, self.c = (os.path.join(self.tmp, n) for n in "abc")
        for path in (self.a, self.b, self.c):
            os.mkdir(path)
        self.sys = FakeSystem()
        self.now = 1_000_000.0
        self.log = io.StringIO()
        self.slots = ss.Slots(self.sys, root=os.path.join(self.tmp, "state"), out=self.log, now=lambda: self.now)
        old = os.environ.get(ss.ENV_WAIT)
        os.environ[ss.ENV_WAIT] = "0"
        self.addCleanup(lambda: os.environ.pop(ss.ENV_WAIT) if old is None else os.environ.update({ss.ENV_WAIT: old}))

    def acquire(self, worktree, kind="iphone"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.slots.acquire(worktree, kind)
        return code, out.getvalue().strip()

    def booting(self, worktree, acquirer, clone=True):
        with self.slots.locked():
            lease = self.slots.new_lease(1, worktree, "iphone", 240)
            self.assertTrue(self.slots.claim(1, lease))
            lease["acquirer"] = acquirer
            self.slots.write(1, lease)
        if clone:
            self.sys.add(lease["name"])
        return lease


class AcquireTest(Case):
    def test_acquire_clones_boots_and_prints_the_udid(self):
        code, udid = self.acquire(self.a)
        self.assertEqual(code, ss.OK)
        self.assertEqual(self.sys.items[udid]["state"], "Booted")
        self.assertTrue(self.sys.items[udid]["name"].startswith("agent-slot-"))

    def test_repeat_acquire_reuses_and_extends(self):
        _, first = self.acquire(self.a)
        self.now += ss.IDLE_SECONDS - 10
        _, second = self.acquire(self.a)
        self.assertEqual(first, second)
        self.now += 60
        self.slots.reap()
        self.assertEqual(len(self.sys.clones()), 1)

    def test_third_acquire_is_busy_and_names_both_owners(self):
        self.acquire(self.a)
        self.acquire(self.a, "ipad")
        code, out = self.acquire(self.b)
        self.assertEqual((code, out), (ss.BUSY, ""))
        self.assertIn("slot 1: " + self.a, self.log.getvalue())
        self.assertIn("slot 2: " + self.a, self.log.getvalue())

    def test_parallel_acquires_never_share_a_slot(self):
        codes = []
        threads = [threading.Thread(target=lambda w=w: codes.append(self.slots.acquire(w, "iphone")))
                   for w in (self.a, self.b, self.c)]
        with contextlib.redirect_stdout(io.StringIO()):
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(sorted(codes), [ss.OK, ss.OK, ss.BUSY])
        self.assertEqual(len(self.sys.clones()), 2)
        self.assertEqual(len({self.slots.read(s)["name"] for s in ss.SLOTS}), 2)

    def test_missing_or_booted_base_is_refused(self):
        self.sys.items.clear()
        self.assertEqual(self.acquire(self.a)[0], ss.NO_SETUP)
        self.assertIn("setup", self.log.getvalue())
        self.sys.add("agent-base-iphone", state="Booted")
        self.assertEqual(self.acquire(self.a)[0], ss.BASE_BOOTED)

    def test_base_with_removed_runtime_is_refused(self):
        self.sys.items.clear()
        self.sys.add("agent-base-iphone", available=False)
        self.assertEqual(self.acquire(self.a)[0], ss.NO_SETUP)

    def test_failed_or_hung_clone_and_boot_free_the_slot(self):
        for step in ("clone", "boot"):
            self.sys.fail = {step}
            self.assertEqual(self.acquire(self.a)[0], ss.FAILED)
            self.assertEqual(self.sys.clones(), [])
            self.assertEqual(self.slots.owned(self.a), [])

    def test_interrupted_boot_removes_the_clone(self):
        def interrupt(udid, timeout):
            raise KeyboardInterrupt
        self.sys.boot = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.acquire(self.a)
        self.assertEqual(self.sys.clones(), [])

    def test_a_clone_shut_down_meanwhile_is_replaced(self):
        _, first = self.acquire(self.a)
        self.sys.items[first]["state"] = "Shutdown"
        code, second = self.acquire(self.a)
        self.assertEqual(code, ss.OK)
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.sys.clones()), 1)


class ReleaseAndReapTest(Case):
    def test_release_deletes_all_of_the_worktrees_slots_only(self):
        self.acquire(self.a)
        _, other = self.acquire(self.b, "ipad")
        self.assertEqual(self.slots.release(self.a), ss.OK)
        self.assertEqual(self.sys.clones(), [self.sys.items[other]["name"]])
        self.assertEqual(self.slots.release(self.a), ss.NOTHING)

    def test_release_one_kind(self):
        self.acquire(self.a)
        self.acquire(self.a, "ipad")
        self.slots.release(self.a, "ipad")
        self.assertEqual([lease["kind"] for _, lease in self.slots.owned(self.a)], ["iphone"])

    def test_never_deletes_bases_or_unrecorded_devices(self):
        self.sys.add("agent-slot-stray")
        self.sys.add("iPhone 17")
        self.acquire(self.a)
        self.slots.release(self.a)
        self.slots.reap()
        self.assertEqual(self.sys.names(), ["agent-base-ipad", "agent-base-iphone", "agent-slot-stray", "iPhone 17"])
        self.assertIn("no record for agent-slot-stray", self.log.getvalue())

    def test_a_tampered_record_cannot_name_another_device(self):
        self.acquire(self.a)
        lease = self.slots.read(1)
        lease["name"] = "agent-base-iphone"
        self.slots.write(1, lease)
        self.slots.reap()
        self.assertIn("agent-base-iphone", self.sys.names())

    def test_reap_frees_expired_and_removed_worktrees(self):
        self.acquire(self.a)
        self.acquire(self.b)
        shutil.rmtree(self.b)
        self.slots.reap()
        self.assertEqual(len(self.sys.clones()), 1)
        self.now += ss.IDLE_SECONDS + 1
        self.slots.reap()
        self.assertEqual(self.sys.clones(), [])

    def test_acquire_killed_after_the_clone_is_reaped_at_once(self):
        self.booting(self.a, DEAD_PID)
        self.slots.reap()
        self.assertEqual(self.sys.clones(), [])

    def test_acquire_killed_before_the_clone_keeps_the_record_until_the_deadline(self):
        lease = self.booting(self.a, DEAD_PID, clone=False)
        self.slots.reap()
        self.assertIsNotNone(self.slots.read(1))
        self.sys.add(lease["name"])
        self.slots.reap()
        self.assertEqual(self.sys.clones(), [])
        self.booting(self.a, DEAD_PID, clone=False)
        self.now += 240 + ss.GRACE_SECONDS + 1
        self.slots.reap()
        self.assertIsNone(self.slots.read(1))

    def test_release_keeps_a_dead_acquirers_record_until_its_clone_appears(self):
        lease = self.booting(self.a, DEAD_PID, clone=False)
        self.assertEqual(self.slots.release(self.a), ss.BUSY)
        self.sys.add(lease["name"])
        self.assertEqual(self.slots.release(self.a), ss.OK)
        self.assertEqual(self.sys.clones(), [])

    def test_reuse_finishes_every_stale_slot_of_the_kind(self):
        self.acquire(self.a)
        _, second = self.acquire(self.b)
        lease = self.slots.read(2)
        lease["worktree"] = self.a
        self.slots.write(2, lease)
        first = self.slots.read(1)
        first["expires"] = 0
        self.slots.write(1, first)
        self.assertEqual(self.acquire(self.a), (ss.OK, second))
        self.assertEqual(len(self.sys.clones()), 1)
        self.assertEqual([p for p in os.listdir(self.slots.root) if ".freeing-" in p], [])

    def test_release_while_booting_waits(self):
        self.booting(self.a, os.getpid())
        self.assertEqual(self.slots.release(self.a), ss.BUSY)
        self.assertEqual(len(self.sys.clones()), 1)

    def test_failed_delete_keeps_the_record_and_is_retried(self):
        self.acquire(self.a)
        self.sys.fail = {"delete"}
        self.assertEqual(self.slots.release(self.a), ss.FAILED)
        self.assertEqual(len(self.slots.owned(self.a)), 1)
        self.sys.fail = set()
        self.assertEqual(self.slots.reap(), ss.OK)
        self.assertEqual(self.sys.clones(), [])

    def test_a_dead_deleter_does_not_lose_the_record(self):
        self.acquire(self.a)
        with self.slots.locked():
            self.slots.take(1)
        path = [p for p in os.listdir(self.slots.root) if ".freeing-" in p][0]
        os.rename(os.path.join(self.slots.root, path),
                  os.path.join(self.slots.root, f"slot-1.freeing-{int(self.now)}-{DEAD_PID}"))
        self.slots.reap()
        self.assertEqual(self.sys.clones(), [])

    def test_a_failing_list_judges_no_simulator_as_gone(self):
        self.acquire(self.a)
        self.sys.fail = {"list"}
        self.assertEqual(self.slots.reap(), ss.FAILED)
        self.assertEqual(len(self.slots.owned(self.a)), 1)

    def test_failing_simctl_is_reported_not_trusted(self):
        _, udid = self.acquire(self.a)
        self.sys.fail = {"list"}
        self.assertEqual(self.acquire(self.a), (ss.FAILED, ""))
        self.sys.fail = {"delete"}
        self.sys.items[udid]["state"] = "Shutdown"
        self.assertEqual(self.slots.refresh(self.a), ss.FAILED)

    def test_refresh(self):
        self.assertEqual(self.slots.refresh(self.a), ss.NOTHING)
        _, udid = self.acquire(self.a)
        self.assertEqual(self.slots.refresh(self.a), ss.OK)
        del self.sys.items[udid]
        self.assertEqual(self.slots.refresh(self.a), ss.NOTHING)


class SetupAndMainTest(Case):
    def test_setup_makes_both_bases_once(self):
        self.sys.items.clear()
        self.assertEqual(self.slots.setup(), ss.OK)
        self.assertEqual(self.slots.setup(), ss.OK)
        self.assertEqual(self.sys.names(), ["agent-base-ipad", "agent-base-iphone"])

    def test_setup_never_deletes_an_existing_base(self):
        self.sys.items.clear()
        self.sys.add("agent-base-iphone", state="Booted")
        self.sys.add("agent-base-ipad", available=False)
        self.assertEqual(self.slots.setup(), ss.BASE_BOOTED)
        self.assertEqual(self.sys.deleted, [])

    def test_setup_removes_a_base_it_could_not_boot(self):
        self.sys.items.clear()
        self.sys.fail = {"boot"}
        self.assertEqual(self.slots.setup(), ss.FAILED)
        self.assertEqual(self.sys.names(), [])

    def test_setup_without_a_runtime(self):
        self.sys.items.clear()
        self.sys.runtime = None
        self.assertEqual(self.slots.setup(), ss.NO_SETUP)

    def test_not_macos_and_missing_device_flag(self):
        self.sys.supported = lambda: False
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ss.main(["reap"], system=self.sys), ss.NO_SETUP)
            with self.assertRaises(SystemExit) as caught:
                ss.main(["acquire"], system=self.sys)
        self.assertEqual(caught.exception.code, ss.USAGE)

    def test_highest_runtime_that_supports_the_type_wins_numerically(self):
        def runtime(version, types):
            return {"identifier": "com.apple.CoreSimulator.SimRuntime.iOS-" + version.replace(".", "-"),
                    "version": version, "isAvailable": True, "platform": "iOS",
                    "supportedDeviceTypes": [{"identifier": t} for t in types]}
        system = ss.System()
        system._json = lambda *a: {"runtimes": [runtime("9.3", ["x"]), runtime("27.0", ["x"]),
                                                runtime("27.1", ["duo"])]}
        self.assertTrue(system.runtime_for("x").endswith("iOS-27-0"))
        self.assertIsNone(system.runtime_for("y"))


if __name__ == "__main__":
    unittest.main()
