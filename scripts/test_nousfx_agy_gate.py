#!/usr/bin/env python3
"""Tests for the agy gate adapter (harness/agy/agy_gate.py).
Run: python3 -B scripts/test_nousfx_agy_gate.py

The adapter is run as agy runs it: a JSON payload on stdin, the answer as JSON on stdout. It lives in a
temp "hooks" folder next to a copy of the gate, like the installed plugin. A deny is a JSON line with
decision "deny"; an allow is silence, so agy's own permission prompt still applies.
"""
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ADAPTER = os.path.join(REPO, "harness", "agy", "agy_gate.py")
GATE_DIR = os.path.join(REPO, "claude", "hooks")
GATE_FILES = ("review-gate.py", "pr_create_parser.py")
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # tests must not touch another repo
HASHED = ("agy_gate.py", "review-gate.py", "pr_create_parser.py", "deny-list.json")
sys.path.insert(0, HERE)
import nousfx_agy  # noqa: E402
from nousfx_sync import SyncError  # noqa: E402


def payload(command, workspaces, name="run_command", **args):
    return {"toolCall": {"name": name, "args": {"CommandLine": command, **args}}, "workspacePaths": workspaces}


def file_call(name, path, workspaces=None, cwd=None, key="Path"):
    """A file tool call as agy 1.5.18 sends it (NFX-313 item 2: read_file/write_file/edit_file with Path)."""
    out = {"toolCall": {"name": name, "args": {key: path}}}
    if workspaces is not None:
        out["workspacePaths"] = workspaces
    if cwd is not None:
        out["cwd"] = cwd
    return out


def body_line(repo):
    """The `Review-Gate:` line for HEAD's tree in repo (NFX-85: a create needs it in the PR body)."""
    tree = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=repo, capture_output=True, text=True,
                          env=CLEAN_ENV).stdout.strip()
    return "Review-Gate: " + tree


def load_adapter(path):
    spec = importlib.util.spec_from_file_location("agy_gate_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="agy-gate-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.hooks = os.path.join(self.tmp, "plugins", "nousfx", "hooks")  # where sync puts it
        os.makedirs(self.hooks)
        shutil.copy(ADAPTER, self.hooks)
        for name in GATE_FILES:
            shutil.copy(os.path.join(GATE_DIR, name), self.hooks)
        # NFX-20: the gate asks tier.py about UI. Sync links the review-loop skill next to the hooks; tier.py loads
        # git_refs.py from the hooks folder.
        shutil.copy(os.path.join(GATE_DIR, "git_refs.py"), self.hooks)
        tier_dir = os.path.join(self.tmp, "plugins", "nousfx", "skills", "review-loop", "scripts")
        os.makedirs(tier_dir)
        shutil.copy(os.path.join(REPO, "claude", "skills", "review-loop", "scripts", "tier.py"), tier_dir)
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state)
        with open(os.path.join(self.hooks, "deny-list.json"), "w", encoding="utf-8") as f:
            f.write(nousfx_agy.deny_list_text(self.state, self.tmp, SyncError))
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        self.init_repo(self.repo, "cesar/DEM-1")

    def init_repo(self, path, branch):
        """A repo with one commit: an unborn repo would be denied by a git error, not by the gate's rules."""
        self.sh("git", "init", "-q", "-b", branch, cwd=path)
        with open(os.path.join(path, "f.txt"), "w", encoding="utf-8") as f:
            f.write("x")
        os.makedirs(os.path.join(path, ".nousfx"))  # the check command --mark runs (NFX-54)
        with open(os.path.join(path, ".nousfx", "project.toml"), "w", encoding="utf-8") as f:
            f.write('[check]\ncommand = "exit 0"\n')
        self.sh("git", "add", "-A", cwd=path)
        self.sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=path)
        self.sh("git", "update-ref", "refs/remotes/origin/main", "HEAD", cwd=path)  # NFX-20: tier.py's base

    def sh(self, *args, cwd=None):
        subprocess.run(args, cwd=cwd or self.repo, check=True, capture_output=True, env=CLEAN_ENV)

    def mark(self):
        subprocess.run([sys.executable, "-B", os.path.join(GATE_DIR, "review-gate.py"), "--mark", "--findings", "0"],
                       cwd=self.repo, check=True, capture_output=True, env=CLEAN_ENV)

    def expect(self, hooks=None):
        """The --expect value sync writes into hooks.json: hashes of the four files as they are now."""
        hooks_dir = hooks or self.hooks
        out = []
        for n in HASHED:
            with open(os.path.join(hooks_dir, n), "rb") as f:
                out.append(hashlib.sha256(f.read()).hexdigest())
        return ",".join(out)

    def run_adapter(self, stdin, expect=None, env=None, hooks=None):
        text = stdin if isinstance(stdin, str) else json.dumps(stdin)
        hooks_dir = hooks or self.hooks
        args = [] if expect == "" else ["--expect", expect or self.expect(hooks_dir)]
        return subprocess.run([sys.executable, "-I", "-B", os.path.join(hooks_dir, "agy_gate.py"), *args],
                              input=text, cwd=self.tmp, capture_output=True, text=True, timeout=60,
                              env=env or CLEAN_ENV)

    def decision(self, stdin):
        """(exit code, decision or None) for one payload."""
        r = self.run_adapter(stdin)
        out = r.stdout.strip()
        return r.returncode, (json.loads(out).get("decision") if out else None)

    def assertDeny(self, stdin):
        code, decision = self.decision(stdin)
        self.assertEqual((code, decision), (0, "deny"), stdin)

    def assertSilent(self, stdin):
        r = self.run_adapter(stdin)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, ""), (stdin, r.stderr))


class Gate(Base):
    def test_blocked_without_review_with_a_reason(self):
        r = self.run_adapter(payload("gh pr create --fill", [self.repo]))
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "deny")
        self.assertIn("review", out["reason"].lower())

    def test_allowed_after_review(self):
        self.mark()
        self.assertDeny(payload("gh pr create --fill", [self.repo]))  # no Review-Gate line in a body (NFX-85)
        self.assertSilent(payload(f"gh pr create --body '{body_line(self.repo)}'", [self.repo]))

    def test_blocked_on_wrong_branch(self):
        self.mark()
        self.sh("git", "branch", "-m", "claude/x")
        self.assertDeny(payload("gh pr create", [self.repo]))

    def test_other_commands_are_left_to_agy(self):
        self.assertSilent(payload("git status", [self.repo]))

    def test_other_tools_are_left_to_agy(self):
        self.assertSilent(payload("gh pr create", [self.repo], name="list_dir"))

    def test_workspace_that_is_not_a_repo_judges_the_command(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.assertSilent(payload("ls", [plain]))
        self.assertDeny(payload(f"cd {self.repo} && gh pr create", [plain]))

    def test_every_workspace_is_checked(self):
        self.mark()
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        self.init_repo(other, "cesar/DEM-2")
        r = self.run_adapter(payload(f"gh pr create -b '{body_line(self.repo)}'", [self.repo, other]))  # the second repo has no review
        self.assertIn("no review recorded", json.loads(r.stdout)["reason"])

    def test_a_folder_argument_is_checked_too(self):
        """A Cwd in the call can point at another repo than the workspace: check that one as well."""
        self.mark()
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        unreviewed = os.path.join(self.tmp, "unreviewed")
        os.makedirs(unreviewed)
        self.init_repo(unreviewed, "cesar/DEM-3")
        self.assertDeny(payload("gh pr create", [plain], Cwd=unreviewed))
        self.assertDeny(payload("gh pr create", [self.repo], Cwd=unreviewed))
        self.assertDeny(payload("gh pr create", [self.tmp], WorkingDirectory="unreviewed"))  # relative to the workspace
        create = f"gh pr create -b '{body_line(self.repo)}'"
        self.assertSilent(payload(create, [self.repo], Cwd=self.repo))
        self.assertSilent(payload(create, [self.repo], Cwd=""))  # empty means "not given"

    def test_unrelated_argument_names_are_not_folders(self):
        for key, value in (("IsDirect", True), ("RedirectOutput", "out.txt"), ("Direction", 3), ("IsDaemon", False)):
            self.assertSilent(payload("ls", [self.repo], **{key: value}))

    def test_git_environment_variables_cannot_hide_the_repo(self):
        env = {**CLEAN_ENV, "GIT_DIR": os.path.join(self.tmp, "missing")}
        self.sh("git", "branch", "-m", "claude/x")
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(self.hooks, "agy_gate.py")],
                           input=json.dumps(payload("gh pr create", [self.repo])), capture_output=True, text=True,
                           env=env)
        self.assertEqual(json.loads(r.stdout)["decision"], "deny")

    def test_a_stale_workspace_is_dropped_but_none_left_is_denied(self):
        self.assertSilent(payload("ls", [self.repo, os.path.join(self.tmp, "gone")]))
        self.assertDeny(payload("ls", [os.path.join(self.tmp, "gone")]))

    def test_a_bad_folder_argument_is_denied_for_a_create_and_skipped_otherwise(self):
        for value in (7, ["x"], os.path.join(self.tmp, "missing")):
            self.assertDeny(payload("gh pr create", [self.repo], Cwd=value))
            self.assertSilent(payload("ls", [self.repo], Cwd=value))  # nothing can run in a missing folder

    def test_other_folder_argument_names_are_checked(self):
        unreviewed = os.path.join(self.tmp, "unreviewed")
        os.makedirs(unreviewed)
        self.init_repo(unreviewed, "cesar/DEM-4")
        self.mark()
        for key in ("WorkDir", "workdir", "WorkingFolder", "Folder", "Location", "Path"):
            self.assertDeny(payload("gh pr create", [self.repo], **{key: unreviewed}))

    def test_unrelated_tools_are_left_to_agy_even_without_workspaces(self):
        self.assertSilent({"toolCall": {"name": "list_dir", "args": {}}})  # file tools are checked: FileDeny

    def test_mcp_create_tool_is_gated(self):
        call = {"toolCall": {"name": "mcp_github_create_pull_request", "args": {}}, "workspacePaths": [self.repo]}
        self.assertDeny(call)
        self.mark()
        self.assertDeny(call)  # no body, so no Review-Gate line (NFX-85)
        for key in ("body", "Body"):
            call["toolCall"]["args"] = {key: "## Summary\n" + body_line(self.repo) + "\n"}
            self.assertSilent(call)
        call["toolCall"]["args"] = {"body": "no line"}
        self.assertDeny(call)

    def test_any_name_holding_run_command_is_a_shell_call(self):
        self.assertDeny(payload("gh pr create", [self.repo], name="x_run_command_2"))

    def test_windows_tries_both_parsers(self):
        mod = load_adapter(ADAPTER)
        self.assertEqual(mod.shells_for("nt"), ("Bash", "PowerShell"))
        self.assertEqual(mod.shells_for("posix"), ("Bash",))

    def test_one_deadline_covers_every_check(self):
        with open(os.path.join(self.hooks, "review-gate.py"), "w", encoding="utf-8") as f:
            f.write("import time\ntime.sleep(5)\n")
        mod = load_adapter(os.path.join(self.hooks, "agy_gate.py"))
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        started = time.monotonic()
        reason = mod.first_block(("Bash",), "ls", [self.repo, other], total=1)
        self.assertIn("review gate", reason)
        self.assertLess(time.monotonic() - started, 4)


class Integrity(Base):
    def test_a_missing_or_wrong_hash_denies(self):
        call = payload("ls", [self.repo])
        r = self.run_adapter(call, expect="")  # hooks.json without --expect
        self.assertIn("no file hashes", json.loads(r.stdout)["reason"])
        good = self.expect().split(",")
        for i, name in enumerate(HASHED):
            bad = good[:]
            bad[i] = "0" * 64
            r = self.run_adapter(call, expect=",".join(bad))
            self.assertIn(name, json.loads(r.stdout)["reason"])
        r = self.run_adapter(call, expect="abc")
        self.assertIn("malformed", json.loads(r.stdout)["reason"])
        r = self.run_adapter(call, expect=",".join(good[:3]))  # an old three-hash hooks.json
        self.assertIn("restart agy", json.loads(r.stdout)["reason"])

    def test_an_edited_deny_list_denies_every_call(self):
        expect = self.expect()
        path = os.path.join(self.hooks, "deny-list.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data["read"] = []
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        for call in (payload("ls", [self.repo]), file_call("read_file", os.path.join(self.repo, "f.txt"), [self.repo])):
            r = self.run_adapter(call, expect=expect)
            self.assertIn("deny-list.json does not match", json.loads(r.stdout)["reason"])

    def test_an_edited_gate_copy_is_caught(self):
        expect = self.expect()
        with open(os.path.join(self.hooks, "review-gate.py"), "a", encoding="utf-8") as f:
            f.write("\n# edited\n")
        r = self.run_adapter(payload("ls", [self.repo]), expect=expect)
        self.assertIn("review-gate.py does not match", json.loads(r.stdout)["reason"])

    def test_a_shell_command_naming_the_plugin_folder_is_denied(self):
        for command in (f"sed -i s/2/0/ {self.hooks}/review-gate.py", "echo x > ~/.gemini/config/plugins/nousfx/hooks.json",
                        "cd plugins\\nousfx && ls"):
            r = self.run_adapter(payload(command, [self.repo]))
            self.assertIn("own files", json.loads(r.stdout)["reason"], command)
        self.assertSilent(payload("sed -i s/2/0/ claude/hooks/review-gate.py", [self.repo]))  # the repo's own copy

    def test_the_plugin_gate_may_run_its_own_commands(self):
        gate = os.path.join(self.hooks, "review-gate.py")
        norm_gate = os.path.join(self.hooks, "..", "hooks", "review-gate.py")
        for command in (
            f"python3 -I -B {gate} run-check --stamp",
            f"python3 -I -B {gate} --mark --findings 0",
            f'python3 -I -B {gate} --mark --findings 0 --tier 2 --reasons "Tier 2: 42 lines, 2 file(s); risk_paths <default> | ok"',
            f"python3 -I -B {gate} --mark --findings 0 --reasons 'fixes `foo` & `bar`'",
            f"python3 -I -B {gate} attest",
            f"python3 -I -B {norm_gate} attest",
        ):
            self.assertSilent(payload(command, [self.repo]))

        # Unquoted ~/ resolves to the plugin gate when HOME points to the agy-only home (no ~/.claude)
        fake_home = os.path.join(self.tmp, "home")
        home_hooks = os.path.join(fake_home, ".gemini", "config", "plugins", "nousfx", "hooks")
        shutil.copytree(self.hooks, home_hooks)
        env = {**CLEAN_ENV, "HOME": fake_home}
        for sub in ("run-check --stamp", "--mark --findings 0", "attest"):
            cmd = f"python3 -I -B ~/.gemini/config/plugins/nousfx/hooks/review-gate.py {sub}"
            r = self.run_adapter(payload(cmd, [self.repo]), env=env, hooks=home_hooks)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, ""), (cmd, r.stdout, r.stderr))

        # An edited review-gate.py is still caught by --expect before the allow check runs
        expect = self.expect()
        with open(gate, "a", encoding="utf-8") as f:
            f.write("\n# tampered\n")
        r = self.run_adapter(payload(f"python3 -I -B {gate} attest", [self.repo]), expect=expect)
        self.assertIn("review-gate.py does not match", json.loads(r.stdout)["reason"])

    def test_other_commands_naming_the_plugin_folder_stay_denied(self):
        gate = os.path.join(self.hooks, "review-gate.py")
        leaf_link = os.path.join(self.hooks, "gate-link.py")
        os.symlink(gate, leaf_link)
        parent_link_root = os.path.join(self.tmp, "other-plugins", "nousfx")
        os.makedirs(os.path.dirname(parent_link_root))
        os.symlink(os.path.dirname(self.hooks), parent_link_root)
        parent_link_gate = os.path.join(parent_link_root, "hooks", "review-gate.py")
        copy_hooks = os.path.join(self.tmp, "copy", "plugins", "nousfx", "hooks")
        shutil.copytree(self.hooks, copy_hooks)
        copy_gate = os.path.join(copy_hooks, "review-gate.py")

        denied = (
            # chaining, piping, redirection, newlines
            f"python3 -I -B {gate} --mark --findings 0 && rm -rf {self.hooks}",
            f"python3 -I -B {gate} attest; ls",
            f"python3 -I -B {gate} attest | cat",
            f"python3 -I -B {gate} attest > {self.hooks}/out.txt",
            f"python3 -I -B {gate} attest\nrm -rf {self.hooks}",
            # command substitution & zsh expansions
            f'python3 -I -B {gate} --mark --findings 0 --reasons "$(cat {self.hooks}/review-gate.py)"',
            f'python3 -I -B {gate} --mark --findings 0 --reasons "`cat {self.hooks}/review-gate.py`"',
            f"python3 -I -B {gate} --mark --findings 0 --reasons =(rm -rf {self.hooks})",
            f"python3 -I -B {gate} --mark --findings 0 --reasons .(e:'rm -rf {self.hooks}':)",
            f"python3 -I -B {gate} --mark --findings 0 --reasons ${{ rm -rf {self.hooks}; }}",
            # missing -I -B or python3 -c
            f"python3 {gate} attest",
            f"python3 -B {gate} attest",
            f"python3 -I {gate} attest",
            f"python3 -c 'open({gate!r})'",
            # disallowed subcommands & extra args
            f"python3 -I -B {gate}",
            f"python3 -I -B {gate} check",
            f"python3 -I -B {gate} marker",
            f"python3 -I -B {gate} attest --extra",
            f"python3 -I -B {gate} run-check --ref HEAD",
            # flag-smuggling (plain waiver flags get force_ask: Waiver below)
            f"python3 -I -B {gate} --mark $'\\x2d\\x2dallow-branch' x",
            f"python3 -I -B {gate} --mark --{{allow-branch,x}} x",
            # symlinks, copies elsewhere, relative paths
            f"python3 -I -B {leaf_link} attest",
            f"python3 -I -B {parent_link_gate} attest",
            f"python3 -I -B {copy_gate} attest",
            "python3 -I -B plugins/nousfx/hooks/review-gate.py attest",
        )
        for command in denied:
            self.assertDeny(payload(command, [self.repo]))

        # Quoted or escaped ~/ is not expanded by bash/zsh and must stay denied
        fake_home = os.path.join(self.tmp, "home2")
        home_hooks = os.path.join(fake_home, ".gemini", "config", "plugins", "nousfx", "hooks")
        shutil.copytree(self.hooks, home_hooks)
        env = {**CLEAN_ENV, "HOME": fake_home}
        for cmd in (
            'python3 -I -B "~/.gemini/config/plugins/nousfx/hooks/review-gate.py" attest',
            "python3 -I -B '~/.gemini/config/plugins/nousfx/hooks/review-gate.py' attest",
            r"python3 -I -B \~/.gemini/config/plugins/nousfx/hooks/review-gate.py attest",
        ):
            r = self.run_adapter(payload(cmd, [self.repo]), env=env, hooks=home_hooks)
            self.assertEqual((r.returncode, json.loads(r.stdout).get("decision")), (0, "deny"), cmd)


class FileDeny(Base):
    """NFX-318: agy's file tools get the same secret, lockfile and gate-file rules as Claude's Read and Edit."""
    TOOLS = ("read_file", "view_file", "write_file", "edit_file")

    def reason(self, call):
        r = self.run_adapter(call)
        out = r.stdout.strip()
        return r.returncode, (json.loads(out) if out else None)

    def test_file_deny_secret_paths_for_every_recorded_tool(self):
        for name in self.TOOLS:
            for rel in (".env", ".env.local", "sub/.env", "app/google-services.json", "id_ed25519", "certs/x.PEM",
                        ".git/claude-review-ok", ".git/worktrees/w/claude-review-stamp-key"):
                code, out = self.reason(file_call(name, os.path.join(self.repo, rel), [self.repo]))
                self.assertEqual((code, out and out["decision"]), (0, "deny"), (name, rel))
                self.assertIn("NousFX deny list", out["reason"])

    def test_file_deny_allows_normal_files(self):
        for name in self.TOOLS:
            for rel in ("f.txt", "src/SecretsRepository.kt", "env.md", "notes/environment.md"):
                self.assertSilent(file_call(name, os.path.join(self.repo, rel), [self.repo]))

    def test_file_deny_lockfiles_edit_only(self):
        lock = os.path.join(self.repo, "package-lock.json")
        for name in ("read_file", "view_file"):
            self.assertSilent(file_call(name, lock, [self.repo]))
        for name in ("write_file", "edit_file"):
            self.assertDeny(file_call(name, lock, [self.repo]))
        self.assertDeny(file_call("edit_file", os.path.join(self.repo, "gradle", "dependency-locks", "a.lockfile")))

    def test_file_deny_plugin_folder_and_state_home(self):
        plugin = os.path.dirname(self.hooks)
        for name in ("write_file", "edit_file"):
            for path in (os.path.join(self.hooks, "agy_gate.py"), os.path.join(plugin, "hooks.json"),
                         os.path.join(plugin, "rules", "AGENTS.md")):
                code, out = self.reason(file_call(name, path, [self.repo]))
                self.assertIn("NousFX agy plugin", out["reason"], (name, path))
        self.assertSilent(file_call("read_file", os.path.join(plugin, "rules", "AGENTS.md"), [self.repo]))
        for name in self.TOOLS:
            code, out = self.reason(file_call(name, os.path.join(self.state, "local.md"), [self.repo]))
            self.assertIn("NousFX state folder", out["reason"], name)

    def test_file_deny_symlinked_state_home_and_plugin_folder(self):
        real_state = os.path.join(self.tmp, "dotfiles", "nousfx")
        os.makedirs(os.path.dirname(real_state))
        os.rmdir(self.state)
        os.makedirs(real_state)
        os.symlink(real_state, self.state)
        self.assertDeny(file_call("read_file", os.path.join(real_state, "local.md"), [self.repo]))
        real_plugins = os.path.join(self.tmp, "dotfiles", "plugins")
        shutil.move(os.path.join(self.tmp, "plugins"), real_plugins)
        os.symlink(real_plugins, os.path.join(self.tmp, "plugins"))
        self.assertDeny(file_call("write_file", os.path.join(real_plugins, "nousfx", "hooks", "x.py"), [self.repo]))

    def test_file_deny_relative_paths_links_and_home(self):
        self.assertDeny(file_call("read_file", ".env", [self.repo]))
        self.assertDeny(file_call("read_file", "sub/../.env", cwd=self.repo))
        self.assertSilent(file_call("read_file", "f.txt", cwd=self.repo))
        link = os.path.join(self.repo, "innocent.txt")  # a link named like a normal file, pointing at a secret
        with open(os.path.join(self.repo, ".env"), "w", encoding="utf-8") as f:
            f.write("KEY=1\n")
        os.symlink(os.path.join(self.repo, ".env"), link)
        self.assertDeny(file_call("read_file", link, [self.repo]))
        env = {**CLEAN_ENV, "HOME": self.tmp}
        r = self.run_adapter(file_call("read_file", "~/.ssh/id_rsa"), env=env)
        self.assertEqual(json.loads(r.stdout)["decision"], "deny")

    def test_file_deny_windows_path_forms(self):
        sys.path.insert(0, self.hooks)
        try:
            gate = load_adapter(os.path.join(self.hooks, "agy_gate.py"))
        finally:
            sys.path.remove(self.hooks)
        self.assertEqual(gate.name_hit("C:\\repo\\x.pem::$DATA", ["*.pem"]), "*.pem")
        self.assertEqual(gate.name_hit("c:/repo/.npmrc", [".npmrc"]), ".npmrc")
        self.assertTrue(gate.under("\\\\?\\C:\\Users\\x\\.config\\nousfx\\deny.toml", ["C:/Users/x/.config/nousfx"]))
        self.assertFalse(gate.under("C:/Users/x/.config/nousfx2/a", ["C:/Users/x/.config/nousfx"]))

    def test_file_deny_relative_path_checked_against_every_base(self):
        sub = os.path.join(self.repo, "sub")
        os.makedirs(sub)
        rel = os.path.relpath(os.path.join(self.state, "local.md"), self.repo)
        self.assertDeny(file_call("write_file", rel, [self.repo], cwd=sub))  # resolves into the state home from the root

    def test_file_deny_file_uri(self):
        self.assertDeny(file_call("write_file", "file://" + os.path.join(self.state, "deny.toml"), [self.repo]))
        self.assertDeny(file_call("read_file", "file://" + os.path.join(self.repo, "%2Eenv"), [self.repo]))
        self.assertDeny(file_call("read_file", os.path.join(self.repo, "x.pem") + " ", [self.repo]))

    def test_file_deny_fails_closed(self):
        for bad in (file_call("read_file", ""), file_call("read_file", "x", key="Content"),
                    file_call("read_file", "relative.txt"),  # nothing to resolve it from
                    {"toolCall": {"name": "read_file", "args": {"Path": 3}}, "workspacePaths": [self.repo]},
                    {"toolCall": {"name": "read_file", "args": "x"}, "workspacePaths": [self.repo]},
                    file_call("read_file", "f.txt", cwd=7)):
            self.assertDeny(bad)
        path = os.path.join(self.hooks, "deny-list.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"read": "oops"}')
        r = self.run_adapter(file_call("read_file", os.path.join(self.repo, "f.txt"), [self.repo]))
        self.assertEqual(json.loads(r.stdout)["decision"], "deny")

    def test_file_deny_longer_tool_names_with_a_path(self):
        """The matcher regex is unanchored: a longer name holding a file tool name is checked when it names a path,
        and left to agy when it does not."""
        self.assertDeny(file_call("mcp_fs_write_file", os.path.join(self.repo, ".env"), [self.repo]))
        self.assertDeny(file_call("multi_edit_file", os.path.join(self.repo, "package-lock.json"), [self.repo]))
        self.assertSilent(file_call("mcp_fs_read_file", os.path.join(self.repo, "package-lock.json"), [self.repo]))
        self.assertSilent({"toolCall": {"name": "drive_read_file_content", "args": {"fileId": "x"}}})

    def test_file_deny_is_fast(self):
        """No subprocess on a file call: well under NFX-313's ~40 ms per call inside agy (budget, not proof)."""
        call = json.dumps(file_call("read_file", os.path.join(self.repo, "f.txt"), [self.repo]))
        start = time.monotonic()
        for _ in range(5):
            self.run_adapter(call)
        self.assertLess((time.monotonic() - start) / 5, 1.0)


class Waiver(Base):
    """NFX-318: a review-gate waiver asks the user (force_ask); agy -p denies a force_ask by itself (NFX-313
    item 5), and --dangerously-skip-permissions, which skips it, turns it into a deny."""

    def answer(self, command, wrapper_args=(), under_agy=True):
        """The adapter's answer, run from a parent process named agy (a shell script running python) whose command line
        carries wrapper_args, as agy starts its hooks; under_agy=False runs it with no agy ancestor."""
        call = json.dumps(payload(command, [self.repo]))
        adapter = [sys.executable, "-I", "-B", os.path.join(self.hooks, "agy_gate.py"), "--expect", self.expect()]
        if under_agy:
            # a shell script, not a link to python: macOS framework pythons re-exec under their own name, so ps
            # would never show `agy`; the shell stays a parent and ps shows `/bin/sh .../agy ...`
            agy = os.path.join(self.tmp, "bin", "agy")
            if not os.path.exists(agy):
                os.makedirs(os.path.dirname(agy))
                with open(agy, "w", encoding="utf-8") as f:
                    f.write(f'#!/bin/sh\n"{sys.executable}" "$@"\n')
                os.chmod(agy, 0o755)
            code = ("import subprocess, sys; r = subprocess.run(sys.argv[%d:], input=sys.stdin.read(), text=True, "
                    "capture_output=True); sys.stdout.write(r.stdout)") % (1 + len(wrapper_args))
            argv = ["/bin/sh", agy, "-c", code, *wrapper_args, *adapter]
        else:
            argv = adapter
        r = subprocess.run(argv, input=call, cwd=self.tmp, capture_output=True, text=True, timeout=60, env=CLEAN_ENV)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def test_waiver_gives_force_ask(self):
        gate = os.path.join(self.hooks, "review-gate.py")
        for command in (f'python3 -I -B {gate} --mark --skip "waived"', f"python3 -I -B {gate} --mark --tier-override 1",
                        f'python3 -I -B {gate} --mark --allow-branch "x"', f'python3 -I -B {gate} --mark --via-skip x',
                        f"python3 -I -B {gate} --mark --sk'ip' x", f"python3 -I -B {gate} --mark \\-\\-tier-override 1",
                        f'python3 -I -B {gate} --allow-branch "reason"', f'python3 -I -B {gate} --via-skip "reason"',
                        "python3 ~/.claude/hooks/review-gate.py --mark --sk'ip' x",
                        "python3 ~/.claude/hooks/Review-Gate.py --mark --skip x",  # a disk that ignores case
                        "python3 ~/.claude/hooks/review-gat?.py --tier-override 1", "python3 /tmp/copy.py --allow-branch x",
                        'python3 ~/.claude/hooks/review-gate.py --mark --skip "x"'):  # Claude's copy too
            out = self.answer(command)
            self.assertEqual(out and out["decision"], "force_ask" if os.name != "nt" else "deny", command)
        self.assertIsNone(self.answer(f"python3 -I -B {gate} --mark --findings 0"))

    def test_waiver_denied_under_skip_permissions(self):
        if os.name == "nt":
            self.skipTest("POSIX ps walk")
        gate = os.path.join(self.hooks, "review-gate.py")
        out = self.answer(f'python3 -I -B {gate} --mark --skip "waived"', ("--dangerously-skip-permissions",))
        self.assertEqual(out["decision"], "deny")
        self.assertIn("--dangerously-skip-permissions", out["reason"])

    def test_waiver_denied_when_no_agy_ancestor_is_found(self):
        """Fail closed: a hook whose parents never reach the agy CLI (a container where agy is pid 1 and
        re-parented, a daemon) cannot tell whether the prompt would be skipped."""
        gate = os.path.join(self.hooks, "review-gate.py")
        out = self.answer(f'python3 -I -B {gate} --mark --skip "waived"', under_agy=False)
        self.assertEqual(out["decision"], "deny")  # the reason depends on what runs the tests further up
        self.assertIn("run the waiver in their own terminal", out["reason"])

    def test_waiver_never_softens_a_deny(self):
        gate = os.path.join(self.hooks, "review-gate.py")
        for command in (f'python3 -I -B {gate} --mark --skip "x" && rm -rf {self.hooks}',
                        'python3 ~/.claude/hooks/review-gate.py --mark --skip x && gh pr create --fill'):
            self.assertEqual(self.answer(command)["decision"], "deny", command)


class TopLevelCwd(Base):
    def test_top_level_cwd_is_checked(self):
        """NFX-313 item 7: agy sends the launch folder as cwd; a PR create there is judged in that repo."""
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        self.init_repo(other, "wrong-branch")
        self.mark()  # self.repo is reviewed; the cwd repo is not
        call = payload("gh pr create --fill", [self.repo])
        self.assertSilent({**call, "toolCall": {"name": "run_command",
                                                "args": {"CommandLine": f"gh pr create --fill --body '{body_line(self.repo)}'"}}})
        call = payload(f"gh pr create --fill --body '{body_line(self.repo)}'", [self.repo])
        self.assertDeny({**call, "cwd": other})

    def test_bad_cwd_fails_closed_for_a_create(self):
        call = payload("gh pr create --fill", [self.repo])
        self.assertDeny({**call, "cwd": 7})
        self.assertDeny({**call, "cwd": os.path.join(self.tmp, "missing")})
        self.assertSilent({**payload("ls", [self.repo]), "cwd": os.path.join(self.tmp, "missing")})


class FailClosed(Base):
    def test_malformed_payloads_are_denied(self):
        for bad in ("", "not json", "[]", "null", "{}",
                    json.dumps({"toolCall": {"name": "run_command"}, "workspacePaths": [self.repo]}),
                    json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": 7}},
                                "workspacePaths": [self.repo]}),
                    json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}}),
                    json.dumps(payload("ls", [])), json.dumps(payload("ls", "not a list")),
                    json.dumps(payload("ls", [self.repo, 3])),
                    json.dumps(payload("ls", [os.path.join(self.tmp, "missing")]))):  # none exists
            self.assertDeny(bad)

    def test_missing_gate_is_denied(self):
        expect = self.expect()
        os.remove(os.path.join(self.hooks, "review-gate.py"))
        r = self.run_adapter(payload("git status", [self.repo]), expect=expect)
        self.assertEqual(json.loads(r.stdout)["decision"], "deny")

    def test_crashing_gate_is_denied(self):
        with open(os.path.join(self.hooks, "review-gate.py"), "w", encoding="utf-8") as f:
            f.write("raise SystemExit(1)\n")
        self.assertDeny(payload("git status", [self.repo]))


class SingleCodePath(Base):
    def test_adapter_calls_the_check_entry(self):
        """The adapter hands the command to `review-gate.py check`, the entry every adapter shares."""
        record = os.path.join(self.tmp, "args.json")
        with open(os.path.join(self.hooks, "review-gate.py"), "w", encoding="utf-8") as f:
            f.write("import json, sys\n"
                    f"json.dump(sys.argv[1:], open({record!r}, 'w'))\n")
        self.assertSilent(payload("gh pr create --fill", [self.repo]))
        with open(record, encoding="utf-8") as f:
            args = json.load(f)
        self.assertEqual(args[:-2], ["check", "--cwd", self.repo, "--command", "gh pr create --fill",
                                     "--tool", "Bash", "--allow-non-repo"])
        self.assertEqual(args[-2], "--budget")  # what is left of the adapter's deadline, less a second
        self.assertTrue(0 < float(args[-1]) < 25, args[-1])


if __name__ == "__main__":
    unittest.main()
