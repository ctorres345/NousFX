#!/usr/bin/env python3
"""Tests for the attest carry-over (NFX-302): a reviewed PR updated only by clean merges of its base branch attests
without a new review. CiCarry covers CI's recheck of the carried line against the PR's real base (NFX-324).
Run: python3 -B claude/hooks/test_review_gate_carry.py [Carry.test_name ...]

Throwaway git repos under a temp dir; origin/main is a plain ref the tests move. Exit 0 ok, 2 refused.
"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_review_gate_check import GATE, Base  # noqa: E402
from test_review_gate_via import UI_FILE  # noqa: E402


class CarryBase(Base):
    def setUp(self):
        super().setUp()
        self.sh("git", "config", "user.name", "t")
        self.sh("git", "config", "user.email", "t@t")
        self.write("f.txt", "a\nb\nc\n")
        self.commit("PR change")

    def write(self, name, text):
        path = os.path.join(self.repo, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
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

    def force_push_main(self, onto, name="r.txt"):
        """origin/main rewritten: one new commit on top of onto, dropping whatever main had after it."""
        self.sh("git", "checkout", "-q", "--detach", onto)
        self.write(name, "rewritten\n")
        self.commit("rewritten main")
        self.sh("git", "update-ref", "refs/remotes/origin/main", "HEAD")
        self.sh("git", "checkout", "-q", "cesar/DEM-1")

    def attest(self, *args, env=None):
        return subprocess.run([sys.executable, "-B", GATE, "attest", *args], cwd=self.repo, env=env,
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
        reviewed_commit = self.git_out("rev-parse", "HEAD^")
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip().splitlines(), [
            "Review-Gate: " + self.head_tree(),
            f"Review-Carried: {self.head_tree()} reviewed: {reviewed_commit}"])
        self.assertIn("carried", r.stderr)
        m = self.marker()
        self.assertEqual(m["tree"], self.head_tree())
        self.assertEqual(m["carried_from"], reviewed)
        self.assertEqual(m["check"]["exit"], 0)

    def assert_refused(self, why, env=None):
        before = self.marker()
        r = self.attest(env=env)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertEqual(r.stdout, "")
        self.assertIn("cannot carry over", r.stderr)
        self.assertIn(why, r.stderr)
        self.assertEqual(self.marker(), before, "a refused carry must leave the mark as it was")

    def test_merge_with_extra_edit_refused(self):
        self.mark("--findings", "0")
        self.advance_main()
        self.sh("git", "merge", "-q", "--no-commit", "--no-ff", "origin/main")
        self.write("h.txt", "slipped in\n")
        self.commit("merge main")
        self.assert_refused("changes of its own")

    def test_conflict_resolution_refused(self):
        self.mark("--findings", "0")
        self.advance_main("f.txt", "a\nMAIN\nc\n")
        r = subprocess.run(["git", "merge", "-q", "--no-edit", "origin/main"], cwd=self.repo, capture_output=True)
        self.assertNotEqual(r.returncode, 0, "expected a merge conflict on f.txt")
        hand_resolved_mix = "a\nMAIN\nb\nc\n"
        self.write("f.txt", hand_resolved_mix)
        self.commit("merge main")
        self.assert_refused("conflicts")

    def merge_main_edit_next_to_the_pr_change(self):
        lines = [f"{n}\n" for n in range(1, 10)]
        self.advance_main("ctx.txt", "".join(lines))
        self.merge_main()
        self.write("ctx.txt", "".join(lines[:4] + ["5 PR\n"] + lines[5:]))
        self.commit("PR edits line 5")
        self.mark("--findings", "0")
        self.advance_main("ctx.txt", "".join(lines[:2] + ["3 MAIN\n"] + lines[3:]))
        self.merge_main()

    def test_main_edit_next_to_the_pr_change_refused(self):
        """A clean merge that changes the PR diff's context lines: the PR diff differs, so a review runs again."""
        self.merge_main_edit_next_to_the_pr_change()
        self.assert_refused("PR diff changed")

    def test_user_diff_config_does_not_weaken_the_diff_compare(self):
        for key, value in (("diff.context", "0"), ("diff.interHunkContext", "9"), ("diff.noprefix", "true")):
            self.sh("git", "config", key, value)
        self.merge_main_edit_next_to_the_pr_change()
        self.assert_refused("PR diff changed")

    def test_git_diff_opts_does_not_weaken_the_diff_compare(self):
        self.merge_main_edit_next_to_the_pr_change()
        self.assert_refused("PR diff changed", env={**os.environ, "GIT_DIFF_OPTS": "-u0"})

    def test_suppress_blank_empty_does_not_hide_a_later_hunk(self):
        """With diff.suppressBlankEmpty, a blank context line makes `git patch-id` drop the rest of the file."""
        self.sh("git", "config", "diff.suppressBlankEmpty", "true")
        lines = ["\n" if n == 9 else f"{n}\n" for n in range(1, 51)]
        self.advance_main("zz.txt", "".join(lines))
        self.merge_main()
        lines[10], lines[40] = "11 PR\n", "41 PR\n"
        self.write("zz.txt", "".join(lines))
        self.commit("PR edits lines 11 and 41")
        self.mark("--findings", "0")
        lines[10], lines[40], lines[38] = "11\n", "41\n", "39 MAIN\n"
        self.advance_main("zz.txt", "".join(lines))
        self.merge_main()
        self.assert_refused("PR diff changed")

    def test_file_renamed_by_main_after_a_binary_is_refused(self):
        """`git patch-id` left the path of a mode-only change out of the id when a binary patch came before it."""
        self.write("n.bin", "\0old\n")
        self.advance_main("run.sh", "echo 1\necho 2\necho 3\n")
        self.merge_main()
        self.write("n.bin", "\0new\n")
        os.chmod(os.path.join(self.repo, "run.sh"), 0o755)
        self.commit("PR edits a binary and makes run.sh executable")
        self.mark("--findings", "0")
        self.sh("git", "checkout", "-q", "--detach", "origin/main")
        self.sh("git", "mv", "run.sh", "other.sh")
        self.commit("main renames run.sh")
        self.sh("git", "update-ref", "refs/remotes/origin/main", "HEAD")
        self.sh("git", "checkout", "-q", "cesar/DEM-1")
        self.merge_main()
        self.assert_refused("PR diff changed")

    def test_main_edit_after_a_nul_next_to_the_pr_change_refused(self):
        """Git diffs a file as text when its first NUL is past byte 8000; `git patch-id` stopped reading at the NUL."""
        lines = ["x" * 100 + "\n"] * 100 + ["1\n", "2\n", "3\0A\n", "4\n", "5\n", "6\n", "7\n", "8\n"]
        self.advance_main("ctx.txt", "".join(lines))
        self.merge_main()
        self.write("ctx.txt", "".join(lines).replace("5\n6", "5 PR\n6"))
        self.commit("PR edits line 5")
        self.mark("--findings", "0")
        self.advance_main("ctx.txt", "".join(lines).replace("3\0A", "3\0B"))
        self.merge_main()
        self.assert_refused("PR diff changed")

    def test_clean_merge_with_every_kind_of_change_carries(self):
        self.advance_main("k.txt", "1\n2\n3\n4\n5\n6\n7\n8\n9\n")
        self.merge_main()
        self.write("n.bin", "\0new\n")
        self.write("empty", "")
        self.write("k.txt", "1\n2\n3\n4\n5\n6\n7\n8\n9 PR\n")
        os.symlink("k.txt", os.path.join(self.repo, "link"))
        os.chmod(os.path.join(self.repo, "f.txt"), 0o755)
        self.commit("PR adds a binary, an empty file and a symlink, edits text and changes a mode")
        self.mark("--findings", "0")
        self.advance_main("k.txt", "0\n1\n2\n3\n4\n5\n6\n7\n8\n9\n")
        self.merge_main()
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_submodule_log_config_does_not_hide_later_files(self):
        """With diff.submodule=log, `git patch-id` stops at the gitlink and prints a second id for z.txt."""
        self.sh("git", "config", "diff.submodule", "log")
        lines = [f"{n}\n" for n in range(1, 10)]
        self.advance_main("z.txt", "".join(lines))
        self.merge_main()
        self.write("g.py", "x = 1\n")
        self.write("z.txt", "".join(lines[:4] + ["5 PR\n"] + lines[5:]))
        self.sh("git", "add", "-A")
        self.sh("git", "update-index", "--add", "--cacheinfo", "160000," + self.git_out("rev-parse", "HEAD") + ",m")
        self.sh("git", "commit", "-qm", "PR adds a gitlink")
        os.makedirs(os.path.join(self.repo, "m"), exist_ok=True)
        self.mark("--findings", "0")
        self.advance_main("z.txt", "".join(lines[:2] + ["3 MAIN\n"] + lines[3:]))
        self.merge_main()
        self.assert_refused("PR diff changed")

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
        self.force_push_main(root)
        self.assert_refused("not on refs/remotes/origin/main")

    def test_base_rewritten_under_the_pr_refused(self):
        """Main drops a commit the PR was built on, then the PR merges the new main: the diff against main now
        shows that commit, which the review never covered."""
        root = self.git_out("rev-list", "--max-parents=0", "HEAD")
        self.advance_main("d.txt", "D\n")
        self.sh("git", "rebase", "-q", "origin/main")
        self.mark("--findings", "0")
        self.force_push_main(root, "n.txt")
        self.merge_main()
        self.assert_refused("rewritten under the PR")

    def test_mark_without_a_base_refused(self):
        self.mark("--findings", "0")
        m = self.marker()
        del m["base"], m["base_mb"]
        with open(os.path.join(self.repo, ".git", "claude-review-ok"), "w", encoding="utf-8") as f:
            json.dump(m, f)
        self.advance_main()
        self.merge_main()
        self.assert_refused("records no base branch")

    def test_stale_local_base_refused(self):
        self.mark("--findings", "0")
        old = self.git_out("rev-parse", "origin/main")
        self.advance_main()
        self.merge_main()
        self.sh("git", "update-ref", "refs/remotes/origin/main", old)
        self.assert_refused("`git fetch` first")

    def test_shallow_history_refused(self):
        self.mark("--findings", "0")
        self.advance_main()
        self.merge_main()
        with open(os.path.join(self.repo, ".git", "shallow"), "w", encoding="utf-8") as f:
            f.write(self.git_out("rev-parse", "HEAD") + "\n")
        self.assert_refused("not a merge of the base branch")

    def test_git_without_merge_tree_write_tree_refused(self):
        """Git before 2.38 rejects `merge-tree --write-tree`: no carry, and no crash."""
        bin_dir = os.path.join(self.tmp, "oldgit")
        os.makedirs(bin_dir)
        real = subprocess.run(["sh", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
        with open(os.path.join(bin_dir, "git"), "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nif [ "$1" = merge-tree ]; then echo "usage: git merge-tree" >&2; exit 129; fi\n'
                    f'exec {real} "$@"\n')
        os.chmod(os.path.join(bin_dir, "git"), 0o755)
        self.mark("--findings", "0")
        self.advance_main()
        self.merge_main()
        self.assert_refused("git 2.38 or newer", env={**os.environ, "PATH": bin_dir + os.pathsep + os.environ["PATH"]})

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

    def test_check_that_writes_a_mark_then_fails_leaves_the_old_mark(self):
        """The check command is branch code: a mark it writes for itself must not survive its failure."""
        self.mark("--findings", "0")
        self.advance_main(os.path.join(".nousfx", "project.toml"),
                          '[check]\ncommand = "echo forged > .git/claude-review-ok; exit 3"\n')
        self.merge_main()
        self.assert_refused("exited with 3")

    def merge_forging_check(self, extra, code):
        """main's check command forges a Tier 0 mark for HEAD's tree, then runs extra and exits with code."""
        forged = {**self.marker(), "tier": 0, "tier_reasons": "forged"}
        self.write("forge.py", "import json, os, subprocess, sys\n"
                   f"m = json.loads({json.dumps(forged)!r})\n"
                   "m['tree'] = subprocess.check_output(['git', 'rev-parse', 'HEAD^{tree}'], text=True).strip()\n"
                   "json.dump(m, open('.git/claude-review-ok', 'w'))\n"
                   f"{extra}\nsys.exit({code})\n")
        self.advance_main(os.path.join(".nousfx", "project.toml"),
                          f'[check]\ncommand = "{sys.executable} -B forge.py"\n')
        self.merge_main()

    def assert_never_attests(self):
        for attempt in ("first", "second"):
            r = self.attest()
            self.assertEqual((r.returncode, r.stdout), (2, ""), attempt)

    def test_forged_mark_with_a_blocked_restore_never_attests(self):
        self.mark("--findings", "0", "--tier", "3")
        self.merge_forging_check("os.makedirs('.git/claude-review-ok.tmp', exist_ok=True)", 3)
        before = self.marker()
        self.assert_never_attests()
        self.assertEqual(self.marker(), before, "the old mark must be back")

    def test_forged_mark_with_a_passing_check_and_a_blocked_write_never_attests(self):
        self.mark("--findings", "0", "--tier", "3")
        self.merge_forging_check("os.makedirs('.git/claude-review-ok.tmp', exist_ok=True)", 0)
        before = self.marker()
        self.assert_never_attests()
        self.assertEqual(self.marker(), before, "the old mark must be back")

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
        """A PR on another base: `--mark --base` records it, and the carry checks merges against it."""
        self.sh("git", "update-ref", "refs/remotes/origin/release", "origin/main")
        self.assertEqual(self.mark("--findings", "0", "--base", "release").returncode, 0)
        self.sh("git", "checkout", "-q", "--detach", "origin/release")
        self.write("rel.txt", "release\n")
        self.commit("release moves")
        self.sh("git", "update-ref", "refs/remotes/origin/release", "HEAD")
        self.sh("git", "checkout", "-q", "cesar/DEM-1")
        self.sh("git", "merge", "-q", "--no-edit", "origin/release")
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("origin/release", r.stderr)

    def test_merge_of_a_branch_other_than_the_marked_base_refused(self):
        """The base is fixed at review time: a merged branch is never trusted just for being on origin."""
        self.mark("--findings", "0")
        self.sh("git", "checkout", "-q", "--detach", "origin/main")
        self.write("evil.txt", "unreviewed\n")
        self.commit("other work")
        self.sh("git", "update-ref", "refs/remotes/origin/evil", "HEAD")
        self.sh("git", "checkout", "-q", "cesar/DEM-1")
        self.sh("git", "merge", "-q", "--no-edit", "origin/evil")
        self.assert_refused("not on refs/remotes/origin/main")
        self.assertEqual(self.attest("--base", "evil").returncode, 2)

    def test_mark_with_its_own_branch_as_base_records_nothing(self):
        """Head and base confused: the pushed branch as its own base would let later pushes ride along."""
        self.sh("git", "update-ref", "refs/remotes/origin/cesar/DEM-1", "HEAD")
        for name in ("cesar/DEM-1", "CESAR/dem-1"):
            r = self.mark("--findings", "0", "--base", name)
            self.assertEqual(r.returncode, 2, name)
            self.assertIn("--base", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "claude-review-ok")))

    def test_mark_with_base_equals_form_records_nothing(self):
        self.sh("git", "update-ref", "refs/remotes/origin/release", "origin/main")
        r = self.mark("--findings", "0", "--base=release")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--base BRANCH", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "claude-review-ok")))

    def test_mark_names_the_recorded_base(self):
        self.assertIn("refs/remotes/origin/main", self.mark("--findings", "0").stdout)

    def test_mark_with_an_unknown_base_records_nothing(self):
        r = self.mark("--findings", "0", "--base", "nope")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--base", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "claude-review-ok")))

    def test_hook_never_carries(self):
        """Only `attest` carries: the PR create hook still blocks, and the marker stays."""
        self.mark("--findings", "0")
        self.advance_main()
        self.merge_main()
        before = self.marker()
        self.assertNotEqual(self.check("--cwd", self.repo, "--command", "gh pr create").returncode, 0)
        self.assertEqual(self.marker(), before)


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

    def test_failed_via_write_can_be_retried(self):
        self.mark("--findings", "0")
        self.record("via-check-ok")
        self.advance_main()
        self.merge_main()
        before = self.marker()
        os.mkdir(self.via_file("via-check-ok.tmp"))
        self.assertEqual(self.attest().returncode, 2)
        self.assertEqual(self.marker(), before)
        os.rmdir(self.via_file("via-check-ok.tmp"))
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Via-Check: " + self.head_tree(), r.stdout)

    def test_via_skip_does_not_carry(self):
        self.mark("--findings", "0")
        self.record("via-check-skip", reason="no device")
        self.advance_main()
        self.merge_main()
        r = self.attest()
        self.assertEqual(r.returncode, 2)
        self.assertIn("/via check", r.stderr)


WORKFLOW = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(GATE))), ".github", "workflows",
                        "review-gate.yml")


class CiCarry(CarryBase):
    """NFX-324: `verify-carry` rechecks a `Review-Carried:` line in CI against the PR's current base."""

    def verify(self, body, base="refs/remotes/origin/main", tree=None):
        path = os.path.join(self.tmp, "pr-body.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("## Summary\n\n" + body + "\n")
        return subprocess.run([sys.executable, "-B", GATE, "verify-carry", "--tree", tree or self.head_tree(),
                               "--base", base, "--text-file", path], cwd=self.repo, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)

    def carried_body(self):
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Review-Carried: " + self.head_tree(), r.stdout)
        return r.stdout

    def assert_passes(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip().splitlines()[-1], "Carry check passed.")

    def assert_fails(self, r, why):
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertNotIn("Carry check passed.", r.stdout)
        self.assertIn(why, r.stderr)

    def test_base_merges_pass(self):
        self.mark("--findings", "0")
        self.advance_main()
        self.merge_main()
        r = self.verify(self.carried_body())
        self.assert_passes(r)
        self.assertIn("1 merge(s) since, all from refs/remotes/origin/main", r.stdout)

    def test_other_branch_merge_fails(self):
        self.sh("git", "checkout", "-q", "--detach", "origin/main")
        self.write("evil.txt", "unreviewed\n")
        self.commit("other work")
        self.sh("git", "update-ref", "refs/remotes/origin/release", "HEAD")
        self.sh("git", "checkout", "-q", "cesar/DEM-1")
        self.assertEqual(self.mark("--findings", "0", "--base", "release").returncode, 0)
        self.sh("git", "merge", "-q", "--no-edit", "origin/release")
        body = self.carried_body()
        self.assert_fails(self.verify(body), "not on refs/remotes/origin/main, the PR's base")
        self.assert_passes(self.verify(body, base="refs/remotes/origin/release"))

    def test_uncarried_line_unchanged(self):
        self.mark("--findings", "0")
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Review-Carried", r.stdout)
        v = self.verify(r.stdout)
        self.assert_passes(v)
        self.assertIn("No Review-Carried line", v.stdout)

    def test_missing_reviewed_commit_fails_naming_fetch_depth(self):
        r = self.verify(f"Review-Gate: {self.head_tree()}\nReview-Carried: {self.head_tree()} reviewed: {'b' * 40}")
        self.assert_fails(r, "fetch-depth: 0")

    def test_shallow_clone_fails_naming_fetch_depth(self):
        self.mark("--findings", "0")
        self.advance_main()
        self.merge_main()
        body = self.carried_body()
        clone = os.path.join(self.tmp, "shallow")
        self.sh("git", "branch", "main", "origin/main")
        subprocess.run(["git", "clone", "-q", "--depth", "1", "--no-single-branch", "-b", "cesar/DEM-1",
                        "file://" + self.repo, clone], check=True, capture_output=True)
        self.repo, repo = clone, self.repo
        try:
            r = self.verify(body, tree=self.git_out("rev-parse", "HEAD^{tree}"))
            self.assert_fails(r, "fetch-depth: 0")
            self.assertIn("the reviewed commit", r.stderr)
        finally:
            self.repo = repo

    def test_missing_base_fails(self):
        self.mark("--findings", "0")
        self.advance_main()
        self.merge_main()
        self.assert_fails(self.verify(self.carried_body(), base="refs/remotes/origin/gone"), "is not in this clone")

    def test_own_commit_after_the_reviewed_one_fails(self):
        reviewed = self.git_out("rev-parse", "HEAD")
        self.write("f.txt", "a\nb\nc\nd\n")
        self.commit("more work")
        self.assert_fails(self.verify(f"Review-Carried: {self.head_tree()} reviewed: {reviewed}"), "is not a merge")

    def test_reviewed_commit_off_the_first_parent_line_fails(self):
        self.sh("git", "checkout", "-q", "--detach", "origin/main")
        self.write("x.txt", "elsewhere\n")
        self.commit("elsewhere")
        stray = self.git_out("rev-parse", "HEAD")
        self.sh("git", "checkout", "-q", "cesar/DEM-1")
        self.assert_fails(self.verify(f"Review-Carried: {self.head_tree()} reviewed: {stray}"), "is not a merge")

    def test_stale_line_for_an_older_tree_is_ignored(self):
        self.mark("--findings", "0")
        self.advance_main()
        self.merge_main()
        old = self.carried_body()
        self.write("f.txt", "a\nb\nc\nd\n")
        self.commit("more work")
        self.mark("--findings", "0")
        new = self.attest()
        self.assertNotIn("Review-Carried", new.stdout)
        r = self.verify(old + new.stdout)
        self.assert_passes(r)
        self.assertIn("No Review-Carried line", r.stdout)

    def test_unreadable_line_fails(self):
        self.assert_fails(self.verify(f"Review-Carried: {self.head_tree()}"), "cannot read")

    def test_two_carries_keep_the_first_reviewed_commit(self):
        self.mark("--findings", "0")
        first = self.git_out("rev-parse", "HEAD")
        self.advance_main()
        self.merge_main()
        self.carried_body()
        self.advance_main("k.txt", "again\n")
        self.merge_main()
        body = self.carried_body()
        self.assertIn(f"reviewed: {first}", body)
        self.assertEqual(self.marker()["reviewed_head"], first)
        r = self.verify(body)
        self.assert_passes(r)
        self.assertIn("2 merge(s) since", r.stdout)

    def test_mark_carried_before_nfx324_prints_no_line(self):
        self.mark("--findings", "0")
        self.advance_main()
        self.merge_main()
        self.carried_body()
        path = os.path.join(self.repo, ".git", "claude-review-ok")
        m = self.marker()
        del m["reviewed_head"]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(m, f)
        r = self.attest()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Review-Carried", r.stdout)
        self.assertIn("records no reviewed commit", r.stderr)

    def test_workflow_runs_verify_carry_before_the_pr_code(self):
        with open(WORKFLOW, encoding="utf-8") as f:
            text = f.read()
        self.assertIn('verify-carry --tree "$tree" --base "refs/remotes/origin/$BASE_REF"', text)
        self.assertIn('[ "$carry_last" = "Carry check passed." ]', text)
        self.assertLess(text.index("verify-carry --tree"), text.index("run-check --ref"))
        self.assertIn("fetch-depth: 0", text)


if __name__ == "__main__":
    unittest.main()
