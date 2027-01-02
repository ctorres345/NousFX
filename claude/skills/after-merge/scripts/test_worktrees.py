#!/usr/bin/env python3
"""Tests for worktrees.py (NFX-365): what the sweep removes, what it keeps, and the after-merge and docs wiring."""
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "worktrees.py")
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
OLD = time.time() - 30 * 86400


def sh(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        raise AssertionError("git %s failed: %s" % (" ".join(args), r.stderr))
    return r.stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="wt-test-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", self.tmp])
        self.env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.path.join(self.tmp, "gitconfig"),
                        GIT_CONFIG_NOSYSTEM="1")
        self.env.pop("NOUSFX_GH", None)
        os.environ.update({k: self.env[k] for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                                                      "GIT_COMMITTER_EMAIL", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")})
        self.projects = os.path.join(self.tmp, "Projects")
        os.makedirs(self.projects)
        self.origin = os.path.join(self.tmp, "origin.git")
        sh(self.tmp, "init", "-q", "--bare", "-b", "main", self.origin)
        self.repo = os.path.join(self.projects, "app")
        sh(self.tmp, "clone", "-q", self.origin, self.repo)
        sh(self.repo, "checkout", "-q", "-b", "main")
        with open(os.path.join(self.repo, ".gitignore"), "w") as f:
            f.write("build/\n.env\nkeystore.properties\n")
        sh(self.repo, "add", ".")
        sh(self.repo, "commit", "-q", "-m", "init")
        sh(self.repo, "push", "-q", "-u", "origin", "main")
        sh(self.repo, "remote", "set-head", "origin", "main")

    def worktree(self, key, commit=True, push=True, old=True, build=True):
        path = os.path.join(self.projects, "app-" + key)
        sh(self.repo, "worktree", "add", "-q", path, "-b", "cesar/" + key)
        if commit:
            with open(os.path.join(path, key + ".txt"), "w") as f:
                f.write(key)
            sh(path, "add", ".")
            sh(path, "commit", "-q", "-m", key)
        if push:
            sh(path, "push", "-q", "origin", "cesar/" + key)
        if build:
            os.makedirs(os.path.join(path, "build"))
            with open(os.path.join(path, "build", "out.bin"), "wb") as f:
                f.write(b"x" * 50000)
        if old:
            self.age(path)
        return path

    def age(self, path):
        """Make everything in the worktree, and its own HEAD, index and reflog, look a month old."""
        gitdir = sh(path, "rev-parse", "--absolute-git-dir")
        paths = [os.path.join(gitdir, "HEAD"), os.path.join(gitdir, "index"), os.path.join(gitdir, "logs", "HEAD")]
        for top, dirs, files in os.walk(path):
            paths += [os.path.join(top, n) for n in dirs + files]
        for p in paths + [path]:
            if os.path.exists(p):
                os.utime(p, (OLD, OLD), follow_symlinks=False)

    def merge_to_main(self, key):
        sh(self.repo, "merge", "-q", "--no-ff", "-m", "merge " + key, "cesar/" + key)
        sh(self.repo, "push", "-q", "origin", "main")

    def run_tool(self, *args, cwd=None, env=None):
        r = subprocess.run([sys.executable, "-B", SCRIPT, *args], cwd=cwd or self.tmp, capture_output=True, text=True,
                           env=env or self.env)
        return r.returncode, r.stdout, r.stderr

    def sweep(self, *extra, **kw):
        return self.run_tool("sweep", "--root", self.projects, "--no-gh", *extra, **kw)

    def line_for(self, out, path):
        for line in out.splitlines():
            if (" %s " % path) in line:
                return line
        self.fail("no line for %s in:\n%s" % (path, out))


class TestDryRun(Base):
    def test_lists_every_worktree_with_size_and_verdict_and_removes_nothing(self):
        merged = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        self.age(merged)
        dirty = self.worktree("NFX-2")
        with open(os.path.join(dirty, "wip.txt"), "w") as f:
            f.write("wip")
        rc, out, err = self.sweep()
        self.assertEqual(rc, 0, err)
        self.assertTrue(self.line_for(out, merged).startswith("remove"))
        self.assertRegex(self.line_for(out, merged), r"\d+(\.\d)?[KMG] ")
        self.assertIn("merged into origin/main", self.line_for(out, merged))
        self.assertTrue(self.line_for(out, dirty).startswith("keep"))
        self.assertIn("1 to remove", out)
        self.assertIn("--apply", out)
        self.assertTrue(os.path.isdir(merged) and os.path.isdir(dirty))

    def test_apply_removes_only_the_remove_ones_and_keeps_the_branch(self):
        merged = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        self.age(merged)
        kept = self.worktree("NFX-2", push=False)
        rc, out, err = self.sweep("--apply")
        self.assertEqual(rc, 0, err)
        self.assertFalse(os.path.exists(merged))
        self.assertTrue(os.path.isdir(kept))
        self.assertTrue(self.line_for(out, merged).startswith("removed"))
        self.assertIn("cesar/NFX-1", sh(self.repo, "branch", "--list", "cesar/NFX-1"))

    def test_repo_flag_sweeps_one_repo(self):
        merged = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        self.age(merged)
        rc, out, err = self.run_tool("sweep", "--repo", self.repo, "--no-gh")
        self.assertEqual(rc, 0, err)
        self.assertTrue(self.line_for(out, merged).startswith("remove"))


class TestSafety(Base):
    def verdict(self, path, *extra):
        rc, out, err = self.sweep(*extra)
        self.assertEqual(rc, 0, err)
        return self.line_for(out, path)

    def test_uncommitted_change_is_kept(self):
        wt = self.worktree("NFX-1")
        with open(os.path.join(wt, "NFX-1.txt"), "a") as f:
            f.write("more")
        self.assertRegex(self.verdict(wt, "--apply"), r"^keep .*uncommitted")
        self.assertTrue(os.path.isdir(wt))

    def test_untracked_file_is_kept(self):
        wt = self.worktree("NFX-1")
        with open(os.path.join(wt, "notes.md"), "w") as f:
            f.write("x")
        self.assertRegex(self.verdict(wt, "--apply"), r"^keep .*untracked")
        self.assertTrue(os.path.isdir(wt))

    def test_unpushed_commit_is_kept_even_when_old(self):
        wt = self.worktree("NFX-1", push=False)
        self.assertRegex(self.verdict(wt, "--apply"), r"^keep .*not on any remote")
        self.assertTrue(os.path.isdir(wt))

    def test_locked_worktree_is_kept(self):
        wt = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        sh(self.repo, "worktree", "lock", wt)
        self.age(wt)
        self.assertRegex(self.verdict(wt, "--apply"), r"^keep .*locked")

    def test_current_folder_inside_is_kept(self):
        wt = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        self.age(wt)
        rc, out, err = self.sweep("--apply", cwd=wt)
        self.assertEqual(rc, 0, err)
        self.assertRegex(self.line_for(out, wt), r"^keep .*current folder")
        self.assertTrue(os.path.isdir(wt))

    def test_ignored_secret_is_kept(self):
        wt = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        with open(os.path.join(wt, "keystore.properties"), "w") as f:
            f.write("storePassword=x")
        self.age(wt)
        self.assertRegex(self.verdict(wt, "--apply"), r"^keep .*secret-like.*keystore.properties")
        self.assertTrue(os.path.isdir(wt))

    def test_pushed_unmerged_waits_for_idle_days(self):
        wt = self.worktree("NFX-1", old=False)
        self.assertRegex(self.verdict(wt), r"^keep .*not merged, idle 0 of 7 days")
        self.age(wt)
        self.assertRegex(self.verdict(wt), r"^remove .*pushed, idle 30 days")
        self.assertRegex(self.verdict(wt, "--idle-days", "40"), r"^keep .*idle 30 of 40")

    def test_new_worktree_with_no_commit_is_kept_for_a_day(self):
        wt = self.worktree("NFX-1", commit=False, push=False, old=False, build=False)
        self.assertRegex(self.verdict(wt, "--apply"), r"^keep .*active in the last day")
        self.assertTrue(os.path.isdir(wt))

    def test_links_are_not_followed(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "release.jks"), "w") as f:
            f.write("x")
        wt = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        os.symlink(outside, os.path.join(wt, "build", "shared"))
        self.age(wt)
        self.assertRegex(self.verdict(wt, "--apply"), r"^removed ")
        self.assertTrue(os.path.isfile(os.path.join(outside, "release.jks")))

    def test_main_checkout_is_never_listed(self):
        self.worktree("NFX-1")
        rc, out, err = self.sweep("--apply")
        self.assertNotIn(" %s " % self.repo, out)
        self.assertTrue(os.path.isdir(os.path.join(self.repo, ".git")))

    def secret_verdict(self, rel, content="x"):
        wt = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        path = os.path.join(wt, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(content)
        self.age(wt)
        return wt, self.verdict(wt, "--apply")

    def test_secret_inside_an_ignored_folder_is_kept(self):
        wt, line = self.secret_verdict("build/signing/release.jks")
        self.assertRegex(line, r"^keep .*secret-like.*build/signing/release.jks")
        self.assertTrue(os.path.isdir(wt))

    def test_env_variants_and_upper_case_are_secret_like(self):
        for rel in ("build/.envrc", "build/.env-local", "build/Release.JKS"):
            with self.subTest(rel=rel):
                self.setUp()
                wt, line = self.secret_verdict(rel)
                self.assertRegex(line, r"^keep .*secret-like")

    def test_a_tracked_secret_like_file_does_not_block(self):
        wt = self.worktree("NFX-1", old=False)
        with open(os.path.join(wt, ".env.example"), "w") as f:
            f.write("API_KEY=")
        sh(wt, "add", ".")
        sh(wt, "commit", "-q", "-m", "example")
        sh(wt, "push", "-q", "origin", "cesar/NFX-1")
        self.merge_to_main("NFX-1")
        self.age(wt)
        self.assertRegex(self.verdict(wt, "--apply"), r"^removed ")

    def test_fresh_build_output_keeps_a_merged_worktree(self):
        wt = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        self.age(wt)
        with open(os.path.join(wt, "build", "out.bin"), "ab") as f:
            f.write(b"still building")
        self.assertRegex(self.verdict(wt, "--apply"), r"^keep .*active in the last day")
        self.assertTrue(os.path.isdir(wt))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads any folder")
    def test_an_unreadable_folder_is_kept(self):
        wt = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        locked = os.path.join(wt, "build", "private")
        os.makedirs(locked)
        self.age(wt)
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        self.assertRegex(self.verdict(wt, "--apply"), r"^keep .*could not read")
        self.assertTrue(os.path.isdir(wt))

    def test_remove_command_refuses_unsafe_and_removes_safe(self):
        wt = self.worktree("NFX-1", push=False, old=False)
        rc, out, _ = self.run_tool("remove", "--worktree", wt, "--no-gh")
        self.assertEqual(rc, 3)
        self.assertIn("not on any remote", out)
        sh(wt, "push", "-q", "origin", "cesar/NFX-1")
        rc, out, _ = self.run_tool("remove", "--worktree", wt, "--no-gh")
        self.assertEqual(rc, 3, "pushed but unmerged and active: kept")
        self.assertIn("not merged", out)
        rc, out, err = self.run_tool("remove", "--worktree", wt, "--no-gh", "--merged-head", sh(wt, "rev-parse", "HEAD"))
        self.assertEqual(rc, 0, err + out)
        self.assertIn("merged PR's head", out)
        self.assertFalse(os.path.exists(wt))

    def test_remove_command_keeps_a_new_worktree_with_no_commit(self):
        wt = self.worktree("NFX-1", commit=False, push=False, old=False, build=False)
        rc, out, _ = self.run_tool("remove", "--worktree", wt, "--no-gh", "--merged-head", "0" * 40)
        self.assertEqual(rc, 3)
        self.assertTrue(os.path.isdir(wt))

    def test_remove_command_removes_an_old_merged_worktree(self):
        wt = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        rc, out, err = self.run_tool("remove", "--worktree", wt, "--no-gh")
        self.assertEqual(rc, 0, err + out)
        self.assertFalse(os.path.exists(wt))

    def test_remove_command_refuses_the_main_checkout_and_its_own_folder(self):
        rc, out, _ = self.run_tool("remove", "--worktree", self.repo, "--no-gh")
        self.assertEqual(rc, 3)
        wt = self.worktree("NFX-2")
        rc, out, _ = self.run_tool("remove", "--worktree", wt, "--no-gh", cwd=wt)
        self.assertEqual(rc, 3)
        self.assertIn("current folder", out)


class TestMerged(Base):
    def fake_gh(self, heads):
        path = os.path.join(self.tmp, "gh")
        with open(path, "w") as f:
            f.write("#!%s\nimport sys\nprint(%r)\n" % (sys.executable, "\n".join(heads)))
        os.chmod(path, 0o755)
        return dict(self.env, NOUSFX_GH=path)

    def squash_merged(self):
        wt = self.worktree("NFX-1")
        head = sh(wt, "rev-parse", "HEAD")
        sh(self.repo, "merge", "-q", "--squash", "cesar/NFX-1")
        sh(self.repo, "commit", "-q", "-m", "NFX-1 squash")
        sh(self.repo, "push", "-q", "origin", "main", ":cesar/NFX-1")  # after-merge deletes the remote branch
        self.age(wt)
        return wt, head

    def test_reachable_from_default_branch_is_merged(self):
        wt = self.worktree("NFX-1")
        self.merge_to_main("NFX-1")
        self.age(wt)
        rc, out, err = self.sweep()
        self.assertIn("merged into origin/main", self.line_for(out, wt))

    def test_squash_merge_counts_when_gh_shows_this_commit(self):
        wt, head = self.squash_merged()
        rc, out, err = self.run_tool("sweep", "--root", self.projects, "--apply", env=self.fake_gh([head]))
        self.assertEqual(rc, 0, err)
        self.assertRegex(self.line_for(out, wt), r"^removed .*merged PR")
        self.assertFalse(os.path.exists(wt))

    def test_squash_merge_with_fresh_build_output_is_kept(self):
        wt, head = self.squash_merged()
        with open(os.path.join(wt, "build", "eval.log"), "w") as f:
            f.write("running")
        rc, out, err = self.run_tool("sweep", "--root", self.projects, "--apply", env=self.fake_gh([head]))
        self.assertRegex(self.line_for(out, wt), r"^keep .*active in the last day")
        self.assertTrue(os.path.isdir(wt))

    def test_squash_merge_with_a_later_commit_is_kept(self):
        wt, head = self.squash_merged()
        with open(os.path.join(wt, "late.txt"), "w") as f:
            f.write("after merge")
        sh(wt, "add", ".")
        sh(wt, "commit", "-q", "-m", "late")
        self.age(wt)
        rc, out, err = self.run_tool("sweep", "--root", self.projects, "--apply", env=self.fake_gh([head]))
        self.assertRegex(self.line_for(out, wt), r"^keep .*not on any remote")
        self.assertTrue(os.path.isdir(wt))

    def test_without_gh_a_squash_merge_with_deleted_branch_is_kept(self):
        wt, _ = self.squash_merged()
        rc, out, err = self.sweep("--apply")
        self.assertRegex(self.line_for(out, wt), r"^keep .*not on any remote")

    def test_a_failing_gh_is_not_merged(self):
        wt, head = self.squash_merged()
        path = os.path.join(self.tmp, "gh")
        with open(path, "w") as f:
            f.write("#!%s\nimport sys\nprint(%r)\nsys.exit(1)\n" % (sys.executable, head))
        os.chmod(path, 0o755)
        rc, out, err = self.run_tool("sweep", "--root", self.projects, "--apply", env=dict(self.env, NOUSFX_GH=path))
        self.assertRegex(self.line_for(out, wt), r"^keep ")


class TestAppPool(Base):
    def test_desktop_app_pool_is_kept(self):
        pool = os.path.join(self.repo, ".claude", "worktrees", "happy-turing-1a2b3c")
        os.makedirs(os.path.dirname(pool))
        sh(self.repo, "worktree", "add", "-q", "--detach", pool, "main")
        self.age(pool)
        rc, out, err = self.sweep("--apply")
        self.assertEqual(rc, 0, err)
        self.assertRegex(self.line_for(out, pool), r"^keep .*desktop app pool")
        self.assertTrue(os.path.isdir(pool))


class TestPrune(Base):
    def test_apply_prunes_entries_whose_folder_is_gone(self):
        wt = self.worktree("NFX-1")
        subprocess.run(["rm", "-rf", wt], check=True)
        self.assertIn(wt, sh(self.repo, "worktree", "list"))
        rc, out, err = self.sweep()
        self.assertRegex(self.line_for(out, wt), r"^keep .*folder is gone")
        rc, out, err = self.sweep("--apply")
        self.assertEqual(rc, 0, err)
        self.assertNotIn(wt, sh(self.repo, "worktree", "list"))


class TestDocs(unittest.TestCase):
    def read(self, rel):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            return f.read()

    def test_after_merge_removes_the_ticket_worktree_then_sweeps(self):
        skill = self.read("claude/skills/after-merge/SKILL.md")
        self.assertIn("~/.agents/skills/after-merge/scripts/worktrees.py remove --worktree", skill)
        self.assertIn("--merged-head <headRefOid>", skill)
        self.assertIn("worktrees.py sweep --repo", skill)
        self.assertLess(skill.index("worktrees.py remove"), skill.index("git branch -d"),
                        "the worktree goes before the branch: git refuses to delete a branch a worktree holds")

    def test_worktrees_doc_no_longer_says_no_cleanup_is_needed(self):
        doc = self.read("docs/worktrees.md")
        self.assertNotIn("no clean-up rule is needed", doc)
        self.assertIn("worktrees.py sweep", doc)

    def test_runbook_names_the_sweep(self):
        self.assertIn("worktrees.py sweep --root", self.read("docs/RUNBOOK.md"))


if __name__ == "__main__":
    unittest.main()
