#!/usr/bin/env python3
"""Tests for brief_evidence.py, the evidence block of the reviewer's brief (NFX-328).

Most cases run a copy of the script beside stub sub-scripts; RealScripts runs it beside the real ones.
Run: python3 -B claude/skills/review-loop/scripts/test_brief_evidence.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "brief_evidence.py")
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

import testfail  # noqa: E402

SCRIPTS = ("testfail.py", "failure_modes.py", "comment_check.py", "adr_step.py")
PARTS = ("Test-fail check", "Failure modes", "Comment check", "Accepted ADRs")
FLAG = "src/a.py:12 comment retry | twice, the first call may fail"
STUBS = {
    "testfail.py": "print('Tests-Fail-Without: yes t1 base:b1')\nprint('  failing: test_x')",
    "failure_modes.py": "print('Failure-Modes: 2 listed, 1 tested, 1 waived, 0 missing')",
    "comment_check.py": "import sys\n"
                        "if '--keep-list' in sys.argv:\n    print('- vendor: names the external cause')\n"
                        "else:\n    print('comment_check: 0 flags')",
    "adr_step.py": "import sys\nassert sys.argv[1:] == ['--accepted']\nprint('Accepted ADRs: 1')\n"
                   "print('- ADR-0001 One gate: Use one gate.')",
}
WITH_FLAG = STUBS["comment_check.py"].replace("print('comment_check: 0 flags')",
                                              "print(%r)\n    print('comment_check: 1 flags (comment 1)')" % FLAG)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.ticket = self.write("ticket.md", "## Failure modes\n- one\n- two\n")
        self.table = self.write("table.md", "| proof | ok |\n| FM1 one | `test_x` |\n| FM2 two | waived: wording |\n")

    def write(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def run_script(self, script, *args, cwd=None):
        return subprocess.run([sys.executable, "-B", script, *args], cwd=cwd or self.tmp, capture_output=True,
                              text=True, encoding="utf-8")

    def parts(self, out):
        """{heading: body}, after checking that all four parts are there, once and in order."""
        found = re.split(r"^### (.*)\n", out, flags=re.M)[1:]
        self.assertEqual(tuple(found[::2]), PARTS)
        return {name: body.strip() for name, body in zip(found[::2], found[1::2])}


class StubCase(Case):
    def block(self, *extra, code=0, stubs=None, missing=(), args=None):
        folder = os.path.join(self.tmp, "scripts")
        shutil.rmtree(folder, ignore_errors=True)
        os.makedirs(folder)
        shutil.copy(SCRIPT, folder)
        for name, body in {**STUBS, **(stubs or {})}.items():
            if name not in missing:
                self.write(os.path.join("scripts", name), body + "\n")
        if args is None:
            args = ["--ticket", self.ticket, "--table", self.table, "--comments", "none"]
        r = self.run_script(os.path.join(folder, "brief_evidence.py"), "--base", "b1", *args, *extra)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.err = r.stderr
        return self.parts(r.stdout)

    def assert_only_failed(self, parts, name, reason):
        self.assertIn("did not run: " + reason, parts[name])
        for other in PARTS:
            if other != name:
                self.assertNotIn("did not run", parts[other])


class Block(StubCase):
    def test_all_four_parts(self):
        parts = self.block()
        self.assertEqual(parts["Test-fail check"], "Tests-Fail-Without: yes t1 base:b1\n  failing: test_x")
        self.assertIn("Failure-Modes: 2 listed, 1 tested, 1 waived, 0 missing", parts["Failure modes"])
        self.assertIn("comment_check: 0 flags", parts["Comment check"])
        self.assertIn("Deleted comments: none", parts["Comment check"])
        self.assertIn("- vendor: names the external cause", parts["Comment check"])
        self.assertEqual(parts["Accepted ADRs"], "Accepted ADRs: 1\n- ADR-0001 One gate: Use one gate.")
        self.assertNotIn("did not run", str(parts))

    def test_the_failure_mode_rows_come_with_the_line(self):
        body = self.block()["Failure modes"]
        self.assertIn("| FM1 one | `test_x` |\n| FM2 two | waived: wording |", body)
        self.assertNotIn("| proof |", body)

    def test_exit_2_says_why_and_the_other_parts_print(self):
        broken = "import sys\nprint('Blocked: it broke', file=sys.stderr)\nsys.exit(2)"
        for script, name in zip(SCRIPTS, PARTS):
            with self.subTest(script=script):
                self.assert_only_failed(self.block(stubs={script: broken}), name, "exit 2: Blocked: it broke")

    def test_timeout_says_so_and_the_other_parts_print(self):
        start = time.monotonic()
        parts = self.block("--timeout", "2", stubs={"testfail.py": "import time\ntime.sleep(60)"})
        self.assert_only_failed(parts, PARTS[0], "timed out after 2 s")
        self.assertLess(time.monotonic() - start, 20)

    def test_a_child_that_outlives_its_script_does_not_hold_the_block(self):
        child = ("import subprocess, sys\nprint('Tests-Fail-Without: yes t1 base:b1', flush=True)\n"
                 "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(12)'], cwd=sys.prefix)")
        parts = self.block("--timeout", "5", stubs={"testfail.py": child})
        self.assertEqual(parts[PARTS[0]], "Tests-Fail-Without: yes t1 base:b1")

    def test_a_missing_script_says_so_and_the_other_parts_print(self):
        for script, name in zip(SCRIPTS, PARTS):
            with self.subTest(script=script):
                self.assert_only_failed(self.block(missing=(script,)), name, "script missing")

    def test_exit_1_with_a_result_is_a_result(self):
        parts = self.block(stubs={
            "testfail.py": "import sys\nprint('Tests-Fail-Without: no t1 base:b1')\nsys.exit(1)",
            "failure_modes.py": "import sys\nprint('FM1 | med | 80 | x')\nprint('Failure-Modes: 1 listed, 0 tested, "
                                "0 waived, 1 missing')\nsys.exit(1)"})
        self.assertIn("Tests-Fail-Without: no", parts[PARTS[0]])
        self.assertIn("FM1 | med | 80 | x", parts[PARTS[1]])
        self.assertNotIn("did not run", str(parts))

    def test_exit_1_without_a_result_did_not_run(self):
        for script, name in zip(SCRIPTS, PARTS):
            with self.subTest(script=script):
                self.assert_only_failed(self.block(stubs={script: "import no_such_module"}), name,
                                        "exit 1: ModuleNotFoundError")

    def test_exit_0_without_a_result_did_not_run(self):
        self.assert_only_failed(self.block(stubs={"testfail.py": "pass"}), PARTS[0], "it printed no result")
        no_adrs = "print('ADR step: no docs/adr in this project, so no ADRs to write or check. Going on.')"
        self.assert_only_failed(self.block(stubs={"adr_step.py": no_adrs}), PARTS[3], "ADR step: no docs/adr")

    def test_no_ticket_says_so(self):
        parts = self.block(args=["--comments", "none"])
        self.assert_only_failed(parts, PARTS[1], "no --ticket and --table given")

    def test_half_a_ticket_or_an_unreadable_file_is_refused(self):
        gone = os.path.join(self.tmp, "gone.md")
        for args in (["--ticket", self.ticket], ["--table", self.table], ["--ticket", gone, "--table", self.table],
                     ["--ticket", self.ticket, "--table", gone]):
            with self.subTest(args=args):
                r = self.run_script(SCRIPT, "--base", "b1", "--comments", "none", *args)
                self.assertEqual((r.returncode, r.stdout), (2, ""))

    def test_a_flag_left_carries_its_reason_after_the_line_moved(self):
        notes = self.write("notes.txt", "kept: %s\nreason: the vendor drops the first call\n\n"
                                        "deleted: src/b.py: # add one\nreason: Tautology\n" % FLAG.replace(":12", ":3"))
        body = self.block("--comments", notes, stubs={"comment_check.py": WITH_FLAG})["Comment check"]
        self.assertIn("- %s\n  reason: the vendor drops the first call" % FLAG, body)
        self.assertIn("Deleted comments: 1\n- src/b.py: # add one\n  reason: Tautology", body)

    def test_a_flag_line_that_ends_in_a_space_matches(self):
        stubs = {"comment_check.py": WITH_FLAG.replace(FLAG, FLAG + " ")}
        for flag in (FLAG, FLAG + " "):
            with self.subTest(flag=flag):
                notes = self.write("notes.txt", "kept: %s\nreason: cut at 120 characters\n" % flag)
                self.assertIn("reason: cut at 120", self.block("--comments", notes, stubs=stubs)["Comment check"])

    def test_a_flag_with_no_reason_is_not_ready(self):
        body = self.block(code=1, stubs={"comment_check.py": WITH_FLAG})["Comment check"]
        self.assertIn("- %s\n  reason: NONE GIVEN" % FLAG, body)
        self.assertIn("not ready", self.err)

    def test_a_reason_for_another_file_does_not_count(self):
        notes = self.write("notes.txt", "kept: %s\nreason: r\n" % FLAG.replace("src/a.py", "src/z.py"))
        self.assertIn("NONE GIVEN", self.block("--comments", notes, code=1,
                                               stubs={"comment_check.py": WITH_FLAG})["Comment check"])

    def test_each_of_two_equal_flags_needs_its_own_reason(self):
        second = FLAG.replace(":12", ":88")
        stubs = {"comment_check.py": WITH_FLAG.replace("print(%r)" % FLAG, "print(%r)\n    print(%r)" % (FLAG, second))}
        one = "kept: %s\nreason: first\n" % FLAG
        body = self.block("--comments", self.write("one.txt", one), code=1, stubs=stubs)["Comment check"]
        self.assertIn("- %s\n  reason: first\n- %s\n  reason: NONE GIVEN" % (FLAG, second), body)
        two = self.write("two.txt", one + "kept: %s\nreason: second\n" % second)
        body = self.block("--comments", two, stubs=stubs)["Comment check"]
        self.assertIn("- %s\n  reason: first\n- %s\n  reason: second" % (FLAG, second), body)
        self.block("--comments", two, code=1, stubs={"comment_check.py": WITH_FLAG})

    def test_a_kept_entry_with_no_flag_is_not_ready(self):
        notes = self.write("notes.txt", "kept: %s\nreason: r\n" % FLAG)
        self.block("--comments", notes, code=1)
        self.assertIn("not ready: the kept entry for src/a.py", self.err)
        self.block("--comments", notes, missing=("comment_check.py",))

    def test_unstated_deletions_are_not_reported_as_none(self):
        body = self.block(code=1, args=["--ticket", self.ticket, "--table", self.table])["Comment check"]
        self.assertIn("Deleted comments: NOT STATED", body)
        self.assertNotIn("Deleted comments: none", body)
        self.assertIn("not ready", self.err)

    def test_deletions_print_when_the_check_did_not_run(self):
        notes = self.write("notes.txt", "deleted: src/b.py: # add one\nreason: Tautology\n")
        body = self.block("--comments", notes, missing=("comment_check.py",))["Comment check"]
        self.assertIn("did not run: script missing", body)
        self.assertIn("- src/b.py: # add one", body)

    def test_a_bad_comments_file_is_refused(self):
        for text in ("kept: %s\n" % FLAG, "reason: r\n", "deleted: x\nreason:\n", "kept: no line number\nreason: r\n",
                     "a stray line\n"):
            with self.subTest(text=text):
                r = self.run_script(SCRIPT, "--base", "b1", "--comments", self.write("notes.txt", text))
                self.assertEqual((r.returncode, r.stdout), (2, ""))
                self.assertIn("notes.txt", r.stderr)


class JiraTicket(StubCase):
    """`--jira KEY` in place of `--ticket FILE` (NFX-345). No case reaches Jira or the keychain."""
    NOT_RUN = "import sys\nprint(%r, file=sys.stderr)\nsys.exit(2)"

    def jira(self, key="NFX-1", **kwargs):
        return self.block(args=["--jira", key, "--table", self.table, "--comments", "none"], **kwargs)

    def test_the_key_goes_to_the_check_and_the_rows_come_with_its_line(self):
        for code in (0, 1):
            with self.subTest(code=code):
                stub = ("import sys\nassert sys.argv[1:] == ['check', '--jira=NFX-1', %r], sys.argv\n"
                        "print('Failure-Modes: 2 listed, 1 tested, 1 waived, 0 missing')\nsys.exit(%d)"
                        % (self.table, code))
                self.assertEqual(self.jira(stubs={"failure_modes.py": stub})["Failure modes"],
                                 "Failure-Modes: 2 listed, 1 tested, 1 waived, 0 missing\n"
                                 "| FM1 one | `test_x` |\n| FM2 two | waived: wording |")

    def test_with_ticket_or_without_table_is_refused(self):
        for key in ("NFX-1", ""):
            for args in (["--ticket", self.ticket, "--table", self.table], ["--ticket", self.ticket], []):
                with self.subTest(key=key, args=args):
                    r = self.run_script(SCRIPT, "--base", "b1", "--comments", "none", "--jira", key, *args)
                    self.assertEqual((r.returncode, r.stdout), (2, ""))
                    self.assertIn("Blocked: ", r.stderr)
                    self.assertIn("--jira", r.stderr)

    def test_a_failed_fetch_says_why_and_the_other_parts_print(self):
        cause = "Blocked: cannot reach Jira (no DNS answer; offline?)."
        self.assert_only_failed(self.jira(stubs={"failure_modes.py": self.NOT_RUN % cause}), PARTS[1],
                                "exit 2: " + cause)

    def test_a_check_that_does_not_know_jira_did_not_run(self):
        old = ("import argparse\np = argparse.ArgumentParser()\nc = p.add_subparsers().add_parser('check')\n"
               "c.add_argument('ticket')\nc.add_argument('table')\np.parse_args()\nprint('Failure-Modes: 0 listed')")
        parts = self.jira(stubs={"failure_modes.py": old})
        self.assert_only_failed(parts, PARTS[1], "exit 2: ")
        self.assertNotIn("| FM1", parts[PARTS[1]])

    def test_the_real_check_refuses_a_text_that_is_not_a_key(self):
        stubs = {}
        for name in ("failure_modes.py", "jira_ticket.py"):
            with open(os.path.join(HERE, name), encoding="utf-8") as f:
                stubs[name] = f.read()
        for key in ("nope", "", "NFX-1; echo x"):
            with self.subTest(key=key):
                self.assert_only_failed(self.jira(key, stubs=stubs), PARTS[1],
                                        "exit 2: Blocked: %r is not a Jira key" % key)
        parts = self.block(args=["--jira=--help", "--table", self.table, "--comments", "none"], stubs=stubs)
        self.assert_only_failed(parts, PARTS[1], "exit 2: Blocked: '--help' is not a Jira key")


class RealScripts(Case):
    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=self.repo, check=True,
                              capture_output=True, text=True).stdout.strip()

    def test_the_real_scripts_fill_their_parts(self):
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "docs", "adr"))
        self.git("init", "-q")
        self.write("repo/docs/adr/0001-one-gate.md", "---\nstatus: accepted\n---\n\n# One gate\n\nUse one gate.\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.write("repo/a.py", "# loops over the rows and adds them\nx = 1\n")
        r = self.run_script(SCRIPT, "--base", self.git("rev-parse", "HEAD"), "--ticket", self.ticket, "--table",
                            self.table, "--comments", "none", cwd=self.repo)
        parts = self.parts(r.stdout)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("did not run: exit 2: ", parts["Test-fail check"])
        self.assertIn("Failure-Modes: 2 listed, 1 tested, 1 waived, 0 missing", parts["Failure modes"])
        self.assertIn("- a.py:1 comment", parts["Comment check"])
        self.assertIn("NONE GIVEN", parts["Comment check"])
        self.assertIn("- ADR-0001 One gate: Use one gate.", parts["Accepted ADRs"])

    def test_the_verdict_label_is_testfails(self):
        with open(SCRIPT, encoding="utf-8") as f:
            self.assertIn('"%s:"' % testfail.LABEL, f.read())


if __name__ == "__main__":
    unittest.main()
