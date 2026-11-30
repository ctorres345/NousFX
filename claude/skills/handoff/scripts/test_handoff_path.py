#!/usr/bin/env python3
"""Tests for handoff_path.py (NFX-319). Run: python3 -B claude/skills/handoff/scripts/test_handoff_path.py

The handoff note lives at <home>/.local/state/nousfx/handoffs/<key>.md for Claude and agy alike.
"""
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import handoff_path  # noqa: E402

ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
ENV.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, env=ENV).stdout.strip()


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.repo = os.path.join(self.tmp, "My.Repo_1")
        os.makedirs(os.path.join(self.repo, "sub"))
        sh(self.repo, "git", "init", "-q", "-b", "main")
        sh(self.repo, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
        self.tree = os.path.join(self.repo, ".claude", "worktrees", "w")
        sh(self.repo, "git", "-c", "user.name=t", "-c", "user.email=t@t", "worktree", "add", "-q", "-b", "w", self.tree)
        os.makedirs(os.path.join(self.tree, "sub"))
        self.link = os.path.join(self.tmp, "link")
        os.symlink(self.repo, self.link)


class Key(Fixture):
    def test_same_key_from_real_symlinked_subfolder_and_worktree(self):
        want = handoff_path.slug(self.repo)
        self.assertEqual(want, re.sub(r"[^A-Za-z0-9]", "-", self.repo))  # Claude Code's project folder name
        for where in (self.repo, self.link, os.path.join(self.repo, "sub"), self.tree, os.path.join(self.tree, "sub")):
            self.assertEqual(handoff_path.key(where), want, where)

    def test_note_path_is_under_the_state_folder(self):
        got = handoff_path.note_path(self.tree, self.home)
        self.assertEqual(got, os.path.join(self.home, ".local", "state", "nousfx", "handoffs",
                                           handoff_path.slug(self.repo) + ".md"))

    def test_legacy_path_is_beside_the_claude_memory_folder(self):
        got = handoff_path.legacy_path(self.link, self.home)
        self.assertEqual(got, os.path.join(self.home, ".claude", "projects", handoff_path.slug(self.repo), "handoff.md"))

    def test_main_checkout_of_a_non_git_folder_is_itself(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.assertEqual(handoff_path.main_checkout(plain), plain)

    def test_a_long_key_is_capped_with_a_hash_and_stays_unique(self):
        a = "-" + "a" * 300
        b = "-" + "a" * 299 + "b"
        na, nb = handoff_path.file_name(a), handoff_path.file_name(b)
        self.assertLessEqual(len(na.encode()), 200)
        self.assertNotEqual(na, nb)
        self.assertEqual(handoff_path.file_name("-short"), "-short.md")

    def test_a_hooks_git_dir_does_not_change_the_key(self):
        other = os.path.join(self.tmp, "Other")
        os.makedirs(other)
        sh(other, "git", "init", "-q", "-b", "main")
        os.environ["GIT_DIR"] = os.path.join(other, ".git")
        self.addCleanup(os.environ.pop, "GIT_DIR", None)
        self.assertEqual(handoff_path.key(self.repo), handoff_path.slug(self.repo))

    def test_colliding_slugs_share_a_name(self):
        one, two = os.path.join(self.tmp, "a.b"), os.path.join(self.tmp, "a-b")
        self.assertEqual(handoff_path.slug(one), handoff_path.slug(two))  # lossy, as Claude's own key is; the Repo: line tells them apart


class Prepare(Fixture):
    def mode(self, path):
        return stat.S_IMODE(os.stat(path).st_mode)

    def test_prepare_makes_a_private_folder_and_never_creates_the_note(self):
        path = handoff_path.prepare(self.repo, self.home)
        self.assertEqual(path, handoff_path.note_path(self.repo, self.home))
        self.assertEqual(self.mode(os.path.dirname(path)), 0o700)
        self.assertFalse(os.path.lexists(path))

    def test_prepare_with_a_file_in_the_way_is_refused_not_a_traceback(self):
        path = handoff_path.note_path(self.repo, self.home)
        os.makedirs(os.path.dirname(os.path.dirname(path)))
        open(os.path.dirname(path), "w").close()
        with self.assertRaises(handoff_path.Refused):
            handoff_path.prepare(self.repo, self.home)

    def test_prepare_tightens_wider_modes_and_keeps_content(self):
        path = handoff_path.note_path(self.repo, self.home)
        os.makedirs(os.path.dirname(path), mode=0o755)
        with open(path, "w") as f:
            f.write("keep me\n")
        os.chmod(os.path.dirname(path), 0o755)
        os.chmod(path, 0o644)
        handoff_path.prepare(self.repo, self.home)
        self.assertEqual(self.mode(os.path.dirname(path)), 0o700)
        self.assertEqual(self.mode(path), 0o600)
        with open(path) as f:
            self.assertEqual(f.read(), "keep me\n")

    def test_prepare_refuses_a_directory_at_the_note_path(self):
        path = handoff_path.note_path(self.repo, self.home)
        os.makedirs(path)
        with self.assertRaises(handoff_path.Refused):
            handoff_path.prepare(self.repo, self.home)

    def test_prepare_refuses_a_symlinked_folder_or_file(self):
        path = handoff_path.note_path(self.repo, self.home)
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        os.makedirs(os.path.dirname(os.path.dirname(path)))
        os.symlink(elsewhere, os.path.dirname(path))
        with self.assertRaises(handoff_path.Refused):
            handoff_path.prepare(self.repo, self.home)
        os.unlink(os.path.dirname(path))
        os.makedirs(os.path.dirname(path))
        target = os.path.join(elsewhere, "t.md")
        open(target, "w").close()
        os.symlink(target, path)
        with self.assertRaises(handoff_path.Refused):
            handoff_path.prepare(self.repo, self.home)
        self.assertEqual(os.listdir(elsewhere), ["t.md"])

    def test_a_symlinked_state_parent_is_allowed(self):
        real = os.path.join(self.tmp, "real-local")
        os.makedirs(real)
        os.symlink(real, os.path.join(self.home, ".local"))
        path = handoff_path.prepare(self.repo, self.home)
        self.assertTrue(os.path.isdir(os.path.dirname(path)))

    def test_mode_problems_lists_wide_modes(self):
        path = handoff_path.prepare(self.repo, self.home)
        open(path, "w").close()
        os.chmod(path, 0o600)
        self.assertEqual(handoff_path.mode_problems(path), [])
        os.chmod(path, 0o644)
        self.assertEqual(len(handoff_path.mode_problems(path)), 1)


class Cli(Fixture):
    def run_cli(self, *args, cwd=None):
        return subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, "handoff_path.py"), *args], cwd=cwd or self.repo,
                              capture_output=True, text=True, env={**ENV, "HOME": self.home})

    def test_prints_the_note_path_from_any_checkout(self):
        want = handoff_path.note_path(self.repo, self.home) + "\n"
        for cwd in (self.repo, self.link, self.tree):
            r = self.run_cli(cwd=cwd)
            self.assertEqual((r.returncode, r.stdout), (0, want), cwd)

    def test_legacy_and_prepare_flags(self):
        self.assertEqual(self.run_cli("--legacy").stdout, handoff_path.legacy_path(self.repo, self.home) + "\n")
        r = self.run_cli("--prepare")
        self.assertEqual(r.stdout, handoff_path.note_path(self.repo, self.home) + "\n")
        self.assertTrue(os.path.isdir(os.path.dirname(r.stdout.strip())))

    def test_prepare_refusal_exits_3_and_names_why(self):
        path = handoff_path.note_path(self.repo, self.home)
        os.makedirs(os.path.dirname(os.path.dirname(path)))
        os.symlink(self.tmp, os.path.dirname(path))
        r = self.run_cli("--prepare")
        self.assertEqual(r.returncode, 3)
        self.assertIn("link", r.stderr)


if __name__ == "__main__":
    unittest.main()
