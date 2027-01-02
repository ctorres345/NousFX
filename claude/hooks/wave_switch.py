#!/usr/bin/env python3
"""Stop a session that worked one ticket from starting a second one in the same context (NFX-187).

    python3 -I -B wave_switch.py [--allow-override]     # PreToolUse on Bash and PowerShell, SessionStart on `clear`

One ticket per session (the wave rule, `handoff` skill). A command that moves to another ticket's branch (`git switch`,
`git checkout`, or `git branch -m` on the current branch) exits 2 and asks for /handoff and a new session. A ticket
branch is `<prefix>/<KEY>` with the `[branch] prefix` of ~/.config/nousfx/local.toml, or any prefix without one. Main,
the same key, a legacy `<KEY>-shots` and any other name pass.

A session's tickets are the ticket branches it commits to or pushes, and those it moved to, seen as the checked-out
branch on a later call, so a switch that failed leaves no trace. The branch a checkout was already on when the session first saw it counts only once the session
commits or pushes there: a fresh session often opens on the last ticket's branch and must be able to leave it.
Subagent calls (`agent_id`) neither block nor count. `/clear` starts over.

In an unattended run (VIA_UNATTENDED), the block says to stay and finish the current ticket instead, since /handoff
and a new session would end the run with its work lost (NFX-367). Bypass mode keeps the /handoff text: Cesar may be there.

Override: `NOUSFX_SAME_SESSION=1` right before that git command. The hook then asks the user, besides sync's ask rule
(nousfx_deny.py), and still blocks when nobody can answer. Only a hook run with --allow-override takes it: sync
registers it so, and project-setup does not, because cloud sessions have no ask rules.

A safety net, not a gate: scripts, `bash -c`, `git switch -`, names built from variables, `git worktree add` and
`gh pr checkout` are not looked into, and any error exits 0. State is empty files, one folder per session, in
~/.local/state/nousfx/wave-switch/.
"""
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time

try:
    import tomllib
except ImportError:
    tomllib = None

BRANCH_KEY = r"[A-Z][A-Z0-9]+-\d+"
PREFIX_VALID = re.compile(r"[a-z0-9][a-z0-9-]*")
STATE = (".local", "state", "nousfx", "wave-switch")
STATE_DAYS = 30
MAX_COMMAND = 100_000
OVERRIDE = "NOUSFX_SAME_SESSION=1"
HANDOFF_PATH = (".agents", "skills", "handoff", "scripts", "handoff_path.py")
GIT_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
NEW_BRANCH = {"switch": ("cC", {"--create", "--force-create", "--orphan"}), "checkout": ("bB", {"--orphan"})}
BLOCK = ("Blocked: this session already worked {old}, and this command starts {new}. One ticket per session: run /handoff, "
         "then start a new session with: continue from {note}. Only the user can decide to keep both tickets in this "
         "session (NousFX docs/sync.md, \"Ticket switch\").")
ALONE = ("Blocked: this session already worked {old}, and this command starts {new}. One ticket per session, and this run "
         "is unattended: stay on the current branch and finish {old} there; a branch the task names counts as that ticket's.")
ASK = "This session already worked {old}. Approve only if you want it to start {new} too, in the same context."


def load_parser():
    """pr_create_parser.py from this folder; -I keeps the folder off sys.path."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pr_create_parser.py")
    spec = importlib.util.spec_from_file_location("pr_create_parser", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def branch_prefix(home):
    """`[branch] prefix` from local.toml, or None (any prefix) when it is unset or unreadable, as the gate reads it."""
    try:
        with open(os.path.join(home, ".config", "nousfx", "local.toml"), encoding="utf-8") as f:
            value = tomllib.loads(f.read())["branch"]["prefix"]
        return value if PREFIX_VALID.fullmatch(value) else None
    except Exception:
        return None


def head(folder):
    """(top folder, branch) of the checkout that holds `folder`: no branch when HEAD is detached, two empty strings without
    a repo or a first commit. The full ref name, because the short one changes when a tag has the same name."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", folder, "rev-parse", "--show-toplevel", "--symbolic-full-name", "HEAD"],
                       capture_output=True, encoding="utf-8", timeout=3, env=env)
    if r.returncode != 0:
        return "", ""
    top, ref = r.stdout.splitlines()
    return top, ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ""


def is_branch(folder, name):
    r = subprocess.run(["git", "-C", folder, "show-ref", "--verify", "--quiet", f"refs/heads/{name}"], capture_output=True,
                       timeout=3)
    return r.returncode == 0


def git_call(parser, words):
    """(directory flags, subcommand, its arguments, override given) when a simple command runs git, else None."""
    override = False
    while words and (words[0].text in parser.KEYWORDS or parser.ASSIGNMENT.match(words[0].text)):
        override = override or words[0].text == OVERRIDE
        words = words[1:]
    if words and parser.command_name(words[0].text) in parser.WRAPPERS:
        words = words[next((k for k, w in enumerate(words) if parser.command_name(w.text) == "git"), len(words)):]
    if not words or parser.command_name(words[0].text) != "git":
        return None
    args, dirs = [w.text for w in words[1:]], []
    while args and args[0].startswith("-"):
        if args[0] == "-C":
            dirs += args[1:2]
        args = args[2 if args[0] in GIT_VALUE_FLAGS else 1:]
    return (dirs, args[0], args[1:], override) if args else None


def target(sub, args, current):
    """(branch, maybe a file) that `git <sub> <args>` checks out or renames `current` to, or None. Only a plain
    `git checkout <name>` leaves open which of the two it is."""
    names = [a for a in args if not a.startswith("-")]

    def has(letters, *words):
        return any(a in words or re.match(f"-[a-zA-Z]*[{letters}]", a) for a in args)

    if sub == "branch":
        if not has("mM", "--move") or not names or len(names) == 2 and names[0] != current:
            return None
        return names[-1], False
    if sub not in NEW_BRANCH:
        return None
    letters, words = NEW_BRANCH[sub]
    for k, arg in enumerate(args):
        flag, _, value = arg.partition("=")
        short = re.match(f"-[a-zA-Z]*?[{letters}](.*)", arg)
        if short or flag in words:
            return (short.group(1) if short else value) or "".join(args[k + 1:k + 2]), False
    # `git checkout <branch> <file>` and `git checkout -- <file>` restore the file
    if len(names) != 1 or has("d", "--detach") or "--" in args[:-1]:
        return None
    if has("t", "--track", "--track=direct", "--track=inherit"):
        _remote, _, branch = names[0].partition("/")
        return branch, False
    return names[0], sub == "checkout"


def works_on(sub, args, current):
    """Whether `git commit` or `git push` with these arguments is work on `current`: a push that deletes, or that names
    only other branches, is not. A ref built from a variable counts."""
    if "--dry-run" in args or sub == "push" and {"-n", "-d", "--delete"}.intersection(args):
        return False
    refs = [a for a in args if not a.startswith("-")][1:] if sub == "push" else []
    sources = [ref.lstrip("+").partition(":")[0] for ref in refs]
    return not refs or any("$" in s or "`" in s or s in ("HEAD", "@", current, f"refs/heads/{current}") for s in sources)


class Session:
    """What this session did, as empty files: `seen <checkout> <key>` is a ticket (`-` for none) a checkout was on,
    `on <key>` a ticket the session worked. `doing` holds the tickets of this command's commits and pushes, which count
    only if the command is sure to run, not when the user is asked first. Reads never fail; `save` writes what this call added."""

    def __init__(self, home, session_id):
        self.root = os.path.join(home, *STATE)
        self.folder = os.path.join(self.root, hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:32])
        try:
            self.saved = frozenset(os.listdir(self.folder))
        except OSError:
            self.saved = frozenset()
        self.names = set(self.saved)
        self.doing = set()

    def tickets(self):
        return {name[3:] for name in self.names if name.startswith("on ")} | self.doing

    def observe(self, top, key):
        """Note that the checkout `top` is on `key` ("" for no ticket branch). It is the session's ticket once the checkout
        was seen on something else."""
        seen = f"seen {hashlib.sha256(top.encode('utf-8')).hexdigest()[:16]} "
        before = {name for name in self.names if name.startswith(seen)}
        now = seen + (key or "-")
        self.names.add(now)
        if key and before - {now}:
            self.names.add(f"on {key}")

    def save(self, runs):
        new = self.names - self.saved
        if runs:
            new |= {f"on {key}" for key in self.doing} - self.saved
        if not new:
            return
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        if not self.saved:
            self.drop_old()
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        for name in new:
            with open(os.path.join(self.folder, name), "w", encoding="utf-8"):
                pass

    def drop_old(self):
        oldest = time.time() - STATE_DAYS * 86400
        for entry in os.scandir(self.root):
            with contextlib.suppress(OSError):
                if entry.stat(follow_symlinks=False).st_mtime < oldest:
                    shutil.rmtree(entry.path)

    def clear(self):
        shutil.rmtree(self.folder, ignore_errors=True)


def judge(command, cwd, session, prefix, ps=False):
    """(old keys, new keys, override given) for the moves to another ticket in `command`, up to the first without the
    override, or None. `session` gets the checked-out branches this sees and the tickets the command commits to or
    pushes, but not the ones it moves to: the command may still fail."""
    ticket = re.compile(rf"{re.escape(prefix) if prefix else PREFIX_VALID.pattern}/({BRANCH_KEY})")
    tops, branches = {}, {}

    def key_of(branch):
        m = ticket.fullmatch(branch)
        return m.group(1) if m else ""

    def checkout(folder):
        """The top folder of the checkout that holds `folder`, with its branch in `branches`; "" when there is none."""
        folder = os.path.normpath(folder)
        if folder not in tops:
            tops[folder], branch = head(folder) if os.path.isabs(folder) else ("", "")
            if tops[folder] and tops[folder] not in branches:
                branches[tops[folder]] = branch
                session.observe(tops[folder], key_of(branch))
        return tops[folder]

    checkout(cwd)
    if not isinstance(command, str) or len(command) > MAX_COMMAND or "git" not in command.lower():
        return None
    parser = load_parser()
    old, new, moved, outer = set(), [], set(), []
    events = parser.parse(command, ps)
    for event, following in zip(events, [*events[1:], ""]):
        if event == "(":
            outer.append(cwd)
        elif event == ")":
            cwd = outer.pop() if outer else cwd
        if not isinstance(event, list):
            continue
        name = parser.command_name(event[0].text)
        if name in parser.CD_COMMANDS:
            if following not in ("|", "&"):  # there the shell runs cd in a subshell
                cwd = None if name in ("popd", "pop-location") else parser.change_dir(event[1:], cwd)
            continue
        call = git_call(parser, event)
        if not call or call[1] not in ("switch", "checkout", "branch", "commit", "push"):
            continue
        dirs, sub, args, override = call
        top = checkout(os.path.join(cwd or "", *map(os.path.expanduser, dirs)))
        current = branches.get(top, "")
        if sub in ("commit", "push"):
            key = key_of(current)
            if key and works_on(sub, args, current):
                session.doing.add(key)
            continue
        moves = target(sub, args, current)
        if not moves:
            continue
        branch, maybe_file = moves
        key, worked = key_of(branch), session.tickets() | moved
        if key and worked and key not in worked:
            old = old or worked
            new.append(key)
            if not override:
                return sorted(old), new, False
        if key:
            moved.add(key)
        if top and (key or not maybe_file or is_branch(top, branch)):
            branches[top] = branch
    return (sorted(old), new, True) if new else None


def handoff_note(home, cwd):
    """The path of this repo's handoff note, or words for it when the handoff skill is not installed."""
    with contextlib.suppress(Exception):
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(home, *HANDOFF_PATH), cwd], capture_output=True,
                           encoding="utf-8", timeout=3)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return "the handoff note"


def unattended():
    return os.environ.get("VIA_UNATTENDED", "").strip().lower() in ("1", "true", "yes")


def somebody_can_answer(data):
    return data.get("permission_mode") != "bypassPermissions" and not unattended()


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        if data.get("agent_id"):
            return 0
        home = os.path.expanduser("~")
        session = Session(home, data["session_id"])
        if data["hook_event_name"] == "SessionStart":
            session.clear()
            return 0
        cwd, found, asks = data["cwd"], None, False
        try:
            found = judge(data["tool_input"].get("command"), cwd, session, branch_prefix(home),
                          data.get("tool_name") == "PowerShell")
            asks = bool(found and found[2] and "--allow-override" in sys.argv[1:] and somebody_can_answer(data))
        finally:
            with contextlib.suppress(OSError):
                session.save(runs=not found)
        if not found:
            return 0
        old, new = ", ".join(found[0]), ", ".join(found[1])
        if asks:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                                     "permissionDecisionReason": ASK.format(old=old, new=new)}}))
            return 0
        if not unattended():
            print(BLOCK.format(old=old, new=new, note=handoff_note(home, cwd)), file=sys.stderr)
        else:
            print(ALONE.format(old=old, new=new), file=sys.stderr)
        return 2
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main())
