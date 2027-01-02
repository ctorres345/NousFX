#!/usr/bin/env python3
"""Tests for wave_switch.py (NFX-187). Run: python3 -B claude/hooks/test_wave_switch.py [-k NAME]

Each test runs the hook as a subprocess with a throwaway HOME and real git repos. `do` runs the hook and then, unless
it blocked, the command itself, the way Claude Code does.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ("wave_switch.py", "pr_create_parser.py")
STATE = (".local", "state", "nousfx", "wave-switch")


class Base(unittest.TestCase):
    hook_args = ("--allow-override",)

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.template = os.path.join(tmp.name, "repo")
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
        for args in (["init", "-q", "-b", "main", cls.template], ["-C", cls.template, "config", "user.name", "t"],
                     ["-C", cls.template, "config", "user.email", "t@example.com"]):
            subprocess.run(["git", *args], check=True, env=env)
        with open(os.path.join(cls.template, "f"), "w", encoding="utf-8") as f:
            f.write("x\n")
        for args in (["add", "f"], ["commit", "-qm", "first"]):
            subprocess.run(["git", "-C", cls.template, *args], check=True, env=env)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.home = os.path.join(self.tmp, "home")
        self.hook_dir = os.path.join(self.home, ".claude", "hooks")
        os.makedirs(self.hook_dir)
        for name in FILES:
            shutil.copy(os.path.join(HERE, name), self.hook_dir)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(HOME=self.home, USERPROFILE=self.home, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.local_toml = os.path.join(self.home, ".config", "nousfx", "local.toml")
        self.put(self.local_toml, '[branch]\nprefix = "cesar"\n')
        self.repo = self.new_repo("repo")

    def put(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def new_repo(self, name):
        repo = os.path.join(self.tmp, name)
        shutil.copytree(self.template, repo)
        return repo

    def sh(self, command, cwd=None):
        r = subprocess.run(["bash", "-c", command], cwd=cwd or self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, f"{command}: {r.stderr}")
        return r.stdout.strip()

    def hook(self, command="ls", session="s1", cwd=None, raw=None, **extra):
        """(exit code, stderr) of the hook for one Bash call."""
        payload = {"session_id": session, "cwd": cwd or self.repo, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": command}, **extra}
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(self.hook_dir, "wave_switch.py"), *self.hook_args],
                           input=json.dumps(payload) if raw is None else raw, env=self.env, cwd=self.tmp,
                           capture_output=True, encoding="utf-8")
        self.asked = json.loads(r.stdout)["hookSpecificOutput"] if r.stdout else None
        self.assertIn(r.returncode, (0, 2), r.stderr)
        self.assertEqual(r.returncode == 2, bool(r.stderr), r.stderr)
        return r.returncode, r.stderr

    def passes(self, command, **kw):
        self.assertEqual(self.hook(command, **kw), (0, ""), command)
        self.assertIsNone(self.asked, command)

    def asks(self, command, **kw):
        """The hook lets the user decide, and runs nothing itself."""
        self.assertEqual(self.hook(command, **kw), (0, ""), command)
        self.assertEqual((self.asked["hookEventName"], self.asked["permissionDecision"]), ("PreToolUse", "ask"))
        return self.asked["permissionDecisionReason"]

    def blocks(self, command, **kw):
        code, message = self.hook(command, **kw)
        self.assertEqual(code, 2, command)
        return message

    def do(self, command, **kw):
        self.passes(command, **kw)
        self.sh(command, kw.get("cwd"))

    def clear(self, session="s1"):
        self.assertEqual(self.hook(session=session, hook_event_name="SessionStart", source="clear"), (0, ""))


class Blocks(Base):
    def setUp(self):
        super().setUp()
        self.do("git switch -c cesar/NFX-1")

    def test_a_second_ticket_is_blocked_with_the_handoff_message(self):
        message = self.blocks("git switch -c cesar/NFX-2")
        self.assertIn("NFX-1", message)
        self.assertIn("NFX-2", message)
        self.assertIn("run /handoff, then start a new session with: continue from ", message)
        self.assertNotIn("NOUSFX_SAME_SESSION", message, "the block must not hand out its own override")

    def test_the_message_names_the_note_path_when_the_handoff_skill_is_there(self):
        script = os.path.join(self.home, ".agents", "skills", "handoff", "scripts", "handoff_path.py")
        self.put(script, "import sys\nprint('/notes/' + sys.argv[1].split('/')[-1] + '.md')\n")
        self.assertIn("continue from /notes/repo.md", self.blocks("git switch -c cesar/NFX-2"))
        self.put(script, "raise SystemExit(3)\n")
        self.assertIn("continue from the handoff note", self.blocks("git switch -c cesar/NFX-2"))

    def test_every_form(self):
        self.sh("git branch cesar/NFX-2")
        for command in ("git switch cesar/NFX-2", "git switch -C cesar/NFX-3", "git switch --create cesar/NFX-3 main",
                        "git switch --create=cesar/NFX-3", "git checkout cesar/NFX-2", "git checkout -q cesar/NFX-2 --",
                        "git checkout -b cesar/NFX-3 origin/main", "git checkout -B cesar/NFX-3",
                        "git checkout -t origin/cesar/NFX-3", "git switch --track origin/cesar/NFX-3",
                        "git switch --orphan cesar/NFX-3", "git -c a.b=c switch cesar/NFX-2",
                        f"git -C '{self.repo}' switch cesar/NFX-2", "git fetch -q && git switch -c cesar/NFX-3 origin/main",
                        "command git switch cesar/NFX-2", "if true; then git switch cesar/NFX-2; fi",
                        "git switch 'cesar/NFX-2' 2>&1 | tail -1", "git switch main && git switch cesar/NFX-2",
                        "git switch -qc cesar/NFX-3 main", "git switch -ccesar/NFX-3", "git checkout -qb cesar/NFX-3 origin/main",
                        "git checkout -qt origin/cesar/NFX-3", "git branch -qm cesar/NFX-3", "Git switch cesar/NFX-2"):
            with self.subTest(command=command):
                self.blocks(command)

    def test_going_through_main_does_not_help_and_a_retry_is_still_blocked(self):
        self.passes("ls")
        self.do("git switch main")
        for _ in range(2):
            self.blocks("git switch -c cesar/NFX-2")

    def test_two_tickets_in_one_command(self):
        self.do("git switch main", session="s2")
        self.blocks("git switch -c cesar/NFX-3 && git switch -c cesar/NFX-4", session="s2")
        self.passes("git switch -c cesar/NFX-4", session="s2")

    def test_another_repo_counts_too(self):
        self.passes("ls")
        self.blocks("git switch -c cesar/PAP-9", cwd=self.new_repo("other"))

    def test_powershell(self):
        self.blocks("git switch -c cesar/NFX-2", tool_name="PowerShell")


class Rename(Base):
    def renamed(self, prefix):
        self.sh(f"git switch -c {prefix}/some-slug")
        self.passes("ls")
        self.do(f"git branch -m {prefix}/NFX-1")
        self.blocks(f"git switch -c {prefix}/NFX-2")

    def test_with_a_prefix(self):
        self.renamed("cesar")

    def test_without_a_prefix(self):
        os.remove(self.local_toml)
        self.renamed("claude")

    def test_renaming_the_ticket_branch_to_another_ticket_is_a_switch(self):
        self.do("git switch -c cesar/NFX-1")
        for command in ("git branch -m cesar/NFX-2", "git branch -M cesar/NFX-1 cesar/NFX-2", "git branch --move cesar/NFX-2"):
            self.blocks(command)

    def test_renaming_a_branch_that_is_not_checked_out_is_not_one(self):
        self.do("git switch -c cesar/NFX-1")
        self.passes("git branch -m old-name cesar/NFX-2")


class Passes(Base):
    def test_moves_that_are_not_a_second_ticket(self):
        self.do("git switch -c cesar/NFX-1")
        for command in ("git switch main", "git switch cesar/NFX-1", "git checkout -b cesar/NFX-1-shots",
                        "git switch -c spike", "git checkout cesar/NFX-2 -- f", "git checkout cesar/NFX-2 f",
                        "git switch --detach cesar/NFX-2", "git switch -qd cesar/NFX-2", "git checkout origin/cesar/NFX-2", "git branch cesar/NFX-2",
                        "git switch -c ana/NFX-2", "git log cesar/NFX-2", "echo 'git switch cesar/NFX-2'",
                        "git commit -m 'then git switch cesar/NFX-2'", "cat <<'E'\ngit switch cesar/NFX-2\nE",
                        "git switch", "git branch -m", "git"):
            with self.subTest(command=command):
                self.passes(command)

    def test_a_failed_switch_leaves_no_trace(self):
        self.passes("git switch cesar/NFX-9")
        self.do("git switch -c cesar/NFX-1")

    def test_a_detached_head_and_a_folder_without_a_repo(self):
        self.sh("git switch -q --detach")
        self.passes("git switch -c cesar/NFX-1")
        self.passes("git status", cwd=self.tmp, session="s2")

    def test_a_subagent_neither_blocks_nor_counts(self):
        self.do("git switch -c cesar/NFX-1")
        self.passes("ls")
        self.passes("git switch -c cesar/NFX-2", agent_id="a1")
        self.sh("git switch -q main")
        self.sh("git switch -qc cesar/NFX-5")
        self.passes("ls", agent_id="a1", session="s2")
        self.assertEqual(len(os.listdir(os.path.join(self.home, *STATE))), 1)


class Inherited(Base):
    """The branch a checkout already had is not this session's ticket until it commits or pushes there: the fresh
    session the block asks for often opens on the last ticket's branch."""

    def setUp(self):
        super().setUp()
        self.sh("git switch -qc cesar/NFX-1")

    def test_a_new_session_can_leave_the_last_ticket(self):
        self.passes("git status")
        self.do("git switch main")
        self.do("git switch -c cesar/NFX-2")
        self.blocks("git switch -c cesar/NFX-3")

    def test_a_commit_or_push_makes_it_this_sessions_ticket(self):
        for i, command in enumerate(("git commit --allow-empty -m x", "git add f; git commit -qm x || true", "git push -u origin HEAD",
                                     f"cd '{self.repo}' && git commit -m x")):
            with self.subTest(command=command):
                self.passes(command, session=f"c{i}")
                self.blocks("git switch -c cesar/NFX-2", session=f"c{i}")

    def test_a_restored_file_is_not_a_branch(self):
        for i, restore in enumerate(("git checkout -- f", "git checkout f", "git checkout .", "rm f; git checkout f")):
            with self.subTest(restore=restore):
                self.do(f"{restore} && git commit --allow-empty -m x", session=f"r{i}")
                self.assertIn("NFX-1", self.blocks("git switch -c cesar/NFX-2", session=f"r{i}"))
        for i, move in enumerate(("git checkout main", "git checkout -b spike")):
            with self.subTest(move=move):
                self.sh("git switch -q cesar/NFX-1")
                self.do(f"{move} && git commit --allow-empty -m x", session=f"b{i}")
                self.passes("git switch -c cesar/NFX-2", session=f"b{i}")

    def test_a_commit_after_a_move_in_the_same_command_counts(self):
        for i, command in enumerate(("git switch cesar/NFX-1 && git commit --allow-empty -m x",
                                     "git switch main && git switch cesar/NFX-1 && git commit --allow-empty -m x && git switch main")):
            with self.subTest(command=command):
                self.do(command, session=f"m{i}")
                self.blocks("git switch -c cesar/NFX-2", session=f"m{i}")

    def test_a_commit_in_a_blocked_command_never_ran(self):
        self.blocks("git commit -m x && git switch -c cesar/NFX-2")
        self.passes("git switch -c cesar/NFX-2")

    def test_a_commit_in_a_declined_override_never_ran(self):
        self.asks("git commit -m x && NOUSFX_SAME_SESSION=1 git switch -c cesar/NFX-2")
        self.passes("git switch -c cesar/NFX-2")

    def test_a_push_of_something_else_does_not_count(self):
        for i, command in enumerate(("git push origin --delete cesar/NFX-1", "git push -d origin old", "git push origin :old",
                                     "git push origin main", "git push --dry-run", "git commit --dry-run")):
            with self.subTest(command=command):
                self.passes(command, session=f"n{i}")
                self.passes("git switch -c cesar/NFX-2", session=f"n{i}")
        for i, command in enumerate(("git push", "git push origin cesar/NFX-1", "git push origin +HEAD:cesar/NFX-1",
                                     'git push -u origin "$BRANCH"')):
            with self.subTest(command=command):
                self.passes(command, session=f"y{i}")
                self.blocks("git switch -c cesar/NFX-2", session=f"y{i}")

    def test_coming_back_to_it_makes_it_this_sessions_ticket(self):
        self.do("git switch main")
        self.do("git switch cesar/NFX-1")
        self.blocks("git switch -c cesar/NFX-2")

    def test_looking_into_another_checkout_does_not_count(self):
        other = self.new_repo("other")
        self.sh("git switch -qc cesar/NFX-7", other)
        self.sh("git switch -q main")
        self.passes("ls")
        self.passes(f"cd '{other}' && git log -1")
        self.passes("git log -1", cwd=other)
        self.passes("git switch -c cesar/NFX-2")

    def test_a_commit_after_cd_counts_for_the_repo_it_ran_in(self):
        other = self.new_repo("other")
        self.sh("git switch -qc cesar/NFX-7", other)
        self.passes(f"(cd '{other}' && git commit -m x); git status")
        self.assertIn("NFX-7", self.blocks("git switch -c cesar/NFX-2"))

    def test_a_cd_in_a_subshell_does_not_move_the_shell_and_popd_makes_the_folder_unknown(self):
        other = self.new_repo("other")
        for i, command in enumerate((f"cd '{other}' | cat; git commit -m x", f"cd '{other}' & git commit -m x")):
            self.passes(command, session=f"p{i}")
            self.assertIn("NFX-1", self.blocks("git switch -c cesar/NFX-2", session=f"p{i}"))
        self.passes(f"pushd '{other}' && popd && git commit -m x", session="popd")
        self.passes("git switch -c cesar/NFX-2", session="popd")

    def test_a_tag_with_the_branch_name(self):
        self.sh("git tag cesar/NFX-1")
        self.passes("git commit -m x")
        self.blocks("git switch -c cesar/NFX-2")


class Session(Base):
    def setUp(self):
        super().setUp()
        self.do("git switch -c cesar/NFX-1")
        self.blocks("git switch -c cesar/NFX-2")

    def test_another_session_starts_clean(self):
        self.passes("git switch -c cesar/NFX-2", session="s2")
        self.blocks("git switch -c cesar/NFX-2")

    def test_clear_starts_clean(self):
        self.clear("s2")
        self.blocks("git switch -c cesar/NFX-2")
        self.clear()
        self.passes("git switch -c cesar/NFX-2")

    def test_clear_without_state_is_quiet(self):
        self.clear("never seen")

    def test_state_is_private_and_old_state_goes(self):
        folder = os.path.join(self.home, *STATE)
        old, = os.listdir(folder)
        self.assertEqual(os.stat(folder).st_mode & 0o777, 0o700)
        os.utime(os.path.join(folder, old), (1, 1))
        self.passes("ls", session="s2")
        self.assertNotIn(old, os.listdir(folder))
        self.assertEqual(len(os.listdir(folder)), 1)

    def test_no_state_file_name_ends_in_a_space(self):
        """Windows drops a trailing space from a file name, so the name would not be found again."""
        folder = os.path.join(self.home, *STATE)
        names = [name for entry in os.listdir(folder) for name in os.listdir(os.path.join(folder, entry))]
        self.assertTrue(names)
        self.assertEqual([name for name in names if name != name.strip()], [])


class Override(Base):
    SWITCH = "NOUSFX_SAME_SESSION=1 git switch -c cesar/NFX-2"

    def setUp(self):
        super().setUp()
        self.do("git switch -c cesar/NFX-1")
        self.passes("ls")

    def test_the_user_is_asked_and_both_tickets_are_then_known(self):
        reason = self.asks(self.SWITCH)
        self.assertIn("NFX-1", reason)
        self.assertIn("NFX-2", reason)
        self.sh(self.SWITCH)
        self.passes("ls")
        self.do("git switch cesar/NFX-1")
        self.passes("git switch cesar/NFX-2")
        self.blocks("git switch -c cesar/NFX-3")

    def test_a_declined_override_is_asked_again(self):
        self.asks(self.SWITCH + " && git commit --allow-empty -m x")
        self.asks(self.SWITCH)
        self.blocks("git switch -c cesar/NFX-2")

    def test_two_overrides_in_one_command_name_both_new_tickets(self):
        reason = self.asks(self.SWITCH + " && NOUSFX_SAME_SESSION=1 git switch -c cesar/NFX-3")
        self.assertIn("already worked NFX-1.", reason)
        self.assertIn("start NFX-2, NFX-3 too", reason)

    def test_it_covers_only_its_own_command(self):
        self.asks("git fetch; " + self.SWITCH)
        for command in ("NOUSFX_SAME_SESSION=1 git status; git switch -c cesar/NFX-2", "NOUSFX_SAME_SESSION=0 git switch -c cesar/NFX-2",
                        "echo NOUSFX_SAME_SESSION=1; git switch -c cesar/NFX-2", self.SWITCH + " && git switch -c cesar/NFX-3"):
            with self.subTest(command=command):
                self.blocks(command)

    def test_a_move_that_needs_no_override_is_not_asked(self):
        self.passes("NOUSFX_SAME_SESSION=1 git switch cesar/NFX-1")

    def test_it_stays_blocked_when_nobody_can_answer(self):
        self.blocks(self.SWITCH, permission_mode="bypassPermissions")
        self.asks(self.SWITCH, permission_mode="auto")
        self.env["VIA_UNATTENDED"] = "1"
        self.blocks(self.SWITCH)

    def test_without_the_flag_as_in_cloud_there_is_no_override(self):
        self.hook_args = ()
        self.blocks(self.SWITCH)


class Unattended(Base):
    """NFX-367: an unattended run's block says to stay and finish, since /handoff would end the run."""

    def test_the_block_says_stay_and_finish_not_handoff(self):
        self.do("git switch -c cesar/NFX-1")
        self.env["VIA_UNATTENDED"] = "1"
        reason = self.blocks("git switch -c cesar/NFX-2")
        self.assertIn("stay on the current branch and finish NFX-1", reason)
        self.assertNotIn("/handoff", reason)

    def test_bypass_mode_keeps_the_handoff_text(self):
        self.do("git switch -c cesar/NFX-1")
        for extra in ({}, {"permission_mode": "bypassPermissions"}):
            with self.subTest(**extra):
                reason = self.blocks("git switch -c cesar/NFX-2", **extra)
                self.assertIn("/handoff", reason)
                self.assertNotIn("stay on the current branch", reason)


class SameRulesAsTheGate(unittest.TestCase):
    def test_a_ticket_branch_is_the_same_thing_in_both(self):
        modules = []
        for name in ("review-gate.py", "wave_switch.py"):
            spec = importlib.util.spec_from_file_location(name.replace("-", "_")[:-3], os.path.join(HERE, name))
            modules.append(importlib.util.module_from_spec(spec))
            spec.loader.exec_module(modules[-1])
        gate, hook = modules
        self.assertEqual(gate.BRANCH_KEY, hook.BRANCH_KEY)
        self.assertEqual(gate.PREFIX_VALID.pattern, hook.PREFIX_VALID.pattern)


class FailsOpen(Base):
    def test_broken_input(self):
        for raw in ("", "nope", "[]", "{}", '{"session_id": 5}', '{"session_id": "s1", "cwd": 3, "tool_input": {"command": "ls"}}'):
            with self.subTest(raw=raw):
                self.assertEqual(self.hook(raw=raw), (0, ""))
        self.passes(None)
        self.passes("git switch 'unclosed")

    def test_a_crash_inside_the_hook(self):
        self.do("git switch -c cesar/NFX-1")
        self.blocks("git switch -c cesar/NFX-2")
        self.put(os.path.join(self.hook_dir, "pr_create_parser.py"), "raise RuntimeError('boom')\n")
        self.passes("git switch -c cesar/NFX-2")

    def test_no_git(self):
        self.env["PATH"] = self.tmp
        self.passes("git switch -c cesar/NFX-1")

    def test_state_that_cannot_be_written(self):
        self.put(os.path.join(self.home, *STATE), "a file where the folder should be")
        self.do("git switch -c cesar/NFX-1")
        self.passes("git switch -c cesar/NFX-2")

    def test_a_broken_local_toml_means_any_prefix(self):
        self.put(self.local_toml, "[broken")
        self.do("git switch -c claude/NFX-1")
        self.blocks("git switch -c other/NFX-2")


if __name__ == "__main__":
    unittest.main()
