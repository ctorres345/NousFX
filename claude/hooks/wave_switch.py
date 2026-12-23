#!/usr/bin/env python3
"""Stop a session that worked one ticket from starting a second one in the same context (NFX-187).

    python3 -I -B wave_switch.py     # PreToolUse on Bash and PowerShell, and SessionStart on `clear`

One ticket per session (the wave rule, `handoff` skill). A command that moves to another ticket's branch (`git switch`,
`git checkout`, or `git branch -m` on the current branch) exits 2 and asks for /handoff and a new session. A ticket
branch is `<prefix>/<KEY>` with the `[branch] prefix` of ~/.config/nousfx/local.toml, or any prefix without one. Main,
the same key, `<KEY>-shots` and any other name pass.

A session's tickets are the ticket branches it moved to, seen as the checked-out branch on a later call, so a switch that
failed leaves no trace. The branch a checkout was already on when the session first saw it counts only once the session
commits or pushes there: a fresh session often opens on the last ticket's branch and must be able to leave it.
Subagent calls (`agent_id`) neither block nor count. `/clear` starts over.

Override: `NOUSFX_SAME_SESSION=1` right before that git command. The hook then asks the user, besides sync's ask rule
(nousfx_deny.py), and still blocks when nobody can answer. Only the copy in ~/.claude/hooks takes it: a repo copy runs in
cloud sessions, which have no ask rules.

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

BRANCH_KEY = r"[A-Z][A-Z0-9]+-\d+"  # as in review-gate.py
PREFIX_VALID = re.compile(r"[a-z0-9][a-z0-9-]*")
STATE = (".local", "state", "nousfx", "wave-switch")
STATE_DAYS = 30
MAX_COMMAND = 100_000
OVERRIDE = "NOUSFX_SAME_SESSION=1"
HANDOFF_PATH = (".agents", "skills", "handoff", "scripts", "handoff_path.py")
GIT_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
NEW_BRANCH = {"switch": {"-c", "-C", "--create", "--force-create", "--orphan"}, "checkout": {"-b", "-B", "--orphan"}}
RENAME = {"-m", "-M", "--move"}
BLOCK = ("Blocked: this session already worked {old}, and this command starts {new}. One ticket per session: run /handoff, "
         "then start a new session with: continue from {note}. Only the user can decide to keep both tickets in this "
         "session (NousFX docs/sync.md, \"Ticket switch\").")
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


def git(cwd, *args):
    """git's output, or "" when it fails."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, encoding="utf-8", timeout=3, env=env)
    return r.stdout.strip() if r.returncode == 0 else ""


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
    """The branch that `git <sub> <args>` checks out or renames `current` to, or None."""
    names = [a for a in args if not a.startswith("-")]
    if sub == "branch":
        if not RENAME.intersection(args) or not names or len(names) == 2 and names[0] != current:
            return None
        return names[-1]
    if sub not in NEW_BRANCH:
        return None
    for k, arg in enumerate(args):
        flag, eq, value = arg.partition("=")
        if flag in NEW_BRANCH[sub]:
            return value if eq else "".join(args[k + 1:k + 2])
    if len(names) != 1 or {"-d", "--detach"}.intersection(args):  # more names: checkout restores files
        return None
    if any(a == "-t" or a.startswith("--track") for a in args):
        return names[0].partition("/")[2]  # origin/<branch> makes <branch>
    return names[0]


class Session:
    """What this session did, as empty files: `seen <checkout> <key>` is the branch a checkout was on at first sight,
    `on <key>` a ticket the session worked. Reads never fail; `save` writes what this call added."""

    def __init__(self, home, session_id):
        self.root = os.path.join(home, *STATE)
        self.folder = os.path.join(self.root, hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:32])
        try:
            self.saved = set(os.listdir(self.folder))
        except OSError:
            self.saved = set()
        self.new = set()

    def tickets(self):
        return sorted(name[3:] for name in self.saved | self.new if name.startswith("on "))

    def work(self, key):
        if key:
            self.new.add(f"on {key}")

    def observe(self, top, key):
        """Note that the checkout `top` is on `key` ("" for no ticket branch)."""
        seen = f"seen {hashlib.sha256(top.encode('utf-8')).hexdigest()[:16]} "
        first = next((name for name in self.saved | self.new if name.startswith(seen)), None)
        if first is None:
            self.new.add(seen + key)
        elif first != seen + key:
            self.work(key)

    def save(self):
        if not self.new - self.saved:
            return
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        if not self.saved:
            self.drop_old()
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        for name in self.new - self.saved:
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
    """(old keys, new key, override given) for the first move to a second ticket in `command`, or None. Notes the
    checked-out branches it sees in `session`, and the tickets the command commits to or pushes."""
    ticket = re.compile(rf"{re.escape(prefix) if prefix else PREFIX_VALID.pattern}/({BRANCH_KEY})")
    branches = {}  # checkout -> its branch at this point of the command

    def key_of(branch):
        m = ticket.fullmatch(branch or "")
        return m.group(1) if m else ""

    def checkout(folder):
        top = git(folder, "rev-parse", "--show-toplevel") if folder else ""
        if top and top not in branches:
            branches[top] = git(folder, "symbolic-ref", "-q", "--short", "HEAD")
            session.observe(top, key_of(branches[top]))
        return top

    checkout(cwd)
    if not isinstance(command, str) or len(command) > MAX_COMMAND or "git" not in command:
        return None
    parser = load_parser()
    asked, moved, outer = None, set(), []
    for event in parser.parse(command, ps):
        if event == "(":
            outer.append(cwd)
        elif event == ")":
            cwd = outer.pop() if outer else cwd
        if not isinstance(event, list):
            continue
        if parser.command_name(event[0].text) in parser.CD_COMMANDS:
            cwd = parser.change_dir(event[1:], cwd)
            continue
        call = git_call(parser, event)
        if not call or call[1] not in ("switch", "checkout", "branch", "commit", "push"):
            continue
        dirs, sub, args, override = call
        top = checkout(os.path.join(cwd or "", *map(os.path.expanduser, dirs)))
        if sub in ("commit", "push"):
            if top and branches[top] not in moved:
                session.work(key_of(branches[top]))
            continue
        branch = target(sub, args, branches.get(top))
        if not branch:
            continue
        key, old = key_of(branch), set(session.tickets()) | {key_of(b) for b in moved} - {""}
        if key and old and key not in old:
            asked = (sorted(old), key, override)
            if not override:
                return asked
        moved.add(branch)  # not in `session`: the command may still fail
        if top:
            branches[top] = branch
    return asked


def handoff_note(home, cwd):
    """The path of this repo's handoff note, or words for it when the handoff skill is not installed."""
    with contextlib.suppress(Exception):
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(home, *HANDOFF_PATH), cwd], capture_output=True,
                           encoding="utf-8", timeout=3)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return "the handoff note"


def can_ask(data, home):
    """True when this is the synced copy (the machine has the ask rule) and somebody can answer."""
    here = os.path.dirname(os.path.realpath(__file__))
    return (here == os.path.realpath(os.path.join(home, ".claude", "hooks"))
            and data.get("permission_mode") != "bypassPermissions"
            and os.environ.get("VIA_UNATTENDED", "").strip().lower() not in ("1", "true", "yes"))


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
        cwd = data["cwd"]
        try:
            found = judge(data["tool_input"].get("command"), cwd, session, branch_prefix(home),
                          data.get("tool_name") == "PowerShell")
        finally:
            with contextlib.suppress(OSError):
                session.save()
        if not found:
            return 0
        old, new, override = found
        old = ", ".join(old)
        if override and can_ask(data, home):
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                                     "permissionDecisionReason": ASK.format(old=old, new=new)}}))
            return 0
        print(BLOCK.format(old=old, new=new, note=handoff_note(home, cwd)), file=sys.stderr)
        return 2
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main())
