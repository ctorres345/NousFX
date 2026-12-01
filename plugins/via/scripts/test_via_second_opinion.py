#!/usr/bin/env python3
"""Tests for via_second_opinion.py. Run: python3 -B plugins/via/scripts/test_via_second_opinion.py

The wrapper's contract: exit 0 means Argon ran and its answer is on stdout, exit 10 means "fall back to a
fresh-context reviewer", exit 1 means the input was invalid and nothing was sent.
Each test runs the script as a subprocess on a throwaway git project, with a throwaway HOME, a config
file and a stub `gemini-api`. PATH holds only the system folders, so a real gemini-api is never found.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import nousfx_testhome as th

sys.dont_write_bytecode = True

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "via_second_opinion.py")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
KEY = "acme/app"
BRIEF = r"""Home, it's "dark" at C:\app; $(touch "$HOME/hit") `touch "$HOME/hit"` & 20%"""
FAKE_KEY = "AQ.FAKEKEYFAKEKEYFAKEKEYFAKEKEY99"
STUB = """#!/bin/sh
printf '%s\\n' "$*" > "$HOME/args.log"
pwd > "$HOME/cwd.log"
ls -A | wc -l | tr -d ' ' > "$HOME/cwd-files.log"
[ -f "$HOME/fail" ] && exit 3
echo '{"text": "high | home-light-phone.png | low contrast | use a darker grey", "usage": {"input_tokens": 900, "output_tokens": 120}}'
"""
AGY = """#!/bin/sh
printf '%s\\n' "$@" > "$HOME/agy-args.log"
ls > "$HOME/agy-files.log"
case "$(cat "$HOME/agy-mode" 2>/dev/null)" in
  limit) echo "Error: RESOURCE_EXHAUSTED: quota exceeded" >&2; exit 1 ;;
  fail) echo "Error: model crashed" >&2; exit 3 ;;
esac
echo '{"conversation_id": "abcdef12-3456", "status": "SUCCESS", "response": "NO FINDINGS", "usage": {"input_tokens": 7, "output_tokens": 1}}'
"""


class ViaSecondOpinionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.join(tmp.name, "home")
        self.project = os.path.join(tmp.name, "project")
        self.elsewhere = os.path.join(tmp.name, "elsewhere")
        for d in (self.home, self.project, self.elsewhere):
            os.makedirs(d)
        os.makedirs(os.path.join(self.home, ".config", "nousfx"))
        self.config = os.path.join(self.home, ".config", "nousfx", "via.json")  # a config must live in ~/.config/nousfx
        self.git("init", "-q")
        self.git("remote", "add", "origin", "git@github.com:%s.git" % KEY)
        self.run_dir = os.path.join(self.project, ".via", "runs", "20261103T000000Z")
        os.makedirs(self.run_dir)
        self.allow()
        self.names = ["shot%d.png" % i for i in range(9)]
        self.write_record(self.names, review="kept")

    def git(self, *args):
        subprocess.run(["git", "-C", self.project, *args], check=True, capture_output=True)

    def allow(self, destinations=("gemini",), gemini="present"):
        with open(self.config, "w") as f:
            json.dump({"version": 1, "integrations": {"gemini": gemini},
                       "outbound_allowlist": {KEY: {"destinations": list(destinations)}}}, f)

    def write_record(self, names, review="kept"):
        shots = []
        for n in names:
            with open(os.path.join(self.run_dir, n), "wb") as f:
                f.write(PNG)
            shots.append({"path": n, "screen": "home", "theme": "light", "size": "phone", "redacted": True,
                          **({"review": review} if review else {})})
        with open(os.path.join(self.run_dir, "findings.json"), "w") as f:
            json.dump({"version": 1, "mode": "audit", "scope": "all", "platforms": ["web"],
                       "findings": [], "screenshots": shots}, f)

    def stub(self):
        path = os.path.join(self.home, ".local", "bin", "gemini-api")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(STUB)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def stub_agy(self, mode=""):
        path = os.path.join(self.home, ".local", "bin", "agy")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(AGY)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        with open(os.path.join(self.home, "agy-mode"), "w") as f:
            f.write(mode)

    def shot(self, n):
        return os.path.join(self.run_dir, self.names[n])

    def run_cli(self, shots=None, brief="Home screen of the sample app.", extra=()):
        shots = [self.shot(0)] if shots is None else shots
        args = ["--run-dir", self.run_dir, "--project", self.project, "--config", self.config, *extra]
        for s in shots:
            args += ["--shot", s]
        if brief is not None:
            args += ["--brief", brief]
        return subprocess.run([th.python(self.home), "-I", "-B", SCRIPT, *args], capture_output=True, text=True,
                              cwd=self.elsewhere, env={"PATH": "/usr/bin:/bin", **th.env(self.home)})

    def run_at(self, cwd, *args, brief="Home screen of the sample app.", env=None):
        """Like run_cli, but from `cwd` and with only the paths the test passes."""
        return subprocess.run([th.python(self.home), "-I", "-B", SCRIPT, "--config", self.config, "--brief", brief,
                               *args], capture_output=True, text=True, cwd=cwd,
                              env={"PATH": "/usr/bin:/bin", **th.env(self.home), **(env or {})})

    def rerun(self, r):
        return r.stderr.strip().splitlines()[-1]

    def shell(self, command):
        return subprocess.run(command, shell=True, capture_output=True, text=True, cwd=self.elsewhere,
                              env={"PATH": "/usr/bin:/bin", **th.env(self.home)})

    def worktree(self):
        self.git("-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-q", "--allow-empty", "-m", "init")
        tree = os.path.join(self.project, ".claude", "worktrees", "one")
        self.git("worktree", "add", "-q", tree)
        run_dir = os.path.join(tree, ".via", "runs", "20261104T000000Z")
        shutil.copytree(self.run_dir, run_dir)
        return tree, run_dir

    def logged(self, name):
        path = os.path.join(self.home, name)
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return f.read().strip()

    def fallback(self, r, text):
        self.assertEqual(r.returncode, 10, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["status"], "fallback")
        self.assertIn(text, out["reason"])
        self.assertIsNone(self.logged("args.log"), "gemini-api must not run on a fallback")
        return out

    def test_an_allowed_project_with_a_gemini_key_runs_argon_on_the_kept_shots(self):
        self.stub()
        r = self.run_cli([self.shot(0), self.shot(1)])
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["status"], out["who"]), ("ran", "argon"))
        self.assertIn("low contrast", out["text"])
        self.assertEqual(out["usage"], {"input_tokens": 900, "output_tokens": 120})
        args = self.logged("args.log")
        self.assertIn("gemini-4-argon", args)
        for n in (0, 1):
            self.assertIn("-i " + os.path.realpath(self.shot(n)), args)

    def test_a_project_that_lists_agy_gets_argon_through_agy_and_not_the_billed_key(self):
        self.stub()
        self.stub_agy()
        self.allow(("agy", "gemini"))
        r = self.run_cli([self.shot(0), self.shot(1)])
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["status"], out["who"], out["route"]), ("ran", "argon", "agy"))
        self.assertEqual(out["usage"], {"input_tokens": 7, "output_tokens": 1})
        self.assertNotIn("fallback", out)
        self.assertEqual(self.logged("agy-files.log").split(), ["shot0.png", "shot1.png"])
        self.assertIn("gemini-4-neon-high", self.logged("agy-args.log"))
        self.assertIsNone(self.logged("args.log"))

    def test_at_the_agy_limit_the_billed_key_answers_and_the_reply_says_so(self):
        self.stub()
        self.stub_agy("limit")
        self.allow(("agy", "gemini"))
        r = self.run_cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["route"], "gemini-api")
        self.assertIn("subscription limit", out["fallback"])
        self.assertIn("billed Gemini API key was used", out["fallback"])

    def test_without_agy_installed_the_billed_key_answers(self):
        self.stub()
        self.allow(("agy", "gemini"))
        out = json.loads(self.run_cli().stdout)
        self.assertEqual(out["route"], "gemini-api")
        self.assertIn("not installed", out["fallback"])

    def test_at_the_agy_limit_without_gemini_the_fresh_context_reviewer_takes_over(self):
        self.stub()
        self.stub_agy("limit")
        self.allow(("agy",))
        out = self.fallback(self.run_cli(), "subscription limit")
        self.assertIn("does not allow gemini", out["reason"])

    def test_any_other_agy_failure_goes_to_the_fresh_context_reviewer_not_the_billed_key(self):
        self.stub()
        self.stub_agy("fail")
        self.allow(("agy", "gemini"))
        self.fallback(self.run_cli(), "agy failed (exit 3)")

    def test_argon_runs_from_an_empty_folder_so_no_repo_file_is_in_reach(self):
        self.stub()
        self.run_cli()
        self.assertEqual(self.logged("cwd-files.log"), "0")
        self.assertNotEqual(os.path.realpath(self.logged("cwd.log")), os.path.realpath(self.project))

    def test_a_project_not_on_the_allow_list_falls_back_and_sends_nothing(self):
        self.stub()
        with open(self.config, "w") as f:
            json.dump({"version": 1, "integrations": {"gemini": "present"}, "outbound_allowlist": {}}, f)
        self.fallback(self.run_cli(), "allow-list")

    def test_an_allowed_project_that_does_not_list_gemini_falls_back(self):
        self.stub()
        self.allow(destinations=("jira",))
        self.fallback(self.run_cli(), "allow")

    def test_no_gemini_cli_falls_back_and_the_reason_says_no_gemini_key(self):
        self.fallback(self.run_cli(), "no Gemini key")

    def test_a_config_that_does_not_report_a_gemini_key_falls_back(self):
        self.stub()
        self.allow(gemini="no-key")
        self.fallback(self.run_cli(), "no Gemini key")

    def test_a_failing_gemini_cli_falls_back_with_its_exit_code(self):
        self.stub()
        open(os.path.join(self.home, "fail"), "w").close()
        r = self.run_cli()
        self.assertEqual(r.returncode, 10, r.stderr)
        self.assertIn("argon failed (exit 3)", json.loads(r.stdout)["reason"])

    def test_a_fallback_echoes_the_shots_as_absolute_paths(self):
        out = self.fallback(self.run_cli([self.shot(0), self.shot(1)]), "no Gemini key")
        self.assertEqual(out["shots"], [os.path.realpath(self.shot(0)), os.path.realpath(self.shot(1))])

    def test_a_malformed_config_is_refused_not_treated_as_allowed(self):
        self.stub()
        with open(self.config, "w") as f:
            f.write("{nope")
        r = self.run_cli()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIsNone(self.logged("args.log"))

    def test_a_shot_not_marked_kept_is_refused(self):
        self.stub()
        for review in ("dropped", None):
            with self.subTest(review=review):
                self.write_record(self.names, review=review)
                r = self.run_cli()
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIsNone(self.logged("args.log"))

    def test_a_shot_outside_the_run_folder_is_refused_even_if_it_has_the_same_name(self):
        self.stub()
        outside = os.path.join(self.elsewhere, self.names[0])
        with open(outside, "wb") as f:
            f.write(PNG)
        r = self.run_cli([outside])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIsNone(self.logged("args.log"))

    def test_eight_screenshots_are_the_most_it_takes(self):
        self.assertEqual(self.run_cli([self.shot(i) for i in range(8)]).returncode, 10)
        r = self.run_cli([self.shot(i) for i in range(9)])
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_no_screenshots_is_refused(self):
        self.assertEqual(self.run_cli([]).returncode, 1)

    def test_a_non_image_and_a_symlink_are_refused(self):
        text = os.path.join(self.run_dir, "notes.txt")
        with open(text, "w") as f:
            f.write("hi")
        link = os.path.join(self.run_dir, "link.png")
        os.symlink(self.shot(0), link)
        for bad in (text, link):
            with self.subTest(bad=os.path.basename(bad)):
                r = self.run_cli([self.shot(0), bad])
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertTrue(r.stderr.strip())

    def test_a_brief_is_required_so_the_reviewer_knows_what_it_is_looking_at(self):
        self.assertEqual(self.run_cli(brief=None).returncode, 1)
        self.assertEqual(self.run_cli(brief="  ").returncode, 1)

    def test_a_brief_that_looks_like_a_secret_is_refused_before_anything_is_sent(self):
        self.stub()
        r = self.run_cli(brief="Login screen, key " + FAKE_KEY)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIsNone(self.logged("args.log"))

    def test_it_writes_no_files(self):
        self.stub()
        before = (sorted(os.listdir(self.run_dir)), sorted(os.listdir(self.project)))
        self.run_cli([self.shot(0), self.shot(1)])
        self.assertEqual((sorted(os.listdir(self.run_dir)), sorted(os.listdir(self.project))), before)

    def test_from_the_run_folder_the_answer_is_the_same_as_from_the_repo_root(self):
        self.stub()
        root = self.run_at(self.project, "--run-dir", self.run_dir, "--shot", self.shot(0))
        self.assertEqual(root.returncode, 0, root.stderr)
        for run_dir, shot in ((self.run_dir, self.shot(0)), (".", self.names[0])):
            with self.subTest(run_dir=run_dir):
                inside = self.run_at(self.run_dir, "--run-dir", run_dir, "--shot", shot)
                self.assertEqual((inside.returncode, inside.stdout, inside.stderr), (0, root.stdout, root.stderr))
                self.assertIn("-i " + os.path.realpath(self.shot(0)), self.logged("args.log"))

    def test_relative_run_folder_and_shot_paths_work(self):
        self.stub()
        sub = os.path.join(self.project, "app", "ui")
        os.makedirs(sub)
        from_root = os.path.relpath(self.run_dir, self.project)
        for cwd, run_dir in ((self.project, from_root), (sub, os.path.relpath(self.run_dir, sub)),
                             (sub, from_root), (self.run_dir, from_root),
                             (self.elsewhere, os.path.relpath(self.run_dir, self.elsewhere))):
            with self.subTest(cwd=cwd, run_dir=run_dir):
                r = self.run_at(cwd, "--run-dir", run_dir, "--shot", os.path.join(run_dir, self.names[0]))
                self.assertEqual((r.returncode, r.stderr), (0, ""))
                self.assertIn("-i " + os.path.realpath(self.shot(0)), self.logged("args.log"))

    def test_a_relative_run_folder_is_also_looked_up_in_an_explicit_project(self):
        self.stub()
        run_dir = os.path.relpath(self.run_dir, self.project)
        r = self.run_at(self.elsewhere, "--project", self.project, "--run-dir", run_dir,
                        "--shot", os.path.join(run_dir, self.names[0]))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_an_unknown_state_error_lists_the_states_and_the_rerun_command(self):
        self.stub()
        record = os.path.join(self.run_dir, "findings.json")
        with open(record) as f:
            rec = json.load(f)
        rec["screenshots"][0]["state"] = "hover"
        with open(record, "w") as f:
            json.dump(rec, f)
        r = self.run_at(self.run_dir, "--run-dir", ".", "--shot", self.names[0], brief=BRIEF)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        for state in ("default", "empty", "error", "loading", "long", "offline"):
            self.assertIn(state, r.stderr)
        self.assertIsNone(self.logged("args.log"))
        rec["screenshots"][0]["state"] = "default"
        with open(record, "w") as f:
            json.dump(rec, f)
        again = self.shell(self.rerun(r))
        self.assertEqual(again.returncode, 0, self.rerun(r) + again.stderr)
        self.assertIn(BRIEF, self.logged("args.log"))
        self.assertIsNone(self.logged("hit"), "the brief ran as shell")

    def test_a_path_that_is_not_found_names_the_command_to_run(self):
        for run_dir, shot in (("nope", self.shot(0)), (self.run_dir, "nope.png")):
            with self.subTest(run_dir=run_dir):
                r = self.run_at(self.project, "--run-dir", run_dir, "--shot", shot)
                self.assertEqual((r.returncode, r.stdout), (1, ""))
                self.assertIn("via_second_opinion.py --run-dir", self.rerun(r))

    def test_the_rerun_command_never_repeats_a_secret(self):
        r = self.run_at(self.project, "--run-dir", self.run_dir, "--shot", FAKE_KEY + ".png")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn(FAKE_KEY, self.rerun(r))
        self.assertIn("--run-dir RUN_DIR", self.rerun(r))

    def test_a_call_with_a_missing_or_secret_argument_shows_the_general_form(self):
        shot = ("--run-dir", self.run_dir, "--shot", self.shot(0))
        for args, brief in ((shot, " "), (shot, "key " + FAKE_KEY), (shot[:2], "Home."), (shot[2:], "Home."),
                            (("--nope",), "Home.")):
            with self.subTest(args=args, brief=brief):
                r = self.run_at(self.project, *args, brief=brief)
                self.assertEqual((r.returncode, r.stdout), (1, ""))
                self.assertIn("--run-dir RUN_DIR --shot FILE --brief TEXT", self.rerun(r))
                self.assertNotIn(FAKE_KEY, r.stderr)

    def test_a_relative_shot_is_looked_up_in_the_run_folders_project_not_the_current_one(self):
        self.stub()
        tree, run_dir = self.worktree()
        shot = os.path.join(os.path.relpath(run_dir, tree), self.names[0])
        for cwd in (self.project, self.elsewhere):
            with self.subTest(cwd=cwd):
                r = self.run_at(cwd, "--run-dir", run_dir, "--shot", shot)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("-i " + os.path.realpath(os.path.join(tree, shot)), self.logged("args.log"))

    def test_the_rerun_command_names_the_project_when_git_could_not(self):
        self.stub()
        sub = os.path.join(self.project, "packages", "app")
        plain = os.path.join(self.elsewhere, "plain")
        for owner, code in ((sub, 0), (plain, 10)):
            run_dir = os.path.join(owner, ".via", "runs", "20261104T000000Z")
            shutil.copytree(self.run_dir, run_dir)
            for cwd in (run_dir, self.project):
                with self.subTest(cwd=cwd):
                    r = self.run_at(cwd, "--run-dir", run_dir, "--shot", os.path.join(run_dir, self.names[0]))
                    self.assertEqual(r.returncode, 1, r.stdout)
                    again = self.shell(self.rerun(r))
                    self.assertEqual(again.returncode, code, again.stderr)

    def test_the_rerun_command_corrects_a_wrong_project_and_a_bare_shot_name(self):
        self.stub()
        wrong = self.run_at(self.project, "--project", self.elsewhere, "--run-dir", self.run_dir,
                            "--shot", self.shot(0))
        bare = self.run_at(self.project, "--run-dir", self.run_dir, "--shot", self.names[0])
        with open(os.path.join(self.elsewhere, self.names[0]), "wb") as f:
            f.write(PNG)
        shadowed = self.run_at(self.elsewhere, "--run-dir", self.run_dir, "--shot", self.names[0])
        for r in (wrong, bare, shadowed):
            self.assertEqual(r.returncode, 1, r.stdout)
            again = self.shell(self.rerun(r))
            self.assertEqual(again.returncode, 0, self.rerun(r) + again.stderr)

    def test_the_rerun_command_names_a_script_that_exists_through_a_linked_skill_folder(self):
        via = os.path.join(self.elsewhere, "via")
        os.symlink(os.path.join(os.path.dirname(SCRIPT), "..", "skills", "via"), via)
        linked = os.path.join(via, "..", "..", "scripts", os.path.basename(SCRIPT))
        r = subprocess.run([sys.executable, "-I", "-B", linked, "--nope"], capture_output=True, text=True,
                           cwd=self.elsewhere, env={"PATH": "/usr/bin:/bin", **th.env(self.home)})
        self.assertIn(" %s " % os.path.realpath(SCRIPT), self.rerun(r))
        renamed = os.path.join(self.elsewhere, "vso")
        os.symlink(SCRIPT, renamed)
        r = subprocess.run([sys.executable, "-I", "-B", renamed, "--nope"], capture_output=True, text=True,
                           cwd=self.elsewhere, env={"PATH": "/usr/bin:/bin", **th.env(self.home)})
        self.assertIn(" %s " % os.path.realpath(SCRIPT), self.rerun(r))

    def test_the_note_is_shown_when_a_shot_is_refused_too(self):
        run_dir = os.path.join(self.elsewhere, ".via", "runs", "20261103T000000Z")
        shutil.copytree(self.run_dir, run_dir)
        r = self.run_at(self.elsewhere, "--run-dir", run_dir, "--shot", "nope.png")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not in a git repo", r.stderr)
        self.assertIn("nope.png is not a regular file", r.stderr)

    def test_a_run_folder_spelled_in_another_case_is_found_where_the_disk_ignores_case(self):
        self.stub()
        other = os.path.join(os.path.dirname(self.project), "PROJECT")
        if not os.path.exists(other):
            self.skipTest("this disk tells upper from lower case")
        run_dir = os.path.join(other, ".via", "runs", os.path.basename(self.run_dir))
        r = self.run_at(self.elsewhere, "--run-dir", run_dir, "--shot", os.path.join(run_dir, self.names[0]))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_git_dir_of_an_allow_listed_repo_does_not_lend_its_entry(self):
        self.stub()
        local = os.path.join(self.elsewhere, "local")
        run_dir = os.path.join(local, ".via", "runs", "20261104T000000Z")
        shutil.copytree(self.run_dir, run_dir)
        subprocess.run(["git", "-C", local, "init", "-q"], check=True, capture_output=True)
        r = self.run_at(local, "--run-dir", run_dir, "--shot", os.path.join(run_dir, self.names[0]),
                        env={"GIT_DIR": os.path.join(self.project, ".git")})
        self.fallback(r, "no git remote")

    def test_a_project_path_outside_ascii_works(self):
        self.stub()
        project = os.path.join(self.elsewhere, "diseño-日本")
        run_dir = os.path.join(project, ".via", "runs", "20261104T000000Z")
        shutil.copytree(self.run_dir, run_dir)
        subprocess.run(["git", "-C", project, "init", "-q"], check=True, capture_output=True)
        out = self.fallback(self.run_at(run_dir, "--run-dir", ".", "--shot", self.names[0], env={"LC_ALL": "C"}),
                            "no git remote")
        self.assertEqual(out["shots"], [os.path.realpath(os.path.join(run_dir, self.names[0]))])

    def test_a_run_folder_outside_git_uses_the_current_folder_and_says_why(self):
        self.stub()
        plain = os.path.join(self.elsewhere, "plain")
        run_dir = os.path.join(plain, ".via", "runs", "20261103T000000Z")
        shutil.copytree(self.run_dir, run_dir)
        args = ("--run-dir", run_dir, "--shot", os.path.join(run_dir, self.names[0]))
        out = self.fallback(self.run_at(plain, *args), "no git remote")
        self.assertEqual(out["shots"], [os.path.realpath(args[3])])
        r = self.run_at(self.project, *args)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIsNone(self.logged("args.log"))
        for where in (plain, self.project):
            note = self.run_at(where, *args).stderr
            self.assertIn("not in a git repo", note)
            self.assertIn("current folder", note)

    def test_a_worktree_is_its_own_project_not_the_main_checkout(self):
        self.stub()
        tree, run_dir = self.worktree()
        for cwd in (tree, run_dir, self.project, self.elsewhere):
            with self.subTest(cwd=cwd):
                r = self.run_at(cwd, "--run-dir", run_dir, "--shot", os.path.join(run_dir, self.names[0]))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("-i " + os.path.realpath(os.path.join(run_dir, self.names[0])), self.logged("args.log"))

    def test_a_nested_repo_is_judged_by_its_own_allow_list_entry(self):
        self.stub()
        nested = os.path.join(self.project, "vendor", "lib")
        run_dir = os.path.join(nested, ".via", "runs", "20261104T000000Z")
        shutil.copytree(self.run_dir, run_dir)
        subprocess.run(["git", "-C", nested, "init", "-q"], check=True, capture_output=True)
        subprocess.run(["git", "-C", nested, "remote", "add", "origin", "git@github.com:other/lib.git"], check=True,
                       capture_output=True)
        for cwd in (nested, run_dir, self.project):
            with self.subTest(cwd=cwd):
                self.fallback(self.run_at(cwd, "--run-dir", run_dir, "--shot", os.path.join(run_dir, self.names[0])),
                              "github.com/other/lib is not on the allow-list")

    def test_a_symlinked_via_folder_is_still_refused(self):
        self.stub()
        linked = os.path.join(self.elsewhere, "linked")
        os.makedirs(linked)
        subprocess.run(["git", "-C", linked, "init", "-q"], check=True, capture_output=True)
        os.symlink(os.path.join(self.project, ".via"), os.path.join(linked, ".via"))
        run_dir = os.path.join(linked, ".via", "runs", os.path.basename(self.run_dir))
        r = self.run_at(linked, "--run-dir", run_dir, "--shot", os.path.join(run_dir, self.names[0]))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("symlink", r.stderr)
        self.assertIsNone(self.logged("args.log"))

    def test_a_run_in_a_subfolder_project_still_works_from_that_folder(self):
        self.stub()
        sub = os.path.join(self.project, "packages", "app")
        run_dir = os.path.join(sub, ".via", "runs", "20261104T000000Z")
        shutil.copytree(self.run_dir, run_dir)
        r = self.run_at(sub, "--run-dir", run_dir, "--shot", os.path.join(run_dir, self.names[0]))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_git_dir_in_the_environment_does_not_move_the_project(self):
        self.stub()
        r = self.run_at(self.run_dir, "--run-dir", ".", "--shot", self.names[0],
                        env={"GIT_WORK_TREE": self.elsewhere, "GIT_DIR": os.path.join(self.project, ".git")})
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
