#!/usr/bin/env python3
"""Tests for the attest carry-over (NFX-302): a reviewed PR updated only by clean merges of its base branch attests
without a new review. Run: python3 -B claude/hooks/test_review_gate_carry.py [Carry.test_name ...]

Throwaway git repos under a temp dir; origin/main is a plain ref the tests move. Exit 0 ok, 2 refused.
"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_review_gate_check import GATE, Base  # noqa: E402


class CarryBase(Base):
    def setUp(self):
        super().setUp()
        self.sh("git", "config", "user.name", "t")
        self.sh("git", "config", "user.email", "t@t")
        self.write("f.txt", "a\nb\nc\n")
        self.commit("PR change")

    def write(self, name, text):
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as f:
            f.write(text)

    def commit(self, msg):
        self.sh("git", "add", "-A")
        self.sh("git", "commit", "-qm", msg)

    def git_out(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True,
                              text=True).stdout.strip()

    def advance_main(self, name="g.txt", text="main\n"):
        """One new commit on origin/main, made on a detached HEAD, then back to the PR branch."""
        self.sh("git", "checkout", "-q", "--detach", "origin/main")
        self.write(name, text)
        self.commit("main moves")
        self.sh("git", "update-ref", "refs/remotes/origin/main", "HEAD")
        self.sh("git", "checkout", "-q", "cesar/DEM-1")

    def merge_main(self):
        self.sh("git", "merge", "-q", "--no-edit", "origin/main")

    def attest(self, *args):
        return subprocess.run([sys.executable, "-B", GATE, "attest", *args], cwd=self.repo,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)

    def marker(self):
        with open(os.path.join(self.repo, ".git", "claude-review-ok"), encoding="utf-8") as f:
            return json.load(f)

    def head_tree(self):
        return self.git_out("rev-parse", "HEAD^{tree}")


class Carry(CarryBase):
    def test_clean_merge_of_base_carries(self):
        self.assertEqual(self.mark("--findings", "0").returncode, 0)
        reviewed = self.head_tree()
        self.advance_main()
        self.merge_main()
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "Review-Gate: " + self.head_tree())
        self.assertIn("carried", r.stderr)
        m = self.marker()
        self.assertEqual(m["tree"], self.head_tree())
        self.assertEqual(m["carried_from"], reviewed)
        self.assertEqual(m["check"]["exit"], 0)

    def assert_refused(self, why):
        before = self.marker()
        r = self.attest()
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertEqual(r.stdout, "")
        self.assertIn("cannot carry over", r.stderr)
        self.assertIn(why, r.stderr)
        self.assertEqual(self.marker(), before)  # a refused carry leaves the mark as it was

    def test_merge_with_extra_edit_refused(self):
        self.mark("--findings", "0")
        self.advance_main()
        self.sh("git", "merge", "-q", "--no-commit", "--no-ff", "origin/main")
        self.write("h.txt", "slipped in\n")
        self.commit("merge main")
        self.assert_refused("changes of its own")

    def test_conflict_resolution_refused(self):
        self.mark("--findings", "0")
        self.advance_main("f.txt", "a\nMAIN\nc\n")  # the PR changed f.txt too: x -> a b c
        r = subprocess.run(["git", "merge", "-q", "--no-edit", "origin/main"], cwd=self.repo, capture_output=True)
        self.assertNotEqual(r.returncode, 0)  # a real conflict
        self.write("f.txt", "a\nMAIN\nb\nc\n")  # resolved by hand (the PR's side alone is the reviewed tree)
        self.commit("merge main")
        self.assert_refused("conflicts")

    def test_main_edit_next_to_the_pr_change_refused(self):
        """A clean merge that changes the PR diff's context lines: the patch-id differs, so a review runs again."""
        lines = [f"{n}\n" for n in range(1, 10)]
        self.advance_main("ctx.txt", "".join(lines))
        self.merge_main()
        self.write("ctx.txt", "".join(lines[:4] + ["5 PR\n"] + lines[5:]))
        self.commit("PR edits line 5")
        self.mark("--findings", "0")
        self.advance_main("ctx.txt", "".join(lines[:2] + ["3 MAIN\n"] + lines[3:]))
        self.merge_main()  # clean: line 4 sits between the two edits
        self.assert_refused("different patch-id")

    def test_plain_commit_refused(self):
        self.mark("--findings", "0")
        self.write("f.txt", "a\nb\nc\nd\n")
        self.commit("more work")
        self.assert_refused("not a merge of the base branch")

    def test_merge_of_another_branch_refused(self):
        self.mark("--findings", "0")
        self.sh("git", "checkout", "-q", "-b", "side", "origin/main")
        self.write("s.txt", "side\n")
        self.commit("side work")
        self.sh("git", "checkout", "-q", "cesar/DEM-1")
        self.sh("git", "merge", "-q", "--no-edit", "side")
        self.assert_refused("not on refs/remotes/origin/main")

    def test_rewritten_base_refused(self):
        self.mark("--findings", "0")
        root = self.git_out("rev-list", "--max-parents=0", "HEAD")
        self.advance_main()
        self.merge_main()
        self.sh("git", "checkout", "-q", "--detach", root)  # main force-pushed: the merged commit is gone from it
        self.write("r.txt", "rewritten\n")
        self.commit("rewritten main")
        self.sh("git", "update-ref", "refs/remotes/origin/main", "HEAD")
        self.sh("git", "checkout", "-q", "cesar/DEM-1")
        self.assert_refused("not on refs/remotes/origin/main")

    def test_skip_mark_never_carries(self):
        self.mark("--skip", "docs only")
        self.advance_main()
        self.merge_main()
        self.assert_refused("a skip mark never carries")

    def test_open_findings_never_carry(self):
        self.mark("--findings", "1")
        self.advance_main()
        self.merge_main()
        self.assert_refused("not a clean review")

    def test_failing_check_refuses_and_keeps_marker(self):
        self.mark("--findings", "0")
        self.advance_main(os.path.join(".nousfx", "project.toml"), '[check]\ncommand = "exit 3"\n')
        self.merge_main()
        self.assert_refused("exited with 3")

    def test_check_runs_on_the_merged_tree(self):
        """The check sees main's new file, so it ran on the merged tree, not the reviewed one."""
        self.mark("--findings", "0")
        self.advance_main(os.path.join(".nousfx", "project.toml"), '[check]\ncommand = "test -f g.txt"\n')
        self.advance_main("g.txt", "main\n")
        self.merge_main()
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.marker()["check"]["command"], "test -f g.txt")

    def test_old_marker_without_head_carries_by_tree(self):
        self.mark("--findings", "0")
        m = self.marker()
        del m["head"]
        with open(os.path.join(self.repo, ".git", "claude-review-ok"), "w", encoding="utf-8") as f:
            json.dump(m, f)
        self.advance_main()
        self.merge_main()
        self.assertEqual(self.attest().returncode, 0)

    def test_two_merges_then_a_second_carry(self):
        self.mark("--findings", "0")
        reviewed = self.head_tree()
        self.advance_main()
        self.merge_main()
        self.advance_main("k.txt", "again\n")
        self.merge_main()
        self.assertEqual(self.attest().returncode, 0)
        self.advance_main("l.txt", "third\n")
        self.merge_main()
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)
        m = self.marker()
        self.assertEqual(m["tree"], self.head_tree())
        self.assertEqual(m["reviewed_tree"], reviewed)

    def test_dirty_tree_is_not_carried(self):
        self.mark("--findings", "0")
        self.advance_main()
        self.merge_main()
        self.write("f.txt", "uncommitted\n")
        before = self.marker()
        r = self.attest()
        self.assertEqual(r.returncode, 2)
        self.assertIn("working tree differs from HEAD", r.stderr)
        self.assertEqual(self.marker(), before)

    def test_named_base_branch(self):
        """A PR on another base: --base names it, and the default branch would refuse the merge."""
        self.mark("--findings", "0")
        self.sh("git", "update-ref", "refs/remotes/origin/release", "origin/main")
        self.sh("git", "checkout", "-q", "--detach", "origin/release")
        self.write("rel.txt", "release\n")
        self.commit("release moves")
        self.sh("git", "update-ref", "refs/remotes/origin/release", "HEAD")
        self.sh("git", "checkout", "-q", "cesar/DEM-1")
        self.sh("git", "merge", "-q", "--no-edit", "origin/release")
        self.assertEqual(self.attest().returncode, 2)
        r = self.attest("--base", "release")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_hook_never_carries(self):
        """Only `attest` carries: the PR create hook still blocks, and the marker stays."""
        self.mark("--findings", "0")
        self.advance_main()
        self.merge_main()
        before = self.marker()
        self.assertNotEqual(self.check("--cwd", self.repo, "--command", "gh pr create").returncode, 0)
        self.assertEqual(self.marker(), before)


UI_FILE = "HomeScreen.kt"  # tier.py counts a Compose screen as UI (test_review_gate_via uses the same kind)


class ViaCarry(CarryBase):
    """A UI diff: the Via pass for the reviewed tree carries with the mark; a Via skip does not."""

    def setUp(self):
        super().setUp()
        self.write(UI_FILE, "@Composable fun Home() {}\n")
        self.commit("PR UI change")

    def via_file(self, name):
        return os.path.join(self.repo, ".git", name)

    def record(self, name, **fields):
        rec = {"tree": self.head_tree(), "time": "2026-11-28T10:00:00", "run": "r", "findings_open": 0,
               "pending_human": 0, "pending_ids": [], "branch": "cesar/DEM-1", **fields}
        with open(self.via_file(name), "w", encoding="utf-8") as f:
            json.dump(rec, f)

    def test_via_pass_carries(self):
        self.mark("--findings", "0")
        self.record("via-check-ok")
        reviewed = self.head_tree()
        self.advance_main()
        self.merge_main()
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)
        new = self.head_tree()
        self.assertEqual(r.stdout.split("\n")[0], "Review-Gate: " + new)
        self.assertIn("Via-Check: " + new, r.stdout.split("\n"))
        with open(self.via_file("via-check-ok"), encoding="utf-8") as f:
            via = json.load(f)
        self.assertEqual((via["tree"], via["carried_from"]), (new, reviewed))

    def test_via_skip_does_not_carry(self):
        self.mark("--findings", "0")
        self.record("via-check-skip", reason="no device")
        self.advance_main()
        self.merge_main()
        r = self.attest()
        self.assertEqual(r.returncode, 2)
        self.assertIn("/via check", r.stderr)


if __name__ == "__main__":
    unittest.main()
