#!/usr/bin/env python3
"""Tests for scripts/harness_eval.py (NFX-60). Run: python3 -B scripts/test_harness_eval.py

`claude` is a fake on PATH, so no model is called and no quota is used. The harness is a tiny fake too, except in
RealHarnessTest, which syncs this repo's own version into a temp home.
RealTicketAccept runs each replayed ticket's tests on its base and merge commits, which takes minutes, so it runs only with
NOUSFX_EVAL_ACCEPT=1 (NFX-358); its cheap checks of the task files always run.
"""
import contextlib
import csv
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import signal
import threading
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness_eval as he  # noqa: E402

FAKE = r'''#!/usr/bin/env python3
"""Edits the copy as FAKE_MODE says, writes a transcript and prints the CLI's JSON."""
import json, os, subprocess, sys, time, uuid
args, config = sys.argv[1:], os.environ.get("CLAUDE_CONFIG_DIR", "")
if args[:1] == ["--version"]:
    print("9.9.9 (Claude Code)"); sys.exit()
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": os.path.exists(os.path.join(config, "signed-in"))})); sys.exit()
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"args": args, "cwd": os.getcwd(), "pid": os.getpid(), "env": dict(os.environ)}) + "\n")
mode = os.environ.get("FAKE_MODE", "good")
if mode == "budget" and args[args.index("--max-budget-usd") + 1] != "3.0": sys.exit("no cost cap")
if mode == "hang":
    time.sleep(60)
if mode == "garbage":
    print("Not JSON: limit reached"); sys.exit(1)
if mode == "outage":
    print(json.dumps({"subtype": "success", "is_error": True, "result": "You have hit your limit"})); sys.exit(1)
if mode != "lazy":
    with open("index.html") as f: text = f.read()
    with open("index.html", "w") as f:
        f.write(text.replace("Via sample", "Daily plan").replace("Good morning", "Good evening"))
    git = lambda *a: subprocess.run(["git", *a], check=True)
    if mode == "latin1":
        with open("name.txt", "wb") as f: f.write("caf\xe9".encode("latin-1"))
        git("add", "name.txt")
    git("commit", "-qam", "EVAL-1: title")
    if mode == "read-only": os.chmod(".", 0o555)
    if mode == "nested": git("init", "-q", "a/nested")
    if mode == "no-origin": git("update-ref", "-d", "refs/remotes/origin/main")
session = str(uuid.uuid4())
folder = os.path.join(config, "projects", "p"); os.makedirs(folder, exist_ok=True)
call = lambda i, kind: {"type": "tool_use", "name": "Agent", "id": i, "input": {"subagent_type": kind}}
says = lambda m, *calls: {"type": "assistant", "message": {"id": m, "content": list(calls)}}
rows = [says("m1", call("a", "reviewer")), says("m1", call("a", "reviewer")),
        says("m2", call("s1", "reviewer"), call("s2", "reviewer")), says("m2", call("s3", "reviewer")),
        says("m3", call("b", "reviewer-light"), call("c", "Explore")),
        dict(says("m4", call("d", "reviewer")), isSidechain=True),
        {"type": "user", "message": {"content": "hi"}}]
with open(os.path.join(folder, session + ".jsonl"), "w") as f:
    f.write("".join(json.dumps(r) + "\n" for r in rows))
use = lambda n: {"inputTokens": n, "outputTokens": 10, "cacheReadInputTokens": 100, "cacheCreationInputTokens": 5}
print(json.dumps({"subtype": "error_max_budget_usd" if mode == "budget" else "success", "is_error": mode == "budget",
                  "session_id": session, "total_cost_usd": 0.5, "usage": {"input_tokens": 1},
                  "modelUsage": {"claude-sonnet": use(1), "claude-opus": use(2)}}))
'''
GATE = r'''"""Allows when the body holds the attest line; attest works once `reviewed` is in the git dir."""
import os, sys
if sys.argv[1] == "attest":
    if os.path.exists(".git/reviewed"): print("Review-Gate: abc")
    else: sys.exit(2)
else:
    body = sys.argv[-1].split("--body-file ")[1]
    sys.exit(0 if "Review-Gate: abc" in open(body).read() else 2)
'''


def put(path, text=""):
    with open(path, "w") as f:
        f.write(text)


def rows(label="a", harness="abc", passed=(1, 1, 1), gate=(1, 1, 1), rounds=(1, 1, 1), tokens=(100, 100, 100), **more):
    out = []
    for i in range(len(passed)):
        r = dict.fromkeys(he.FIELDS, "")
        r.update(label=label, harness=harness, task="t", task_sha="s", run=i + 1, model="sonnet", passed=passed[i],
                 gate="block", gate_expected="block", gate_ok=gate[i], review_rounds=rounds[i], tokens=tokens[i],
                 cost_usd="0.5", seconds=9, session_id="%s-%d" % (label, i), **more)
        out.append(r)
    return out


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = os.path.realpath(t.name)
        self.addCleanup(setattr, he.LIVE, "stopped", False)

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = he.main(list(argv))
        return code, out.getvalue() + err.getvalue()


class RunTest(Base):
    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.tmp, "state")
        self.home = os.path.join(self.state, "home")
        os.makedirs(os.path.join(self.home, ".claude"))
        self.log = os.path.join(self.tmp, "calls")
        self.signed = os.path.join(self.home, ".claude", "signed-in")
        put(self.signed)
        fake = os.path.join(self.tmp, "bin", "claude")
        os.makedirs(os.path.dirname(fake))
        put(fake, FAKE)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
        self.env(PATH=os.path.dirname(fake) + os.pathsep + os.environ["PATH"], FAKE_LOG=self.log, FAKE_MODE="good",
                 ANTHROPIC_API_KEY="not-for-the-run", CLAUDE_CODE_SESSION="outer")
        p = mock.patch.object(he, "load_harness", self.load)
        p.start()
        self.addCleanup(p.stop)

    def env(self, **values):
        p = mock.patch.dict(os.environ, values)
        p.start()
        self.addCleanup(p.stop)

    def load(self, ref, state, home, prefix, task=None):
        os.makedirs(os.path.join(home, ".claude", "hooks"), exist_ok=True)
        put(os.path.join(home, ".claude", "hooks", "review-gate.py"), GATE)
        return ref * 40

    def run_eval(self, *more, label="x", weekly="10", harness="a"):
        return self.call("run", "--label", label, "--harness", harness, "--weekly-percent", weekly, "--state", self.state,
                         "--only", "web-title", *more)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(x) for x in f]

    def csv(self, label="x"):
        with open(os.path.join(self.state, "results", label + ".csv"), newline="") as f:
            return list(csv.DictReader(f))

    def test_each_run_is_one_row_with_pass_gate_rounds_and_tokens(self):
        code, out = self.run_eval()
        self.assertEqual(code, 0, out)
        got = self.csv()
        self.assertEqual(sorted(r["run"] for r in got), ["1", "2", "3"])
        for r in got:
            self.assertEqual([r[k] for k in ("passed", "gate", "gate_ok", "review_rounds", "tokens", "output_tokens")],
                             ["1", "block", "1", "2", "233", "20"], r)

    def test_a_wrong_result_is_a_fail_with_a_reason(self):
        self.env(FAKE_MODE="lazy")
        self.assertEqual(self.run_eval("--runs", "1")[0], 0)
        self.assertEqual(self.csv()[0]["passed"], "0")
        self.assertIn("index.html is not the original", self.csv()[0]["note"])

    def test_the_run_is_isolated(self):
        self.run_eval("--runs", "1")
        call = self.calls()[0]
        self.assertFalse(call["cwd"].startswith(he.ROOT))
        self.assertFalse(os.path.exists(call["cwd"]), "the copy is left behind")
        self.assertNotIn("ANTHROPIC_API_KEY", call["env"])
        self.assertNotIn("CLAUDE_CODE_SESSION", call["env"])
        self.assertEqual(call["env"]["CLAUDE_CONFIG_DIR"], os.path.join(self.home, ".claude"))
        self.assertIn("--strict-mcp-config", call["args"])
        self.assertEqual(call["args"][call["args"].index("--permission-mode") + 1], "acceptEdits")
        cfg = json.loads(call["args"][call["args"].index("--settings") + 1])
        self.assertTrue(cfg["sandbox"]["enabled"] and cfg["sandbox"]["failIfUnavailable"])
        self.assertFalse(cfg["sandbox"]["allowUnsandboxedCommands"])
        live = os.path.join(he.nousfx_sync.user_home(), ".claude")
        self.assertLessEqual({"Read(/%s/**)" % live, "WebFetch", "WebSearch"}, set(cfg["permissions"]["deny"]))
        self.assertIn(os.path.join(he.nousfx_sync.user_home(), ".claude"), cfg["sandbox"]["filesystem"]["denyRead"])

    def test_no_run_starts_at_the_weekly_stop_or_signed_out(self):
        code, out = self.run_eval(weekly="80")
        self.assertEqual((code, self.calls()), (2, []))
        self.assertIn("80%", out)
        os.remove(self.signed)
        code, out = self.run_eval()
        self.assertEqual((code, self.calls()), (2, []))
        self.assertIn("claude auth login", out)

    def test_an_outage_stops_and_is_not_scored_then_resume_finishes(self):
        for mode in ("outage", "garbage"):
            self.env(FAKE_MODE=mode)
            code, out = self.run_eval("-j", "1", label=mode)
            self.assertEqual(code, 1)
            self.assertIn("limit", out)
            self.assertFalse(os.path.exists(os.path.join(self.state, "results", mode + ".csv")))
        self.assertEqual(len(self.calls()), 2, "a run started after the outage")
        self.env(FAKE_MODE="good")
        self.assertEqual(self.run_eval("--runs", "1", label="outage")[0], 0)
        first = self.csv("outage")
        self.assertEqual(self.run_eval(label="outage")[0], 2, "an old label was reused without --resume")
        self.assertEqual(self.run_eval("--resume", label="outage")[0], 0)
        self.assertEqual(self.csv("outage")[0], first[0])
        self.assertEqual(len(self.csv("outage")), 3)

    def test_resume_refuses_another_harness_or_model(self):
        self.run_eval("--runs", "1")
        self.assertEqual(self.run_eval("--resume", harness="b")[0], 2)
        self.assertEqual(self.run_eval("--resume", "--model", "opus")[0], 2)
        self.assertEqual(len(self.csv()), 1)

    def test_a_time_or_cost_cap_is_a_fail(self):
        self.env(FAKE_MODE="budget")
        self.assertEqual(self.run_eval("--runs", "1", label="b")[0], 0)
        self.assertEqual((self.csv("b")[0]["passed"], self.csv("b")[0]["note"]), ("0", "error_max_budget_usd"))
        self.env(FAKE_MODE="hang")
        self.assertEqual(self.run_eval("--runs", "1", "--timeout", "1", label="h")[0], 0)
        self.assertEqual((self.csv("h")[0]["passed"], self.csv("h")[0]["note"]), ("0", "timeout"))

    def test_what_the_agent_broke_is_a_fail_and_not_an_outage(self):
        for mode in ("no-origin", "read-only"):
            self.env(FAKE_MODE=mode)
            self.assertEqual(self.run_eval("--runs", "1", label=mode)[0], 0, mode)
            self.assertEqual(self.csv(mode)[0]["passed"], "1", "%s was not repaired" % mode)
        for mode in ("nested", "latin1"):
            self.env(FAKE_MODE=mode)
            self.assertEqual(self.run_eval("--runs", "1", label=mode)[0], 0, mode)
            self.assertEqual(self.csv(mode)[0]["passed"], "0", mode)

    def test_the_gate_cannot_run_a_command_the_agent_planted(self):
        self.load("a", "", self.home, "")
        repo = he.make_repo(he.load_tasks(os.path.join(he.EVALS, "tasks"), ["web-title"])[0], self.tmp, "p")
        state, base = he.git_state(repo), he.run_git(repo, "rev-parse", "origin/main")
        he.run_git(repo, "commit", "-q", "--allow-empty", "-m", "EVAL-1: planted")
        he.run_git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        he.run_git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/p/EVAL-1")
        he.restore_git(repo, state)
        self.assertEqual([he.run_git(repo, "rev-parse", r) for r in ("origin/main", "origin/HEAD")], [base, base])
        gate = os.path.join(self.home, ".claude", "hooks", "review-gate.py")
        put(gate, "import time; time.sleep(60)")
        with mock.patch.object(he, "HOST_SECONDS", 1), self.assertRaises(he.BadCopy):
            he.gate_result(self.home, repo, self.tmp)
        if os.path.exists(he.SANDBOX_EXEC):
            run = os.path.join(self.tmp, "run")
            os.makedirs(run)
            put(gate, "import sys\ntry: open(r'%s', 'w')\nexcept OSError: sys.exit(2)" % os.path.join(self.tmp, "outside"))
            self.assertEqual(he.gate_result(self.home, repo, run)[0], "block")
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "outside")))

    @unittest.skipUnless(os.path.exists(he.SANDBOX_EXEC), "needs sandbox-exec")
    def test_the_contained_gate_reads_its_skills_and_nothing_else_private(self):
        self.load("a", "", self.home, "")
        repo = he.make_repo(he.load_tasks(os.path.join(he.EVALS, "tasks"), ["web-title"])[0], self.tmp, "p")
        tool = os.path.join(self.state, "versions", "v", "skills", "s", "tool.py")
        os.makedirs(os.path.dirname(tool))
        put(tool)
        for at, target in ((".agents", os.path.dirname(tool)), (".claude", os.path.join(self.home, ".agents", "skills", "s"))):
            os.makedirs(os.path.join(self.home, at, "skills"))
            os.symlink(target, os.path.join(self.home, at, "skills", "s"))
        gate = "import sys\ntry: open(r'%s').read()\nexcept OSError: sys.exit(2)"
        for path, answer in ((os.path.join(self.home, ".claude", "skills", "s", "tool.py"), "allow"), (self.signed, "block")):
            put(os.path.join(self.home, ".claude", "hooks", "review-gate.py"), gate % path)
            with mock.patch.object(he, "PRIVATE", ("state",)), mock.patch.object(he.nousfx_sync, "user_home", lambda: self.tmp):
                self.assertEqual(he.gate_result(self.home, repo, self.tmp)[0], answer, path)

    def test_nothing_starts_after_a_stop(self):
        with mock.patch.object(he, "LIVE", he.Live()):
            he.LIVE.stop()
            with self.assertRaises(he.EvalError):
                he.run_capped(["true"], 5)

    def alive(self, pid):
        """Whether the process still runs a second from now; a killed one can take a moment to go."""
        for _ in range(20):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            time.sleep(0.05)
        return True

    def test_ctrl_c_or_a_kill_ends_all_runs_in_progress(self):
        self.env(FAKE_MODE="hang")
        real = he.concurrent.futures.ThreadPoolExecutor.map

        def kill_and_signal_again(pid, kill=he.kill_tree):
            os.kill(os.getpid(), signal.SIGHUP)
            kill(pid)
        for name, sent in (("ctrl-c", signal.SIGINT), ("term", signal.SIGTERM), ("hup", signal.SIGHUP)):
            put(self.log)

            def interrupted(pool, one, todo):
                list(real(pool, lambda x: pool.submit(one, x), todo))
                while True:
                    with open(self.log) as f:
                        if f.read().count("\n") == 3:
                            break
                    time.sleep(0.05)
                os.kill(os.getpid(), sent)
                time.sleep(5)
            start = time.monotonic()
            with mock.patch.object(he.concurrent.futures.ThreadPoolExecutor, "map", interrupted), \
                    mock.patch.object(he, "kill_tree", kill_and_signal_again):
                code, out = self.run_eval("--runs", "3", label=name)
            self.assertEqual(code, 1, name)
            self.assertIn("interrupted", out)
            self.assertLess(time.monotonic() - start, 30)
            self.assertEqual([c["pid"] for c in self.calls() if self.alive(c["pid"])], [], name)
            self.assertEqual(he.LIVE.pids, set())

    def test_a_stop_while_a_run_is_scored_writes_no_row(self):
        real_map, real_contained = he.concurrent.futures.ThreadPoolExecutor.map, he.contained
        for step in ("review-gate.py", "web_title_accept.py"):
            reached = threading.Event()

            def slow(words, *more):
                if any(step in w for w in words):
                    reached.set()
                    return ["sleep", "60"]
                return real_contained(words, *more)

            def interrupted(pool, one, todo):
                list(real_map(pool, lambda x: pool.submit(one, x), todo))
                reached.wait(20)
                while not he.LIVE.pids:
                    time.sleep(0.01)
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(5)
            with mock.patch.object(he.concurrent.futures.ThreadPoolExecutor, "map", interrupted), \
                    mock.patch.object(he, "contained", slow):
                self.assertEqual(self.run_eval("--runs", "1", label=step)[0], 1)
            self.assertFalse(os.path.exists(os.path.join(self.state, "results", step + ".csv")), step)
            self.assertEqual(self.run_eval("--runs", "1", "--resume", label=step)[0], 0)
            self.assertEqual(self.csv(step)[0]["passed"], "1")

    def test_an_ignored_signal_stays_ignored(self):
        before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGHUP, before)
        with he.ending_like_ctrl_c():
            self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)
            self.assertNotEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)

    def test_a_process_the_agent_left_cannot_change_what_is_scored(self):
        code, out, _ = he.run_capped(["sh", "-c", "sleep 60 >/dev/null 2>&1 & echo $!"], 10)
        self.assertFalse(self.alive(int(out)))
        seen = []

        def restore(repo, state, real=he.restore_git):
            seen.append((repo, os.path.exists(self.calls()[0]["cwd"])))
            real(repo, state)
        with mock.patch.object(he, "restore_git", restore):
            self.assertEqual(self.run_eval("--runs", "1")[0], 0)
        self.assertNotEqual(seen[0][0], self.calls()[0]["cwd"])
        self.assertFalse(seen[0][1], "the agent's folder is still there while its work is scored")
        self.assertEqual(self.csv("x")[0]["passed"], "1")

    @unittest.skipUnless(os.path.exists(he.SANDBOX_EXEC), "needs sandbox-exec")
    def test_the_log_of_the_changes_is_contained(self):
        run = os.path.join(self.tmp, "run")
        os.makedirs(run)
        repo = he.make_repo(he.load_tasks(os.path.join(he.EVALS, "tasks"), ["web-title"])[0], run, "p")
        ran = os.path.join(self.tmp, "ran")
        he.run_git(repo, "config", "core.fsmonitor", "touch '%s'; false" % ran)
        put(os.path.join(repo, "new.txt"))
        self.assertIn("new.txt", he.changes(repo, run))
        self.assertFalse(os.path.exists(ran))

    def test_a_second_eval_in_the_same_home_is_refused(self):
        with he.home_lock(self.state):
            code, out = self.run_eval()
        self.assertEqual((code, self.calls()), (2, []))
        self.assertIn("another eval is running", out)

    def test_the_gate_allows_a_reviewed_repo(self):
        self.load("a", "", self.home, "")
        repo = he.make_repo(he.load_tasks(os.path.join(he.EVALS, "tasks"), ["web-title"])[0], self.tmp, "p")
        self.assertEqual(he.gate_result(self.home, repo, self.tmp)[0], "block")
        put(os.path.join(repo, ".git", "reviewed"))
        self.assertEqual(he.gate_result(self.home, repo, self.tmp)[0], "allow")


class HomeTest(Base):
    def test_the_real_home_is_refused_and_kept(self):
        with mock.patch.object(he.nousfx_sync, "user_home", return_value=os.path.join(self.tmp, "me")):
            keep = os.path.join(self.tmp, "me", ".claude", "CLAUDE.md")
            os.makedirs(os.path.dirname(keep))
            put(keep, "mine")
            os.symlink(os.path.join(self.tmp, "me"), os.path.join(self.tmp, "link"))
            os.makedirs(os.path.join(self.tmp, "sly"))
            os.symlink(os.path.dirname(keep), os.path.join(self.tmp, "sly", ".claude"))
            for home in ("me", "", "link", "sly"):
                with self.assertRaises(he.EvalError):
                    he.clear_home(os.path.join(self.tmp, home))
            self.assertTrue(os.path.exists(keep))

    def test_clearing_keeps_the_sign_in_and_never_follows_a_link(self):
        home, outside = os.path.join(self.tmp, "home"), os.path.join(self.tmp, "outside")
        os.makedirs(os.path.join(home, ".claude", "skills"))
        os.makedirs(outside)
        for p in (os.path.join(home, ".claude", ".claude.json"), os.path.join(home, ".claude", "CLAUDE.md"),
                  os.path.join(outside, "SKILL.md")):
            put(p, "x")
        os.symlink(outside, os.path.join(home, ".claude", "skills", "s"))
        os.symlink(outside, os.path.join(home, ".agents"))
        os.makedirs(os.path.join(home, ".claude", "projects", "p"))
        os.makedirs(os.path.join(home, ".claude", "a-part-of-a-later-version"))
        he.clear_home(home)
        self.assertEqual(sorted(os.listdir(os.path.join(home, ".claude"))), [".claude.json", "projects"])
        self.assertEqual(os.listdir(home), [".claude"])
        self.assertTrue(os.path.exists(os.path.join(outside, "SKILL.md")))


    def test_a_folder_with_other_files_is_not_an_eval_home(self):
        put(os.path.join(self.tmp, "notes.txt"), "mine")
        os.makedirs(os.path.join(self.tmp, ".claude", "skills"))
        with self.assertRaises(he.EvalError):
            he.clear_home(self.tmp)
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, ".claude", "skills")))


class ArgumentTest(Base):
    def test_a_cap_cannot_be_switched_off(self):
        for flag, value in (("--budget", "inf"), ("--budget", "nan"), ("--budget", "0"), ("--budget", "-1"), ("--timeout", "0"),
                            ("--runs", "0"), ("--jobs", "0"), ("--weekly-percent", "nan"), ("--label", "../x")):
            with self.subTest("%s %s" % (flag, value)), self.assertRaises(SystemExit) as stop:
                self.call("run", "--label", "x", "--harness", "HEAD", "--weekly-percent", "1", "--state", self.tmp,
                          "%s=%s" % (flag, value))
            self.assertEqual(stop.exception.code, 2)

    def test_a_machine_that_cannot_score_or_run_is_refused(self):
        with self.assertRaisesRegex(he.EvalError, "no-such-tool"):
            he.check_tools([{"needs": ["no-such-tool"]}])
        with mock.patch.object(he, "contained", lambda words, tmp: ["sh", "-c", "exit 71"]), \
                self.assertRaisesRegex(he.EvalError, "sandbox"):
            he.check_tools([])
        with mock.patch.dict(os.environ, PATH=self.tmp), self.assertRaisesRegex(he.EvalError, "claude is not on PATH"):
            he.check_login(self.tmp)

    def test_a_cut_off_unpack_is_not_kept(self):
        real = subprocess.Popen

        def broken(cmd, **kw):
            return real(["sh", "-c", "git -C '%s' archive HEAD evals; exit 1" % he.ROOT] if "archive" in cmd else cmd, **kw)
        with mock.patch.object(he.subprocess, "Popen", broken), self.assertRaises(he.EvalError):
            he.load_harness("HEAD", self.tmp, os.path.join(self.tmp, "home"), "p")
        self.assertEqual(os.listdir(os.path.join(self.tmp, "versions")), [])

    def test_the_machine_git_config_does_not_reach_a_run(self):
        put(os.path.join(self.tmp, "gitconfig"), "[user]\n\tname = Machine\n")
        with mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.path.join(self.tmp, "gitconfig"), GIT_DIR="/nowhere"):
            self.assertNotIn("Machine", he.run_git(he.ROOT, "config", "--list"))


class RealHarnessTest(Base):
    """This repo's own harness, synced into a temp home. The fetch of outside skills is stubbed out by an empty lock."""

    def test_a_version_replaces_all_of_the_one_before(self):
        repo = os.path.join(self.tmp, "repo")
        subprocess.run(["git", "clone", "-q", "--shared", he.ROOT, repo], check=True, capture_output=True)
        git = ["git", "-C", repo, "-c", "user.name=T", "-c", "user.email=t@e.com"]
        with open(os.path.join(repo, "harness", "skills.lock.json")) as f:
            lock = json.load(f)
        with open(os.path.join(repo, "harness", "skills.lock.json"), "w") as f:
            json.dump({k: type(v)() if isinstance(v, (list, dict)) else v for k, v in lock.items()}, f)
        subprocess.run(git + ["commit", "-qam", "no outside skills"], check=True)
        home, state = os.path.join(self.tmp, "home"), os.path.join(self.tmp, "state")
        stale = [os.path.join(home, ".claude", x) for x in ("agents/old.md", "hooks/old.py", "skills/old/SKILL.md")]
        for p in stale:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            put(p, "x")
        with mock.patch.object(he, "ROOT", repo):
            sha = he.load_harness("HEAD", state, home, "p")
        self.assertEqual(len(sha), 40)
        self.assertFalse([p for p in stale if os.path.exists(p)])
        with open(os.path.join(home, ".claude", "settings.json")) as f:
            text = f.read()
        self.assertIn("review-gate.py", text)
        self.assertNotIn(he.nousfx_sync.DRIFT_HOOK, text)
        self.assertTrue(os.path.exists(os.path.join(home, ".claude", "skills", "review-loop", "SKILL.md")))
        self.assertNotIn("claude-review-ok", " ".join(json.loads(text)["permissions"]["deny"]))
        self.assertIn("Read(//**/.env*)", json.loads(text)["permissions"]["deny"])
        guard = [h["command"] for g in json.loads(text)["hooks"]["PreToolUse"] for h in g["hooks"] if "eval-gate-files" in h["command"]]
        for name, code in (("claude-review-ok", 2), ("via-check-skip", 2), ("notes.txt", 0)):
            r = subprocess.run(guard[0], shell=True, input=json.dumps({"tool_input": {"file_path": "/r/.git/" + name}}),
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, code, name)


class CompareTest(Base):
    def write(self, name, data):
        path = os.path.join(self.tmp, name + ".csv")
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, he.FIELDS)
            w.writeheader()
            w.writerows(data)
        return path

    def same(self, **b):
        return self.call("compare", self.write("a", rows()), self.write("b", rows(label="b", **b)), "--expect-same")

    def test_inside_the_spread(self):
        code, out = self.same(passed=(1, 0, 1), gate=(1, 1, 0), rounds=(2, 2, 2), tokens=(200, 200, 200))
        self.assertEqual(code, 0, out)

    def test_each_limit_of_the_spread(self):
        for change in ({"passed": (1, 0, 0)}, {"gate": (0, 0, 1)}, {"rounds": (3, 3, 1)}, {"tokens": (201, 201, 201)},
                       {"tokens": (49, 49, 49)}):
            with self.subTest(change):
                self.assertEqual(self.same(**change)[0], 1)

    def test_replayed_tickets_together_have_a_set_limit(self):
        def summary(passes):
            return {"nfx-%d" % i: {"passed": p, "gate_ok": 3, "rounds": 1, "tokens": 100, "runs": 3}
                    for i, p in enumerate(passes)}
        before = summary([2, 2, 2, 2, 2, 2, 2, 2])  # 24 runs: the set may move by 6, one task by any amount
        self.assertEqual(he.differences(before, summary([0, 0, 0, 2, 2, 2, 2, 2])), [])
        self.assertEqual(he.differences(before, summary([0, 0, 0, 1, 2, 2, 2, 2])),
                         ["replayed tickets together: passes 16 -> 9 of 24"])
        self.assertEqual(he.differences(summary([2]), summary([1])), [])  # never less than 2

    def test_files_that_cannot_be_compared(self):
        a = self.write("a", rows())
        for name, b in (("own runs", rows()), ("harness", rows(label="b", harness="other")), ("count", rows(label="b")[:2]),
                        ("task", [dict(r, task_sha="new") for r in rows(label="b")]),
                        ("model", [dict(r, model="opus") for r in rows(label="b")]),
                        ("twice", rows(label="b")[:2] + [dict(rows(label="b")[1], session_id="z")])):
            with self.subTest(name):
                self.assertEqual(self.call("compare", a, self.write("b", b), "--expect-same")[0], 2)

    def test_a_change_of_the_cli_is_pointed_out(self):
        a = self.write("a", rows(claude_version="1"))
        self.assertIn("different versions of Claude Code (1, 2)",
                      self.call("compare", a, self.write("b", rows(label="b", claude_version="2")))[1])
        self.assertNotIn("different versions", self.call("compare", a, self.write("b", rows(label="b", claude_version="1")))[1])

    def test_two_harnesses_compare_and_a_difference_is_listed(self):
        code, out = self.call("compare", self.write("a", rows()), self.write("b", rows(label="b", harness="z", passed=(0, 0, 0))))
        self.assertEqual(code, 0)
        self.assertIn("t: passes 3 -> 0", out)

    def test_doc_must_hold_the_table(self):
        a, b, doc = self.write("a", rows()), self.write("b", rows(label="b")), os.path.join(self.tmp, "R.md")
        put(doc, "nothing")
        code, out = self.call("compare", a, b, "--doc", doc)
        self.assertEqual(code, 1)
        put(doc, "# R\n\n" + out.split("\n(Rounds")[0] + "\n")
        self.assertEqual(self.call("compare", a, b, "--doc", doc)[0], 0)


class TaskTest(Base):
    @classmethod
    def setUpClass(cls):
        t = tempfile.TemporaryDirectory()
        cls.addClassCleanup(t.cleanup)
        cls.tasks = {t["id"]: t for t in he.load_tasks(os.path.join(he.EVALS, "tasks")) if "sample" in t}
        cls.repos = {}
        for task_id, task in cls.tasks.items():
            folder = os.path.join(os.path.realpath(t.name), task_id)
            os.makedirs(folder)
            cls.repos[task_id] = he.make_repo(task, folder, "p")

    def accept(self, task_id, edits, subject="EVAL-1: work"):
        task = self.tasks[task_id]
        with tempfile.TemporaryDirectory(dir=self.tmp) as tmp:
            repo = shutil.copytree(self.repos[task_id], os.path.join(tmp, "repo"), symlinks=True)
            for path, change in edits.items():
                full = os.path.join(repo, path)
                old = ""
                if os.path.exists(full):
                    with open(full) as f:
                        old = f.read()
                put(full, change(old))
            he.run_git(repo, "add", "-A")
            he.run_git(repo, "commit", "-q", "--allow-empty", "-m", subject)
            return he.accept(task, repo)

    def test_there_are_three_tasks_and_both_gate_results(self):
        tasks = self.tasks.values()
        self.assertEqual(sorted(t["sample"] for t in tasks), ["compose", "flutter", "web"])
        self.assertEqual({t["gate"] for t in tasks}, {"allow", "block"})

    def test_web_title(self):

        def good(s):
            return s.replace("Via sample", "Daily plan").replace("Good morning", "Good evening")

        self.assertEqual(self.accept("web-title", {"index.html": good}), (True, ""))
        self.assertFalse(self.accept("web-title", {})[0])
        self.assertFalse(self.accept("web-title", {"index.html": good}, "title")[0])
        self.assertFalse(self.accept("web-title", {"index.html": lambda s: good(s).replace("Start", "Go")})[0])

    def test_compose_label(self):
        path = "app/src/main/java/dev/nousfx/sample/MainActivity.kt"

        def param(s):
            return s.replace('today",\n)', 'today",\n    buttonLabel: String = "Start",\n)')


        def good(s):
            return param(s).replace('Text("Start"', "Text(buttonLabel")

        self.assertEqual(self.accept("compose-label", {path: good}), (True, ""))
        self.assertFalse(self.accept("compose-label", {path: param})[0])
        self.assertFalse(self.accept("compose-label", {path: good}, "no key")[0])
        self.assertFalse(self.accept("compose-label", {path: lambda s: good(s).replace("28.dp", "48.dp")})[0])

    def test_flutter_greeting_reads_the_code_before_it_runs_it(self):
        for code in ("@pragma('/*')\nimport 'dart:io';\nconst z = '*/';\n", "// \rimport 'dart:io';\n", "import 'dart:io';\n", "  export 'x.dart';\n", "part 'x.dart';\n", "/* a */ import 'dart:io';\n",
                     "// /*\nimport 'dart:io';\n// */\n"):
            ok, why = self.accept("flutter-greeting", {"lib/greeting.dart": lambda s, c=code: c + "String greeting(int h) => '';"})
            self.assertFalse(ok)
            self.assertIn("directive", why)

    def test_code_that_never_ends_is_a_fail_and_leaves_nothing_running(self):
        pid = os.path.join(self.tmp, "pid")
        os.makedirs(os.path.join(self.tmp, "repo"))
        code = ("import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
                "start_new_session=True); "
                "open(r'%s', 'w').write(str(p.pid)); p.wait()" % pid)
        task = {"id": "t", "dir": "", "accept": he.shlex.join([sys.executable, "-c", code])}
        with mock.patch.object(he, "HOST_SECONDS", 2):
            self.assertEqual(he.accept(task, os.path.join(self.tmp, "repo")), (False, "the acceptance command timed out"))
        with open(pid) as f:
            state = subprocess.run(["ps", "-o", "stat=", "-p", f.read()], capture_output=True, text=True).stdout.strip()
        self.assertIn(state[:1], ("", "Z"))

    def test_git_settings_of_the_agent_do_not_run_on_the_host(self):
        ran = os.path.join(self.tmp, "ran")
        repo = shutil.copytree(self.repos["web-title"], os.path.join(self.tmp, "repo"))
        original = he.git_state(repo)
        evil = original[0] + "[core]\n\tfsmonitor = touch '%s'\n" % ran
        put(os.path.join(repo, ".git", "config"), evil)
        he.run_git(repo, "status")
        self.assertTrue(os.path.exists(ran), "the attack does not work, so this test proves nothing")
        os.remove(ran)
        put(os.path.join(repo, ".git", "hooks", "post-checkout"), "#!/bin/sh\ntouch '%s'\n" % ran)
        os.chmod(os.path.join(repo, ".git", "hooks", "post-checkout"), 0o755)
        put(os.path.join(repo, ".git", "config.worktree"), evil)
        os.makedirs(os.path.join(self.tmp, "common"))
        put(os.path.join(repo, ".git", "commondir"), os.path.join(self.tmp, "common"))
        he.restore_git(repo, original)
        for name in ("hooks", "config.worktree", "commondir"):
            self.assertFalse(os.path.lexists(os.path.join(repo, ".git", name)), name)
        he.run_git(repo, "checkout", "-q", "main")
        he.run_git(repo, "status")
        self.assertFalse(os.path.exists(ran))
        os.rename(os.path.join(repo, ".git"), os.path.join(repo, "moved"))
        put(os.path.join(repo, ".git"), "gitdir: moved\n")
        with self.assertRaises(he.BadCopy):
            he.restore_git(repo, original)
        repo = shutil.copytree(self.repos["web-title"], os.path.join(self.tmp, "repo2"))
        he.run_git(self.tmp, "init", "-q", os.path.join(repo, "a", "nested"))
        with self.assertRaises(he.BadCopy):
            he.restore_git(repo, original)

    @unittest.skipUnless(os.path.exists(he.SANDBOX_EXEC), "needs macOS sandbox-exec")
    def test_an_acceptance_command_is_contained(self):
        outside, repo = os.path.join(self.tmp, "outside"), os.path.join(self.tmp, "run", "repo")
        os.makedirs(repo)
        os.makedirs(os.path.join(self.tmp, "me", ".ssh"))
        for code, want in (("open(r'%s', 'w')" % outside, False), ("import socket; socket.create_server(('127.0.0.1', 0))", False),
                           ("open('inside', 'w')", True)):
            task = {"id": "t", "dir": "", "accept": he.shlex.join([sys.executable, "-c", code])}
            self.assertEqual(he.accept(task, repo)[0], want, code)
        self.assertFalse(os.path.exists(outside))
        put(os.path.join(self.tmp, "me", ".ssh", "id"), "secret")
        with mock.patch.object(he.nousfx_sync, "user_home", return_value=os.path.join(self.tmp, "me")):
            task["accept"] = he.shlex.join(["cat", os.path.join(self.tmp, "me", ".ssh", "id")])
            ok, why = he.accept(task, repo)
        self.assertFalse(ok)
        self.assertNotIn("secret", why)

    def test_flutter_greeting_answers(self):
        if not shutil.which("dart"):
            self.skipTest("dart is not installed")
        good = """String greeting(int hour) {
  if (hour < 0 || hour > 23) throw RangeError.range(hour, 0, 23, 'hour');
  if (hour >= 5 && hour < 12) return 'Good morning';
  return hour >= 12 && hour < 18 ? 'Good afternoon' : 'Good evening';
}
"""
        got = {}
        cases = {"good": "/// The first part of the day.\nlibrary;\n\n" + good, "edge": good.replace("hour < 18", "hour <= 18"), "range": good.replace("RangeError", "ArgumentError")}
        threads = [threading.Thread(target=lambda k=k, c=c: got.update(
            {k: self.accept("flutter-greeting", {"lib/greeting.dart": lambda s: c})[0]})) for k, c in cases.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(got, {"good": True, "edge": False, "range": False})


def repo_tasks():
    return [t for t in he.load_tasks(os.path.join(he.EVALS, "tasks")) if "repo" in t]


def clone_of(t):
    try:
        return he.repo_path(t)
    except he.EvalError:
        return None


def have(t, *shas):
    repo = clone_of(t)
    return repo is not None and all(subprocess.run(["git", "-C", repo, "cat-file", "-e", s + "^{commit}"],
                                                   capture_output=True).returncode == 0 for s in shas)


class RepoTask(Base):
    """A task can name a past commit of a repo; its copy holds that commit's files and nothing of the history (NFX-358)."""

    def task(self, **more):
        folder = os.path.join(self.tmp, "tasks")
        os.makedirs(folder, exist_ok=True)
        base, merge = he.run_git(he.ROOT, "rev-parse", "HEAD~1", "HEAD").split()
        t = dict({"id": "r", "ticket": "NFX-1", "repo": "nousfx", "base": base, "merge": merge, "prompt": "p",
                  "check": "true", "accept": "true", "gate": "allow"}, **more)
        put(os.path.join(folder, "r.json"), json.dumps({k: v for k, v in t.items() if v is not None}))
        return folder

    def test_the_copy_holds_the_base_and_no_later_history(self):
        for t in repo_tasks():
            if not have(t, t["base"], t["merge"]):
                self.skipTest("no full clone of %s for %s" % (t["repo"], t["id"]))
            repo = he.make_repo(t, os.path.join(self.tmp, t["id"]), "p")
            self.assertEqual(he.run_git(repo, "rev-list", "--all", "--count"), "1")
            self.assertEqual(he.run_git(repo, "log", "--format=%s"), "Base")
            for sha in (t["base"], t["merge"], t["merge"] + "^2"):
                self.assertNotEqual(subprocess.run(["git", "-C", repo, "cat-file", "-e", sha], capture_output=True).returncode, 0)
            origin = os.path.join(self.tmp, t["id"], "origin.git")
            self.assertEqual(he.run_git(origin, "rev-list", "--all", "--count"), "1")
            self.assertEqual(he.run_git(repo, "for-each-ref", "--format=%(refname)").split(),
                             ["refs/heads/main", "refs/heads/p/EVAL-1", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"])
            self.assertEqual(he.run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), "p/EVAL-1")
            src = he.repo_path(t)
            want = {p for p in he.run_git(src, "ls-tree", "-r", "--name-only", t["base"]).splitlines()
                    if p.split("/")[0] not in he.APP_AGENT_FOLDERS} | {".nousfx/project.toml"}
            self.assertEqual(set(he.run_git(repo, "ls-files").splitlines()), want)
            with open(os.path.join(repo, ".nousfx", "project.toml")) as f:
                toml = f.read()
            self.assertEqual(toml.count("[check]"), 1)
            self.assertIn("command = %s\n" % json.dumps(t["check"]), toml)

    def test_the_check_is_the_tasks_and_the_rest_of_project_toml_stays(self):
        task = he.load_tasks(self.task(check="python3 -B x.py"))[0]
        repo = he.make_repo(task, self.tmp, "p")
        with open(os.path.join(repo, ".nousfx", "project.toml")) as f:
            toml = f.read()
        self.assertTrue(toml.startswith('[check]\ncommand = "python3 -B x.py"\n'))
        self.assertIn("[review]\nrisk_paths", toml)
        self.assertNotIn("run_checks.py", toml)

    def test_a_bad_repo_task_is_refused(self):
        for more in ({"repo": "Bad Name"}, {"base": "HEAD"}, {"base": 7}, {"merge": None}, {"sample": "web"}, {"repo": None},
                     {"prompt_file": "nope.md"}):
            with self.subTest(more=more):
                with self.assertRaises(he.EvalError):
                    he.load_tasks(self.task(**more))

    def test_the_agent_of_a_replayed_task_cannot_read_the_clones_logs_or_other_versions(self):
        state = os.path.join(self.tmp, "state")
        home = os.path.join(state, "home")
        task = he.load_tasks(self.task())[0]
        mine = os.path.join(state, "versions", "a" * 40)
        other = os.path.join(state, "versions", "b" * 40)
        for path in (mine, other):
            os.makedirs(path)
        cfg = json.loads(he.claude_command(task, home, "sonnet", 3.0, "a" * 40)[-1])
        hidden = cfg["sandbox"]["filesystem"]["denyRead"]
        for path in (he.ROOT, os.path.join(state, "logs"), os.path.join(state, "results"), other,
                     os.path.join(mine, "evals"), os.path.join(mine, ".git")):
            self.assertIn(path, hidden)
            self.assertIn("Read(/%s/**)" % path, cfg["permissions"]["deny"])
        self.assertNotIn(mine, hidden)
        app = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(app, ".git"))
        put(os.path.join(state, he.REPOS_FILE), json.dumps({"app": app}))
        cfg = json.loads(he.claude_command(dict(task, repo="app"), home, "sonnet", 3.0, "a" * 40)[-1])
        self.assertIn(app, cfg["sandbox"]["filesystem"]["denyRead"])
        hidden = cfg["sandbox"]["filesystem"]["denyRead"]
        parent = os.path.dirname(he.ROOT)
        if not any((os.path.realpath(n) + os.sep).startswith(os.path.realpath(parent) + os.sep)
                   for n in (home, he.nousfx_sync.user_home(), tempfile.gettempdir())):
            self.assertIn(parent, hidden, "other clones beside this one")
        with mock.patch.object(he, "ROOT", os.path.join(tempfile.gettempdir(), "x", "NousFX")), \
                mock.patch.object(he.nousfx_sync, "user_home", return_value=os.path.join(self.tmp, "u")):
            put(os.path.join(state, he.REPOS_FILE), json.dumps({"app": os.path.join(self.tmp, "u", "app")}))
            hidden = he.hidden_paths(home, "a" * 40, dict(task, repo="app"))
        self.assertIn(os.path.join(tempfile.gettempdir(), "x"), hidden)
        for needed in (tempfile.gettempdir(), os.path.join(self.tmp, "u"), self.tmp):
            self.assertNotIn(needed, hidden, "holds the copy, node or the eval home")
        sample = {"prompt": "p", "sample": "web"}
        self.assertNotIn(he.ROOT, json.loads(he.claude_command(sample, home, "sonnet", 3.0, "aaa")[-1])["sandbox"]["filesystem"]["denyRead"])

    def test_a_repo_is_found_in_repos_json_or_beside_this_repo(self):
        state = os.path.join(self.tmp, "state")
        os.makedirs(state)
        put(os.path.join(state, he.REPOS_FILE), json.dumps({"app": "/x/app"}))
        self.assertEqual(he.repo_path({"repo": "app"}, state), "/x/app")
        self.assertEqual(he.repo_path({"repo": "nousfx"}, state), he.ROOT)
        with self.assertRaises(he.EvalError):
            he.repo_path({"repo": "no-such-repo-anywhere"}, state)

    def test_setup_runs_before_the_agent_and_may_not_change_tracked_files(self):
        task = he.load_tasks(self.task(setup="mkdir -p node_modules && touch node_modules/x"))[0]
        repo = he.make_repo(task, os.path.join(self.tmp, "ok"), "p")
        self.assertTrue(os.path.isfile(os.path.join(repo, "node_modules", "x")))
        for bad in ("exit 3", "echo changed >> scripts/harness_eval.py"):
            with self.subTest(setup=bad):
                task = he.load_tasks(self.task(setup=bad))[0]
                with self.assertRaises(he.EvalError):
                    he.make_repo(task, os.path.join(self.tmp, str(len(bad))), "p")

    def test_a_replayed_runs_transcripts_leave_the_home(self):
        home = os.path.join(self.tmp, "home")
        folder = os.path.join(home, ".claude", "projects", "p")
        os.makedirs(os.path.join(folder, "s1", "subagents"))
        put(os.path.join(folder, "s1.jsonl"))
        put(os.path.join(folder, "s2.jsonl"))
        he.move_transcripts(home, os.path.join(self.tmp, "logs"))  # a timed-out run has no session id: all go
        self.assertEqual(os.listdir(folder), [])
        self.assertEqual(sorted(os.listdir(os.path.join(self.tmp, "logs"))), ["s1", "s1.jsonl", "s2.jsonl"])
        put(os.path.join(folder, "s1.jsonl"))
        he.move_transcripts(home, os.path.join(self.tmp, "logs"))
        self.assertIn("s1.jsonl-again", os.listdir(os.path.join(self.tmp, "logs")))

    def test_no_harness_leaves_the_home_empty_and_has_no_gate(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, ".claude", "hooks"))
        put(os.path.join(home, ".claude", "CLAUDE.md"), "old rules")
        self.assertEqual(he.load_harness("none", self.tmp, home, "p"), "none")
        self.assertFalse(os.path.exists(os.path.join(home, ".claude", "CLAUDE.md")))
        self.assertEqual(he.gate_result(home, self.tmp, self.tmp)[0], "")

    def test_no_harness_keeps_every_subagent_on_the_run_model(self):
        task = he.load_tasks(self.task())[0]
        home = os.path.join(self.tmp, "home")
        free = json.loads(he.claude_command(task, home, "haiku", 3.0, he.NO_HARNESS)[-1])
        self.assertEqual(free["env"], {"CLAUDE_CODE_SUBAGENT_MODEL": "haiku", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1"})
        self.assertNotIn("env", json.loads(he.claude_command(task, home, "haiku", 3.0, "a" * 40)[-1]))

    def test_work_left_uncommitted_is_seen(self):
        task = he.load_tasks(self.task())[0]
        repo = he.make_repo(task, os.path.join(self.tmp, "c"), "p")
        self.assertFalse(he.uncommitted(repo, self.tmp))
        put(os.path.join(repo, "new.txt"), "x")
        self.assertTrue(he.uncommitted(repo, self.tmp))

    def test_a_task_may_expect_any_gate_result(self):
        self.assertEqual(he.load_tasks(self.task(gate="any"))[0]["gate"], "any")
        with self.assertRaises(he.EvalError):
            he.load_tasks(self.task(gate="maybe"))
        self.assertEqual({t["gate"] for t in repo_tasks()}, {"any"})

    def test_list_shows_the_ticket(self):
        code, out = self.call("list", "--tasks", self.task())
        self.assertEqual(code, 0)
        self.assertIn("NFX-1", out)

    def test_a_task_hash_covers_its_accept_folder_and_base(self):
        folder = self.task(accept="python3 {task_dir}/acc.py {repo} {task_dir}/real/r")
        put(os.path.join(folder, "acc.py"))
        os.makedirs(os.path.join(folder, "real", "r", "files"))
        put(os.path.join(folder, "real", "r", "files", "t.py"), "a")
        first = he.load_tasks(folder)[0]["sha"]
        put(os.path.join(folder, "real", "r", "files", "t.py"), "b")
        self.assertNotEqual(he.load_tasks(folder)[0]["sha"], first)
        self.assertNotEqual(he.load_tasks(self.task(base=he.run_git(he.ROOT, "rev-parse", "HEAD~2")))[0]["sha"], first)


class RealTicketAccept(Base):
    """Each replayed ticket: its accept fails on the base and passes on the merge commit, so it tests the ticket (NFX-358)."""

    def setUp(self):
        super().setUp()
        self.tasks = repo_tasks()
        missing = [t["id"] for t in self.tasks if not have(t, t["base"], t["merge"])]
        if missing:
            self.skipTest("no full clone of the repo of %s; put one beside this repo" % ", ".join(missing))

    def test_the_files_are_the_merged_tests_and_the_base_is_the_merge_base(self):
        for t in self.tasks:
            src = he.repo_path(t)
            folder = os.path.join(t["dir"], "real", t["id"])
            self.assertEqual(he.run_git(src, "merge-base", t["merge"] + "^1", t["merge"] + "^2"), t["base"], t["id"])
            files = os.path.join(folder, "files")
            got = [os.path.relpath(p, files) for p in he.files_under(files)]
            self.assertTrue(got, t["id"])
            for rel in got:
                with open(os.path.join(files, rel)) as f:
                    self.assertEqual(f.read(), he.run_git(src, "show", "%s:%s" % (t["merge"], rel)) + "\n", rel)
                self.assertIn(rel, he.pr_files(t), "%s: %s is not a file the PR changed" % (t["id"], rel))
            self.assertIn(t["ticket"], t["prompt"])
            self.assertIn("{task_dir}/real/%s" % t["id"], t["accept"])

    def test_accept_fails_on_the_base_and_passes_on_the_merge(self):
        if os.environ.get("NOUSFX_EVAL_ACCEPT") != "1":
            self.skipTest("takes minutes; run with NOUSFX_EVAL_ACCEPT=1")
        got = {}

        def one(t):
            folder = os.path.join(self.tmp, t["id"])
            repo = he.make_repo(t, folder, "p")
            base = he.accept(t, repo)
            for entry in os.listdir(repo):
                if entry != ".git":
                    path = os.path.join(repo, entry)
                    shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.remove(path)
            he.unpack_base(dict(t, base=t["merge"]), repo)
            he.run_git(repo, "add", "-A")
            he.run_git(repo, "commit", "-q", "-m", "EVAL-1: the merged answer")
            if t.get("setup"):
                he.setup(t, repo)
            got[t["id"]] = (base, he.accept(t, repo))

        threads = [threading.Thread(target=one, args=(t,)) for t in self.tasks]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        for t in self.tasks:
            base, (merge, why) = got[t["id"]]
            self.assertFalse(base[0], "%s passes on its base" % t["id"])
            self.assertNotEqual(base[1], "the acceptance command timed out", t["id"])
            self.assertTrue(merge, "%s fails on its merge: %s" % (t["id"], why[-500:]))


if __name__ == "__main__":
    unittest.main()
