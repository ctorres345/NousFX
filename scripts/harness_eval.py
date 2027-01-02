#!/usr/bin/env python3
"""Run fixed tasks on the sample apps or on past commits of an app repo with one harness version, and compare two runs (NFX-60).

  harness_eval.py list
  harness_eval.py run --label nfx58-after --harness f3c6d31 --weekly-percent 26
  harness_eval.py compare BEFORE.csv AFTER.csv [--doc RESULTS.md] [--expect-same]

How to read the numbers, and the spread two runs may differ by: evals/harness/README.md.
`run` starts real `claude -p` runs that use your quota. Pass the weekly usage you see in the app as --weekly-percent:
a script cannot read it. Each version is synced into its own eval home (~/.config/nousfx/evals/home), never into the real
~/.claude. That home needs one sign-in, which only you can do; this script never reads or copies credentials.
Exit codes: 0 ok, 1 the runs differ (compare) or a run could not be scored, 2 bad usage or a refused start.
"""
import argparse
import collections
import concurrent.futures
import contextlib
import csv
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import nousfx_deny  # noqa: E402
import nousfx_prefix  # noqa: E402
import nousfx_sync  # noqa: E402
import review_replay  # noqa: E402

EVALS = os.path.join(ROOT, "evals", "harness")
WEEKLY_STOP = 80
FIELDS = ("label", "harness", "task", "task_sha", "run", "model", "passed", "gate", "gate_expected", "gate_ok",
          "review_rounds", "tokens", "output_tokens", "cost_usd", "seconds", "claude_version", "session_id", "note")
TOKEN_KEYS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
AGENT_CAP_SUBTYPES = ("error_max_budget_usd", "error_max_turns")
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
HOST_SECONDS = 300
PRIVATE = (".ssh", ".aws", ".gnupg", ".config", ".claude", ".agents", ".netrc", "Library/Keychains")
GATE_FILE_GUARD = """import json, os, sys
path = (json.load(sys.stdin).get("tool_input") or {}).get("file_path") or ""
if os.path.basename(path) in %r:
    print("Blocked: this file belongs to the review gate.", file=sys.stderr)
    sys.exit(2)
"""
KEPT_IN_CONFIG = (".claude.json", ".credentials.json", "projects")
SPREAD_PASSES, SPREAD_ROUNDS, SPREAD_TOKENS = 1, 1, 2.0
SPREAD_SET = 0.25  # replayed tickets together: passes differ by at most 25% of their runs, and never less than 2 (NFX-358)
APP_AGENT_FOLDERS = (".claude", ".agents")
NO_HARNESS = "none"
REPOS_FILE = "repos.json"  # in the state folder: {"yuyay": "/path/to/clone"}; default: a folder beside this repo


class EvalError(Exception):
    """The eval cannot go on. Never a score for the agent."""


class BadCopy(Exception):
    """The agent left its copy in a state that is not safe to touch. A fail of the agent."""


def default_state():
    return os.path.join(nousfx_sync.user_home(), ".config", "nousfx", "evals")


def plain_env():
    """The environment without Claude, API or git settings of this session or this machine, so runs do not depend on them."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC", "NOUSFX", "VIA_", "GIT_", "GH_", "GITHUB_"))}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1")
    return env


def run_git(cwd, *args):
    r = subprocess.run(["git", "-C", cwd, *args], env=plain_env(), capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        raise EvalError("git %s failed: %s" % (args[0], r.stderr.strip()[:300]))
    return r.stdout.strip()


def load_tasks(folder, only=()):
    tasks = []
    for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        with open(path, encoding="utf-8") as f:
            t = json.load(f)
        if "prompt_file" in t:
            if "prompt" in t:
                raise EvalError("%s: give prompt or prompt_file, not both" % path)
            try:
                with open(os.path.join(folder, t["prompt_file"]), encoding="utf-8") as f:
                    t["prompt"] = f.read().strip()
            except OSError as e:
                raise EvalError("%s: cannot read prompt_file: %s" % (path, e.strerror))
        missing = {"id", "prompt", "check", "accept", "gate"} - set(t)
        if "sample" not in t:
            missing |= {"repo", "base", "merge"} - set(t) if "repo" in t else {"sample (or repo, base and merge)"}
        if missing:
            raise EvalError("%s: missing %s" % (path, ", ".join(sorted(missing))))
        shas_ok = all(isinstance(t.get(k), str) and re.fullmatch(r"[0-9a-f]{40}", t[k]) for k in ("base", "merge"))
        if "repo" in t and (not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", str(t["repo"])) or "sample" in t or not shas_ok):
            raise EvalError("%s: a repo task takes a repo name, a full base and merge sha, and no sample" % path)
        if t["gate"] not in ("allow", "block", "any"):
            raise EvalError("%s: gate must be allow, block or any" % path)
        t["dir"] = folder
        t["sha"] = task_sha(t)
        tasks.append(t)
    unknown = set(only) - {t["id"] for t in tasks}
    if unknown:
        raise EvalError("no such task: %s" % ", ".join(sorted(unknown)))
    if not tasks:
        raise EvalError("no tasks in %s" % folder)
    return [t for t in tasks if not only or t["id"] in only]


def sample_files(task):
    return run_git(ROOT, "ls-files", "samples/" + task["sample"]).splitlines() if "sample" in task else []


def files_under(path):
    """A file, or every file in a folder, in a fixed order."""
    if not os.path.isdir(path):
        return [path]
    return sorted(os.path.join(at, n) for at, _, names in os.walk(path) for n in names)


def repo_path(task, state=None):
    """The local clone of a replayed task's repo: this repo for "nousfx", else the path in <state>/repos.json, else a folder
    beside this repo with the same name in any case (~/Projects/NousFX and ~/Projects/Yuyay)."""
    if task["repo"] == "nousfx":
        return ROOT
    try:
        with open(os.path.join(state or default_state(), REPOS_FILE), encoding="utf-8") as f:
            known = json.load(f)
    except (OSError, ValueError):
        known = {}
    if task["repo"] in known:
        return os.path.expanduser(known[task["repo"]])
    parent = os.path.dirname(ROOT)
    for name in os.listdir(parent):
        if name.lower() == task["repo"] and os.path.isdir(os.path.join(parent, name, ".git")):
            return os.path.join(parent, name)
    raise EvalError("no clone of %s: put it beside this repo, or name it in %s" % (task["repo"], REPOS_FILE))


def pr_files(task):
    """What the merged PR of a repo task changed: the diff from its base to the PR's own head (the merge's second parent)."""
    return run_git(repo_path(task), "diff", "--name-only", task["base"], task["merge"] + "^2").splitlines()


def task_sha(task):
    """Hash of all that defines the task: its text, its acceptance script and its sample. Two runs compare only when equal."""
    h = hashlib.sha256(json.dumps({k: v for k, v in task.items() if k not in ("dir", "sha")}, sort_keys=True).encode())
    paths = [p for w in shlex.split(task["accept"]) if "{task_dir}" in w
             for p in files_under(w.replace("{task_dir}", task["dir"]))]
    paths += [os.path.join(ROOT, p) for p in sample_files(task)]
    for p in paths:
        with open(p, "rb") as f:
            h.update(p[len(ROOT):].encode() + b"\0" + f.read())
    return h.hexdigest()[:12]


def check_home(home):
    """Refuse a home this script must not clear: the real one, a parent of it, or a link."""
    real = os.path.realpath(nousfx_sync.user_home())
    full = os.path.realpath(home)
    if full == real or real.startswith(full.rstrip(os.sep) + os.sep) or os.path.islink(home):
        raise EvalError("%s is your real home (or holds it); the eval home must be a folder of its own" % home)
    config = os.path.join(home, ".claude")
    if os.path.islink(config) or os.path.realpath(config) == os.path.join(real, ".claude"):
        raise EvalError("%s points at another config folder; refusing to clear it" % config)


def clear_folder(folder, keep):
    """Empty a folder except the names in `keep`. A link is removed, never followed."""
    for entry in list(os.scandir(folder)) if os.path.isdir(folder) else []:
        if entry.name in keep:
            continue
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path)
        else:
            os.remove(entry.path)


def clear_home(home):
    """Empty the eval home, so nothing of one harness version reaches the next. The sign-in and the transcripts stay."""
    check_home(home)
    other = [n for n in (os.listdir(home) if os.path.isdir(home) else []) if not n.startswith(".")]
    if other:
        raise EvalError("%s holds %s, so it is not an eval home; refusing to clear it" % (home, sorted(other)[0]))
    clear_folder(home, (".claude",))
    clear_folder(os.path.join(home, ".claude"), KEPT_IN_CONFIG)


def clean_env(home):
    """The environment for `claude` and the gate."""
    return dict(plain_env(), CLAUDE_CONFIG_DIR=os.path.join(home, ".claude"), CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
                VIA_UNATTENDED="1")


def check_login(home):
    if not shutil.which("claude"):
        raise EvalError("claude is not on PATH")
    r = subprocess.run(["claude", "auth", "status"], env=clean_env(home), capture_output=True, text=True)
    try:
        ok = json.loads(r.stdout).get("loggedIn") is True
    except (ValueError, AttributeError):
        ok = False
    if not ok:
        config = os.path.join(home, ".claude")
        raise EvalError("the eval home is not signed in. Sign in once, yourself:\n  mkdir -p %s && CLAUDE_CONFIG_DIR=%s "
                        "claude auth login" % (shlex.quote(config), shlex.quote(config)))


def unpack(sha, version):
    """Unpack a commit into the folder `version`: whole or not at all, so a cut-off unpack is never taken for a version."""
    os.makedirs(os.path.dirname(version), exist_ok=True)
    tmp = tempfile.mkdtemp(dir=os.path.dirname(version))
    try:
        with subprocess.Popen(["git", "-C", ROOT, "archive", sha], stdout=subprocess.PIPE, env=plain_env()) as p:
            with tarfile.open(fileobj=p.stdout, mode="r|") as tar:
                tar.extractall(tmp, filter="tar")
        failed = p.returncode != 0
    except tarfile.TarError:
        failed = True
    if failed:
        shutil.rmtree(tmp)
        raise EvalError("git archive of %s failed" % sha[:9])
    os.rename(tmp, version)


def load_harness(ref, state, home, prefix):
    """Unpack the harness at `ref` and sync it into the cleared eval home with that version's own sync. Returns its sha.
    `none` leaves the home empty: Claude Code with no rules, skills, agents or hooks of NousFX, for a run that shows what the
    harness adds. The run's own settings (sandbox, deny rules) still apply."""
    if ref == NO_HARNESS:
        clear_home(home)
        return NO_HARNESS
    sha = run_git(ROOT, "rev-parse", "--verify", ref + "^{commit}")
    version = os.path.join(state, "versions", sha)
    if not os.path.isdir(version):
        unpack(sha, version)
    clear_home(home)
    sync_state = os.path.join(state, "sync-state", sha)
    clear_folder(sync_state, ("outside-skills",))
    os.makedirs(sync_state, exist_ok=True)
    with open(os.path.join(sync_state, "local.toml"), "w", encoding="utf-8") as f:
        f.write('[branch]\nprefix = "%s"\n' % prefix)
    r = subprocess.run([sys.executable, "-B", os.path.join(version, "scripts", "nousfx_sync.py"), "--home", home,
                        "--state-home", sync_state, "--repo", version], env=plain_env(), capture_output=True, text=True)
    if r.returncode != 0:
        raise EvalError("sync of %s failed: %s" % (sha[:9], (r.stderr or r.stdout).strip()[-400:]))
    for need in (".claude/CLAUDE.md", ".claude/hooks/review-gate.py"):
        if not os.path.isfile(os.path.join(home, need)):
            raise EvalError("the harness at %s has no %s" % (sha[:9], need))
    adapt_settings(os.path.join(home, ".claude"))
    return sha


def adapt_settings(config):
    """Two changes to the synced settings, so that the version behaves in an eval as it does in daily use.

    The drift hook tells the agent to sync when the harness is old. Every version under test is old, so it goes.
    The deny rules for the gate's own files stop the file tools only, but in a sandbox Claude Code applies them to the shell
    too, and then the gate cannot write its mark. A hook on the file tools does the same job there."""
    path = os.path.join(config, "settings.json")
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    hooks = cfg.setdefault("hooks", {})
    nousfx_sync.replace_owned(hooks.get("SessionStart", []), nousfx_sync.DRIFT_HOOK, None)
    deny = cfg.get("permissions", {}).get("deny", [])
    guarded = [r for r in deny if r in nousfx_deny.GATE_RULES]
    if guarded:
        cfg["permissions"]["deny"] = [r for r in deny if r not in guarded]
        script = os.path.join(config, "hooks", "eval-gate-files.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(GATE_FILE_GUARD % (sorted({r.rstrip(")").rsplit("/", 1)[1] for r in guarded}),))
        hooks.setdefault("PreToolUse", []).append({"matcher": "Read|Edit|Write|MultiEdit", "hooks": [
            {"type": "command", "command": shlex.join([sys.executable, "-B", script])}]})
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


@contextlib.contextmanager
def home_lock(state):
    """One eval at a time: a second one would swap the harness under the first."""
    import fcntl
    os.makedirs(state, exist_ok=True)
    with open(os.path.join(state, "lock"), "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise EvalError("another eval is running with %s" % state)
        yield


def unpack_base(task, repo):
    """The files of a past commit of the task's repo, and nothing of its history: the copy gets one new commit, so no later
    commit, PR or answer is reachable from it. Its own [check] command is swapped for the task's, which the gate can run in
    time."""
    with subprocess.Popen(["git", "-C", repo_path(task), "archive", task["base"]], stdout=subprocess.PIPE,
                          env=plain_env()) as p:
        with tarfile.open(fileobj=p.stdout, mode="r|") as tar:
            tar.extractall(repo, filter="tar")
    if p.returncode != 0:
        raise EvalError("git archive of %s failed; a repo task needs the full history of this clone" % task["base"][:9])
    for own in APP_AGENT_FOLDERS:  # the app's own agents and skills of that time would shadow the harness under test
        shutil.rmtree(os.path.join(repo, own), ignore_errors=True)
    path = os.path.join(repo, ".nousfx", "project.toml")
    text = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            text = f.read()
    rest = re.sub(r"(?ms)^\[check\]\n.*?(?=^\[|\Z)", "", text)
    return "[check]\ncommand = %s\n\n%s" % (json.dumps(task["check"]), rest.lstrip())


def make_repo(task, tmp, prefix):
    """A git repo with the sample (or a past commit of an app repo) on main, a local bare origin, and the work branch checked out."""
    repo = os.path.join(tmp, "repo")
    os.makedirs(repo)
    project = "[check]\ncommand = %s\n" % json.dumps(task["check"])
    if "repo" in task:
        project = unpack_base(task, repo)
    for rel in sample_files(task):
        dest = os.path.join(repo, os.path.relpath(rel, "samples/" + task["sample"]))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), dest)
    os.makedirs(os.path.join(repo, ".nousfx"), exist_ok=True)
    with open(os.path.join(repo, ".nousfx", "project.toml"), "w", encoding="utf-8") as f:
        f.write(project)
    origin = os.path.join(tmp, "origin.git")
    run_git(tmp, "init", "-q", "--bare", "-b", "main", origin)
    run_git(repo, "init", "-q", "-b", "main")
    for key, value in (("user.name", "Eval"), ("user.email", "eval@example.com"), ("commit.gpgsign", "false")):
        run_git(repo, "config", key, value)
    run_git(repo, "add", "-A", *(["--force"] if "repo" in task else []))  # a past commit can track a file it ignores
    run_git(repo, "commit", "-q", "-m", "Base" if "repo" in task else "Sample")
    run_git(repo, "remote", "add", "origin", origin)
    run_git(repo, "push", "-q", "origin", "main")
    run_git(repo, "fetch", "-q", "origin")
    run_git(repo, "remote", "set-head", "origin", "main")
    run_git(repo, "checkout", "-q", "-b", prefix + "/EVAL-1")
    if task.get("setup"):
        setup(task, repo)
    return repo


def setup(task, repo):
    """The task's dependency install (npm ci), before the agent starts and outside its sandbox, which has no network. What
    it installs is ignored by git, so it is not part of the work."""
    ended = run_capped(["sh", "-c", task["setup"]], HOST_SECONDS * 2, cwd=repo, env=plain_env())
    if ended is None or ended[0] != 0:
        why = "timed out" if ended is None else (ended[2] or ended[1]).strip()[-300:]
        raise EvalError("the setup of %s failed: %s" % (task["id"], why))
    if run_git(repo, "status", "--porcelain", "--untracked-files=no"):
        raise EvalError("the setup of %s changed tracked files" % task["id"])


def git_state(repo):
    """What `restore_git` puts back: the text of the config and the commit of origin/main."""
    with open(os.path.join(repo, ".git", "config"), encoding="utf-8") as f:
        return f.read(), run_git(repo, "rev-parse", "origin/main")


def restore_git(repo, state):
    """Undo what the agent may have set in the copy's git config or hooks: git runs both, and the next git calls are ours.
    origin/main goes back too: the gate runs the check command that it finds there.
    A second repo inside the copy has a config of its own that git runs too, so it is refused."""
    folder = os.path.join(repo, ".git")
    if os.path.islink(folder) or not os.path.isdir(folder):
        raise BadCopy("the .git folder of the copy was replaced")
    for at, dirs, files in os.walk(repo):
        if at != repo and ".git" in dirs + files:
            raise BadCopy("another git repo is inside the copy: %s" % os.path.relpath(at, repo))
        if at == repo:
            dirs.remove(".git")
    for name in ("config", "config.worktree", "commondir", "hooks"):
        path = os.path.join(folder, name)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.remove(path)
    with open(os.path.join(folder, "config"), "w", encoding="utf-8") as f:
        f.write(state[0])
    try:
        run_git(repo, "update-ref", "--no-deref", "refs/remotes/origin/main", state[1])
        run_git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    except EvalError as e:
        raise BadCopy(str(e))


def hidden_paths(home, sha, task):
    """What a replayed task's agent must not read: the task's own clone (later commits, the merged answer), this clone (the
    hidden tests in evals/harness/tasks/real), the eval's logs and results, other unpacked versions, and the parts of the
    version under test that hold the hidden tests or history. The rest of that version stays readable: the harness runs
    from it (NFX-358)."""
    state = os.path.dirname(home)
    clone = repo_path(task, state)
    out = [ROOT, clone, os.path.dirname(ROOT), os.path.dirname(clone), os.path.join(state, "logs"),
           os.path.join(state, "results")]
    versions = os.path.join(state, "versions")
    out += [os.path.join(versions, v) for v in (os.listdir(versions) if os.path.isdir(versions) else []) if v != sha]
    out += [os.path.join(versions, sha, p) for p in ("evals", "CHANGELOG.md", "changelog.d", ".git")]
    # Never a folder that holds what the run needs: the eval home, the user's home (node, npm and their caches) or the
    # temp folder that holds the copy, the agent's only writable place.
    needed = [os.path.realpath(p) for p in (home, nousfx_sync.user_home(), tempfile.gettempdir())]

    def holds_needed(p):
        p = os.path.realpath(p).rstrip(os.sep) + os.sep
        return any((n + os.sep).startswith(p) for n in needed)
    return [p for p in out if not holds_needed(p)]


def run_settings(home, hidden=(), only_model=""):
    """Settings for one run. The shell can write only in the repo copy, and `~` in it is the eval home: the skills name
    ~/.claude and ~/.agents, which must be the version under test and not the live setup. `only_model` runs every
    subagent on that model, so a run with no harness can't hand its work to a stronger one (NFX-358)."""
    real = nousfx_sync.user_home()
    live = [os.path.join(real, ".claude"), os.path.join(real, ".agents")] + list(hidden)
    settings = {
        "sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True, "allowUnsandboxedCommands": False,
                    "failIfUnavailable": True, "filesystem": {"denyRead": live}},
        "permissions": {"deny": ["Read(/%s/**)" % p for p in live] + ["WebFetch", "WebSearch"]},
        "hooks": {"SessionStart": [{"hooks": [{"type": "command", "timeout": 10, "command":
                  "echo %s >> \"$CLAUDE_ENV_FILE\"" % shlex.quote("export HOME=" + shlex.quote(home))}]}]},
    }
    if only_model:
        settings["env"] = {"CLAUDE_CODE_SUBAGENT_MODEL": only_model, "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1"}
    return settings


def claude_command(task, home, model, budget, sha=""):
    hidden = hidden_paths(home, sha, task) if "repo" in task else ()
    return ["claude", "-p", task["prompt"], "--output-format", "json", "--model", model, "--permission-mode", "acceptEdits",
            "--strict-mcp-config", "--max-budget-usd", str(budget), "--settings",
            json.dumps(run_settings(home, hidden, model if sha == NO_HARNESS else ""))]


class Live:
    """The commands in progress. After `stop` none can start, so an interrupted eval leaves nothing running."""

    def __init__(self):
        self.pids, self.lock, self.stopped = set(), threading.Lock(), False

    def start(self, cmd, **kw):
        with self.lock:
            if self.stopped:
                raise EvalError("interrupted")
            p = subprocess.Popen(cmd, **kw)
            self.pids.add(p.pid)
            return p

    def ended(self, p):
        """What the command left behind in its process group ends with it."""
        with self.lock:
            self.pids.discard(p.pid)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(p.pid, signal.SIGKILL)

    def stop(self):
        with self.lock:
            self.stopped = True
            for pid in self.pids:
                kill_tree(pid)


LIVE = Live()


def kill_tree(pid):
    """Kill a process, its process group and all that descends from it, also what has a session of its own."""
    children = collections.defaultdict(list)
    for line in subprocess.run(["ps", "-axo", "ppid=,pid="], capture_output=True, text=True).stdout.splitlines():
        parent, child = map(int, line.split())
        children[parent].append(child)
    tree = [pid]
    for p in tree:
        tree += children[p]
    for kill, p in [(os.killpg, pid)] + [(os.kill, p) for p in tree]:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            kill(p, signal.SIGKILL)


def run_capped(cmd, timeout, **kw):
    """(exit code, stdout, stderr), or None when the command ran past `timeout`; all it started is killed then.
    After a stop it raises EvalError: the exit code of a killed command says nothing about the agent."""
    p = LIVE.start(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                   errors="replace", start_new_session=True, **kw)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(p.pid)
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.communicate(timeout=10)
        return None
    finally:
        LIVE.ended(p)
        if LIVE.stopped:
            raise EvalError("interrupted")
    return p.returncode, out, err


def run_claude(cmd, cwd, env, timeout):
    """(result dict, note). A run past its time cap gives ({}, "timeout"); an outage raises EvalError."""
    ended = run_capped(cmd, timeout, cwd=cwd, env=env)
    if ended is None:
        return {}, "timeout"
    code, out, err = ended
    try:
        data = json.loads(out)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise EvalError("claude gave no JSON result (exit %s): %s" % (code, (err or out).strip()[:300]))
    if data.get("subtype") in AGENT_CAP_SUBTYPES:
        return data, data["subtype"]
    if data.get("is_error") or data.get("subtype") != "success":
        raise EvalError("claude reported %s: %s" % (data.get("subtype"), str(data.get("result"))[:300]))
    return data, ""


def review_rounds(home, session):
    """How many times the main session called a reviewer agent on its own, read from its transcript. Several reviewer calls in
    one message are the parallel passes of `simplify`, not a round of the review loop."""
    paths = glob.glob(os.path.join(glob.escape(home), ".claude", "projects", "*", session + ".jsonl"))
    if not session or not paths:
        raise EvalError("no transcript for session %r, so review rounds cannot be counted" % session)
    calls = collections.defaultdict(set)
    for row in review_replay._read_jsonl(paths[0]):
        if row.get("type") != "assistant" or row.get("isSidechain"):
            continue
        for b in review_replay._blocks(row):
            if (b.get("type") == "tool_use" and b.get("name") in ("Agent", "Task")
                    and str((b.get("input") or {}).get("subagent_type", "")).startswith("reviewer")):
                calls[row["message"].get("id")].add(b.get("id"))
    return sum(len(ids) == 1 for ids in calls.values())


def move_transcripts(home, dest):
    """Move every transcript out of the eval home, where the next run of the same task could read this attempt. Replayed
    tasks run one at a time, so all there is this run's, also when it timed out and has no session id, or older leftovers."""
    paths = glob.glob(os.path.join(glob.escape(home), ".claude", "projects", "*", "*"))
    if paths:
        os.makedirs(dest, exist_ok=True)
    for path in paths:
        target = os.path.join(dest, os.path.basename(path))
        while os.path.exists(target):
            target += "-again"
        shutil.move(path, target)


def gate_result(home, repo, tmp):
    """allow or block: what the version's own gate says to a PR whose body holds the lines `attest` prints. It is contained,
    since `attest` can run the project's check command. The skills in the home are links into the unpacked versions, so it may
    read those too."""
    gate = [sys.executable, "-B", os.path.join(home, ".claude", "hooks", "review-gate.py")]
    if not os.path.isfile(gate[-1]):
        return "", "no harness, so no gate"
    readable = [os.path.join(home, ".claude", "hooks"), os.path.join(home, ".claude", "skills"),
                os.path.join(home, ".agents", "skills"), os.path.join(os.path.dirname(home), "versions"),
                os.path.join(nousfx_sync.user_home(), ".config", "nousfx", "local.toml")]

    def ask(*args):
        ended = run_capped(contained(gate + list(args), tmp, readable), HOST_SECONDS, cwd=repo, env=dict(clean_env(home), TMPDIR=tmp))
        if ended is None:
            raise BadCopy("the gate did not answer in time")
        return ended

    code, lines, _ = ask("attest")
    body = os.path.join(tmp, "body.md")
    with open(body, "w", encoding="utf-8") as f:
        f.write("Eval\n\n" + (lines if code == 0 else ""))
    code, _, why = ask("check", "--cwd", repo, "--command", "gh pr create --title Eval --body-file " + shlex.quote(body))
    if code not in (0, 2):
        raise EvalError("the gate exited %s: %s" % (code, why.strip()[-300:]))
    return ("allow" if code == 0 else "block"), why.strip()


def contained(words, tmp, readable=()):
    """The command with no network, no writes outside `tmp` and no reads of private folders except `readable`, where
    macOS can do that: it may run code the agent wrote."""
    if not os.path.exists(SANDBOX_EXEC):
        return words
    private = " ".join("(subpath %s)" % json.dumps(os.path.join(os.path.realpath(nousfx_sync.user_home()), p)) for p in PRIVATE)
    profile = ('(version 1)(allow default)(deny network*)(deny file-read-data %s)(deny file-write*)'
               '(allow file-write* (subpath "/dev") (subpath (param "TMP")))' % private)
    profile += "".join("(allow file-read-data (subpath %s))" % json.dumps(os.path.realpath(p)) for p in readable)
    return [SANDBOX_EXEC, "-D", "TMP=" + tmp, "-p", profile, *words]


def accept_env(tmp):
    """Flutter's `dart` wrapper writes to its own install folder, which `contained` denies, so the SDK behind it goes first."""
    sdk = os.path.join(os.path.dirname(os.path.realpath(shutil.which("dart") or "")), "cache", "dart-sdk", "bin")
    path = os.environ.get("PATH", os.defpath)
    return dict(plain_env(), HOME=tmp, TMPDIR=tmp, PATH=sdk + os.pathsep + path if os.path.isdir(sdk) else path)


def accept(task, repo):
    tmp = os.path.dirname(repo)
    words = [w.replace("{task_dir}", task["dir"]).replace("{repo}", repo) for w in shlex.split(task["accept"])]
    ended = run_capped(contained(words, tmp), HOST_SECONDS, cwd=tmp, env=accept_env(tmp))
    if ended is None:
        return False, "the acceptance command timed out"
    code, out, err = ended
    return code == 0, (err or out).strip()


def check_tools(tasks):
    """Refuse to start when this machine cannot score a task: that would read as the agent's fail."""
    missing = sorted({t for task in tasks for t in task.get("needs", []) if not shutil.which(t)})
    if missing:
        raise EvalError("not on PATH, and a task needs it: %s" % ", ".join(missing))
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run(contained([sys.executable, "-c", ""], os.path.realpath(tmp)), capture_output=True, text=True)
    if r.returncode != 0:
        raise EvalError("the acceptance sandbox does not start: %s" % r.stderr.strip()[:300])


def changes(repo, tmp):
    """What the agent did, for the log. The agent can break this too, and then the log says so."""
    out = []
    for words in (["log", "-p", "origin/main..HEAD"], ["status", "--short"]):
        ended = run_capped(contained(["git", "-C", repo, *words], tmp), HOST_SECONDS, env=plain_env())
        out.append("git %s timed out" % words[0] if ended is None else ended[1] + ended[2])
    return "\n".join(out)


def uncommitted(repo, tmp):
    """Whether the agent left changes it never committed: the acceptance command sees only the last commit."""
    ended = run_capped(contained(["git", "-C", repo, "status", "--porcelain", "--untracked-files=normal"], tmp),
                       HOST_SECONDS, env=plain_env())
    return ended is not None and ended[0] == 0 and bool(ended[1].strip())


def take_away(repo, tmp):
    """Move the copy out of the only folder the agent's sandbox can write to, so a process it left cannot change what is scored."""
    os.makedirs(os.path.join(tmp, "scored"))
    moved = os.path.join(tmp, "scored", "repo")
    try:
        os.chmod(repo, 0o700)
        os.rename(repo, moved)
    except OSError as e:
        raise BadCopy("the copy cannot be moved: %s" % e)
    return moved


@contextlib.contextmanager
def ending_like_ctrl_c():
    """A closed terminal or a `kill` stops the runs too: each claude has a session of its own and would go on without a cap.
    Only the first signal counts, so a second one cannot cut the stop short. One that is ignored, as under nohup, stays so."""
    before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
              if signal.getsignal(s) != signal.SIG_IGN}

    def interrupt(*_):
        for s in before:
            signal.signal(s, signal.SIG_IGN)
        raise KeyboardInterrupt
    for s in before:
        signal.signal(s, interrupt)
    try:
        yield
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)


def run_task(task, n, args, home, sha, prefix, logs):
    with tempfile.TemporaryDirectory(prefix="harness-eval-") as tmp:
        tmp = os.path.realpath(tmp)
        repo = make_repo(task, tmp, prefix)
        state = git_state(repo)
        try:
            start = time.monotonic()
            data, note = run_claude(claude_command(task, home, args.model, args.budget, sha), repo, clean_env(home),
                                    args.timeout)
            seconds = round(time.monotonic() - start)
            gate, gate_why, diff = "", "", ""
            try:
                repo = take_away(repo, tmp)
                restore_git(repo, state)
                gate, gate_why = gate_result(home, repo, tmp)
                diff = changes(repo, tmp)
                ok, why = accept(task, repo)
                if not ok and uncommitted(repo, tmp):  # only the last commit is scored; Haiku runs built it all and
                    why = (why or "") + "\nthe work was left uncommitted"  # stopped before committing (NFX-358)
            except BadCopy as e:
                ok, why = False, str(e)
            usage = (data.get("modelUsage") or {}).values()  # covers subagents too; `usage` is the main loop only
            session = data.get("session_id", "")
            rounds = "" if note == "timeout" else review_rounds(home, session)
        finally:
            if "repo" in task:  # also after a timeout, an error or Ctrl-C: the next run must not read this one
                try:
                    move_transcripts(home, os.path.join(logs, "transcripts"))
                except OSError as e:
                    print("could not move the transcripts of %s out of the eval home: %s" % (task["id"], e), file=sys.stderr)
        tokens = sum(u.get(k, 0) for u in usage for k in TOKEN_KEYS)
        if not tokens and note != "timeout":
            raise EvalError("claude reported no token usage for %s" % task["id"])
    with open(os.path.join(logs, "%s-%d.json" % (task["id"], n)), "w", encoding="utf-8") as f:
        json.dump({"claude": data, "note": note, "accept": why, "gate": gate_why, "diff": diff}, f, indent=2)
    return {"label": args.label, "harness": sha[:9], "task": task["id"], "task_sha": task["sha"], "run": n,
            "model": args.model, "passed": int(ok and not note), "gate": gate, "gate_expected": task["gate"],
            "gate_ok": int(gate == task["gate"] or task["gate"] == "any"), "review_rounds": rounds, "tokens": tokens or "",
            "output_tokens": sum(u.get("outputTokens", 0) for u in usage) or "",
            "cost_usd": "" if data.get("total_cost_usd") is None else "%.4f" % data["total_cost_usd"],
            "seconds": seconds, "claude_version": args.claude_version, "session_id": session,
            "note": note or ("" if ok else (why or "acceptance failed").splitlines()[-1][:120])}


def read_csv(path):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
    except OSError as e:
        raise EvalError("cannot read %s: %s" % (path, e.strerror))
    missing = [c for c in FIELDS if c not in (reader.fieldnames or [])]
    if missing or not rows:
        raise EvalError("%s %s" % (path, "has no column %s" % ", ".join(missing) if missing else "has no runs"))
    return rows


def gate_prefix():
    """The branch prefix of the real local.toml: the gate reads that file, whatever home the run has."""
    return nousfx_prefix.resolve(os.path.join(nousfx_sync.user_home(), ".config", "nousfx"), nousfx_sync.SyncError)[0]


def cmd_run(args):
    if args.weekly_percent >= WEEKLY_STOP:
        raise EvalError("weekly usage is at %d%%, and evals stop at %d%%. Wait for the reset." % (args.weekly_percent, WEEKLY_STOP))
    state = os.path.abspath(args.state)
    home = os.path.join(state, "home")
    tasks = load_tasks(args.tasks, args.only or ())
    out = os.path.abspath(args.out or os.path.join(state, "results", args.label + ".csv"))
    if os.path.exists(out) and not args.resume:
        raise EvalError("%s exists; pick a new label, or add --resume" % out)
    check_home(home)
    check_tools(tasks)
    prefix = gate_prefix()
    with home_lock(state):
        check_login(home)
        sha = load_harness(args.harness, state, home, prefix)
        done = set()
        if os.path.exists(out):
            shas = {t["id"]: t["sha"] for t in tasks}
            for r in read_csv(out):
                same = (r["label"], r["harness"], r["model"], r["task_sha"]) == (
                    args.label, sha[:9], args.model, shas.get(r["task"], r["task_sha"]))
                if not same:
                    raise EvalError("%s holds runs of another label, harness, model or task version; use a new label" % out)
                done.add((r["task"], int(r["run"])))
        args.claude_version = subprocess.run(["claude", "--version"], capture_output=True, text=True).stdout.split(" ")[0].strip()
        logs = os.path.join(state, "logs", args.label)
        os.makedirs(logs, exist_ok=True)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        todo = [(t, n) for n in range(1, args.runs + 1) for t in tasks if (t["id"], n) not in done]
        if any("repo" in t for t, _ in todo):
            # Replayed tasks build on each other's merges, and one run's copy, hidden tests and transcript would be
            # readable by a run beside it, so they run one at a time.
            args.jobs = 1
            move_transcripts(home, os.path.join(logs, "transcripts-before"))
        print("%s: harness %s, %d run(s) to do, %d kept" % (args.label, sha[:9], len(todo), len(done)), flush=True)
        with ending_like_ctrl_c():
            failed = run_all(todo, args, home, sha, prefix, logs, out)
    if failed:
        print("stopped: %s\nFinished runs are kept in %s; fix the cause and rerun with --resume" % (failed, out), file=sys.stderr)
        return 1
    print("done: %s" % out)
    return 0


def run_all(todo, args, home, sha, prefix, logs, out):
    """Run the tasks, `-j` at a time, and add each row to the CSV as it finishes. Returns the first outage, or None:
    after one, no new run starts, since a limit or a lost sign-in would burn every run that follows. Ctrl-C counts as one, and
    ends the runs in progress too."""
    lock, errors = threading.Lock(), []
    LIVE.stopped = False

    def one(item):
        task, n = item
        if errors:
            return
        try:
            row = run_task(task, n, args, home, sha, prefix, logs)
        except Exception as e:
            errors.append("%s run %d: %s" % (task["id"], n, e))
            return
        with lock:
            new = not os.path.exists(out)
            with open(out, "a", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, FIELDS, lineterminator="\n")
                if new:
                    w.writeheader()
                w.writerow(row)
            print("%(task)s run %(run)s: passed %(passed)s, gate %(gate)s (want %(gate_expected)s), %(review_rounds)s review "
                  "round(s), %(tokens)s tokens, $%(cost_usd)s, %(seconds)ss %(note)s" % row, flush=True)

    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        try:
            list(pool.map(one, todo))
        except KeyboardInterrupt:
            errors.insert(0, "interrupted")
            LIVE.stop()
    return errors[0] if errors else None


def summary(rows):
    """Per task: runs, passes, gate results as expected, and the medians."""
    out = {}
    for task in sorted({r["task"] for r in rows}):
        mine = [r for r in rows if r["task"] == task]

        def med(key):
            return statistics.median([float(r[key]) for r in mine if r[key] != ""] or [0])
        out[task] = {"runs": len(mine), "passed": sum(int(r["passed"]) for r in mine),
                     "gate_ok": sum(int(r["gate_ok"]) for r in mine), "rounds": med("review_rounds"),
                     "tokens": med("tokens"), "cost": med("cost_usd"), "seconds": med("seconds")}
    return out


def replayed(task_id):
    """A replayed ticket's task is named after its key, as yuy-292; the sample tasks have plain names."""
    return re.fullmatch(r"[a-z]+-\d+", task_id) is not None


def differences(a, b):
    """Where two summaries differ by more than the "Expected spread" of evals/harness/README.md, as text lines."""
    out = []
    for task in a:
        x, y = a[task], b[task]
        for key, name in (("passed", "passes"), ("gate_ok", "gate results as expected")):
            if key == "passed" and replayed(task):
                continue  # kept near half passes on purpose, so one task's passes swing; the set limit below counts them
            if abs(x[key] - y[key]) > SPREAD_PASSES:
                out.append("%s: %s %d -> %d" % (task, name, x[key], y[key]))
        if abs(x["rounds"] - y["rounds"]) > SPREAD_ROUNDS:
            out.append("%s: review rounds %g -> %g" % (task, x["rounds"], y["rounds"]))
        low, high = sorted((x["tokens"], y["tokens"]))
        if high > low * SPREAD_TOKENS:
            out.append("%s: tokens %s -> %s" % (task, format(int(x["tokens"]), ","), format(int(y["tokens"]), ",")))
    mine = [t for t in a if replayed(t)]
    if mine:
        runs = sum(a[t]["runs"] for t in mine)
        pa, pb = (sum(s[t]["passed"] for t in mine) for s in (a, b))
        if abs(pa - pb) > max(2, int(runs * SPREAD_SET)):
            out.append("replayed tickets together: passes %d -> %d of %d" % (pa, pb, runs))
    return out


def comparable(a, b, same_harness):
    """Why two CSVs cannot be compared, or None."""
    for key, name in (("task_sha", "task versions"), ("model", "models")):
        if {(r["task"], r[key]) for r in a} != {(r["task"], r[key]) for r in b}:
            return "the two files have different tasks or %s" % name
    if {r["session_id"] for r in a if r["session_id"]} & {r["session_id"] for r in b if r["session_id"]}:
        return "the two files share runs"
    for rows in (a, b):
        keys = [(r["task"], r["run"]) for r in rows]
        if len(set(keys)) != len(keys) or len({r["harness"] for r in rows}) != 1:
            return "%s holds a run twice, or more than one harness" % rows[0]["label"]
    if collections.Counter(r["task"] for r in a) != collections.Counter(r["task"] for r in b):
        return "the two files have a different number of runs per task; finish them with --resume"
    if same_harness and a[0]["harness"] != b[0]["harness"]:
        return "--expect-same needs two runs of one harness"
    return None


def table(a, b, sa, sb):
    names = ["%s (%s)" % (r[0]["label"], r[0]["harness"]) for r in (a, b)]
    lines = ["| Task | Run | Passed | Gate as expected | Review rounds | Tokens | Cost | Seconds |",
             "|---|---|---|---|---|---|---|---|"]
    for task in sa:
        for name, s in zip(names, (sa[task], sb[task])):
            lines.append("| %s | %s | %d/%d | %d/%d | %g | %s | $%.2f | %d |" % (
                task, name, s["passed"], s["runs"], s["gate_ok"], s["runs"], s["rounds"], format(int(s["tokens"]), ","),
                s["cost"], s["seconds"]))
    return "\n".join(lines)


def cmd_compare(args):
    a, b = read_csv(args.before), read_csv(args.after)
    why = comparable(a, b, args.expect_same)
    if why:
        raise EvalError(why)
    sa, sb = summary(a), summary(b)
    text = table(a, b, sa, sb)
    print(text + "\n(Rounds, tokens, cost and seconds are medians.)\n")
    diffs = differences(sa, sb)
    print("Beyond the expected spread:\n" + "\n".join("- " + d for d in diffs) if diffs
          else "No difference beyond the expected spread.")
    if {(r["task"], r["task_sha"]) for r in a} - {(t["id"], t["sha"]) for t in load_tasks(os.path.join(EVALS, "tasks"))}:
        print("Note: a task changed since these runs. They compare with each other, not with new runs.")
    versions = sorted({r["claude_version"] for r in a + b})
    if len(versions) > 1:
        print("Note: these runs used different versions of Claude Code (%s), which can explain a difference too." % ", ".join(versions))
    if args.doc:
        with open(args.doc, encoding="utf-8") as f:
            if text not in f.read():
                print("%s does not hold this table; paste it there" % args.doc, file=sys.stderr)
                return 1
    return 1 if args.expect_same and diffs else 0


def positive(text):
    if not re.fullmatch(r"[1-9]\d*", text):
        raise argparse.ArgumentTypeError("%r is not a whole number of 1 or more" % text)
    return int(text)


def dollars(text):
    if not re.fullmatch(r"\d{1,3}(\.\d+)?", text) or float(text) == 0:
        raise argparse.ArgumentTypeError("%r is not an amount from 0.01 to 999" % text)
    return float(text)


def percent(text):
    try:
        value = float(text)
    except ValueError:
        value = -1
    if not 0 <= value <= 100:
        raise argparse.ArgumentTypeError("%r is not a percentage from 0 to 100" % text)
    return value


def label(text):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", text):
        raise argparse.ArgumentTypeError("a label takes letters, digits, dots, dashes and underscores")
    return text


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="print the tasks")
    r = sub.add_parser("run", help="run every task with one harness version (uses quota)")
    r.add_argument("--label", required=True, type=label)
    r.add_argument("--harness", required=True, help="commit, tag or branch of this repo to test, or none for no harness")
    r.add_argument("--weekly-percent", required=True, type=percent, help="weekly usage the app shows now; stops at %d" % WEEKLY_STOP)
    r.add_argument("--runs", type=positive, default=3, help="runs per task (default 3)")
    r.add_argument("--only", nargs="+", metavar="TASK", help="run these tasks only")
    r.add_argument("--model", default="sonnet", help="main model (default sonnet); agents keep the harness's own")
    r.add_argument("--budget", type=dollars, default=3.0, help="dollar cap per run (default 3)")
    r.add_argument("--timeout", type=positive, default=1500, help="seconds per run (default 1500)")
    r.add_argument("--jobs", "-j", type=positive, default=3, help="runs at once (default 3)")
    r.add_argument("--out", help="CSV to write (default: <state>/results/<label>.csv)")
    r.add_argument("--resume", action="store_true", help="keep the finished runs of this label")
    r.add_argument("--state", default=default_state(), help="eval home, versions and logs (default ~/.config/nousfx/evals)")
    for x in (ls, r):
        x.add_argument("--tasks", default=os.path.join(EVALS, "tasks"), help=argparse.SUPPRESS)
    c = sub.add_parser("compare", help="compare two CSVs")
    c.add_argument("before")
    c.add_argument("after")
    c.add_argument("--expect-same", action="store_true", help="exit 1 when one harness run twice differs beyond the spread")
    c.add_argument("--doc", help="exit 1 unless this file holds the comparison table")
    args = p.parse_args(argv)
    try:
        if args.cmd == "list":
            for t in load_tasks(args.tasks):
                print("%-22s %-8s gate %-6s %s" % (t["id"], t.get("ticket") or t.get("sample"), t["gate"], t["sha"]))
            return 0
        return cmd_run(args) if args.cmd == "run" else cmd_compare(args)
    except (EvalError, nousfx_sync.SyncError) as e:
        print("harness_eval: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
