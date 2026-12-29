#!/usr/bin/env python3
"""agy PreToolUse hook: block a pull request create until a review is recorded, keep agy's file tools off
secret files, and make a review-gate waiver ask the user.

    python3 -I -B agy_gate.py --expect <sha256 adapter>,<sha256 review-gate.py>,<sha256 pr_create_parser.py>,<sha256 deny-list.json>

agy runs this before a shell command (tool run_command) or a create-PR tool and sends JSON on stdin:
  {"toolCall": {"name": "run_command", "args": {"CommandLine": "..."}}, "workspacePaths": ["/repo"], ...}
The folder a command runs in is not always sent, so every workspace path is checked, and so is any
folder-like argument (Cwd, WorkingDirectory ...) when agy sends one. The decision itself is made by the
gate's plain `check` entry (review-gate.py, in this folder), the same one every non-Claude adapter uses.

File tools (NFX-318): read_file, view_file, write_file and edit_file (the names NFX-313 recorded on agy 1.5.18/1.5.20)
are checked against deny-list.json, which sync generates next to this file from the same deny list Claude Code
gets (scripts/nousfx_deny.py, honouring deny.toml). Reading or writing a secret file or a review gate file is a
deny, so is writing a lockfile, writing into the plugin folder, and any file call under the NousFX state home.
These calls never start a subprocess, so they stay fast. `cat .env` through run_command still passes, as in Claude.

Waivers (NFX-318): a shell command that runs review-gate.py with --skip, --tier-override, --allow-branch or
--via-skip gets "force_ask", so agy asks the user even after "always allow"; headless `agy -p` denies a force_ask
by itself (NFX-313 item 5). --dangerously-skip-permissions skips force_ask, so the adapter walks its parent
processes up to the agy CLI: when one carries that flag, or agy is not found, the waiver is a deny instead.

Integrity: sync writes the hashes of the four files into the hook command in hooks.json, which agy treats as
a sensitive file. A file that no longer matches is a deny, and so is a shell command that names the plugin
folder (a model editing the gate to disarm it). An edited adapter could skip both checks; hooks.json still
carries the hashes, and every sync run re-tests the installed hook.

Answer: a JSON line {"decision": "deny", "reason": ...} to block. To allow, print nothing: agy's own
permission prompt then still applies (an explicit "allow" could skip it). Anything unreadable or
unexpected for a tool this hook is meant for is a deny, because agy treats silence as "no decision" and
would run the call. A tool name the matcher should never send is left to agy.
A create-PR tool's `body` (or `Body`) argument goes to the gate through a temp file (`check --body-file`), since
the gate also wants a `Review-Gate:` line for HEAD's tree in the PR body (NFX-85). Without one it denies.
Exit code is always 0 once an answer is given; a crash makes agy error the call, which also blocks.
"""
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
GATE = os.path.join(HERE, "review-gate.py")
PARSER = os.path.join(HERE, "pr_create_parser.py")
DENY_LIST = os.path.join(HERE, "deny-list.json")
PLUGIN_DIR = os.path.dirname(HERE)
# The file tools NFX-313 recorded (view_file is the name agy's hooks.md uses) and the deny list each one gets
FILE_TOOLS = {"read_file": "read", "view_file": "read", "write_file": "edit", "edit_file": "edit"}
# An argument naming the file a file tool works on (agy 1.5.18 sends Path)
PATH_KEY = re.compile(r"(absolute_?)?path|file(_?path)?|target_?file", re.I)
WAIVER_FLAGS = frozenset(("--skip", "--tier-override", "--allow-branch", "--via-skip"))
WAIVER = re.compile(r"review-gate\.py.*--(skip|tier-override|allow-branch|via-skip)", re.S | re.I)
# Flags only the gate takes; with these a command asks whatever the script is called (a copy, a glob, a link)
GATE_ONLY_FLAGS = re.compile(r"--(tier-override|allow-branch|via-skip)\b|--mark\b.*--skip\b", re.S | re.I)
SKIP_PERMISSIONS = "--dangerously-skip-permissions"
TOTAL_SECONDS = 25  # one deadline for every check when hooks.json passes no --budget (an old one allows 30)
# An argument naming the folder a command runs in (whole names only: IsDirect and RedirectOutput are not folders)
FOLDER_KEY = re.compile(r"cwd|(work(ing)?_?)?(dir(ectory)?|folder)|location|path", re.I)
MCP_CREATE = re.compile(r"create_pull_request", re.I)
CREATE_CANDIDATE = re.compile(r"\bpr\b|pull", re.I)  # a command that might open a PR
PLUGIN_FOLDER = re.compile(r"plugins[/\\]nousfx", re.I)  # where sync puts this hook and the gate
SAFE_UNQUOTED = frozenset("/.-_:@,+%")
# GIT_DIR and friends would point git at another repo (or none) and hide the real one from the gate
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


class Refused(Exception):
    """A deny whose message is already the reason to show."""


def deny(reason):
    print(json.dumps({"decision": "deny", "reason": reason}))
    return 0


def shells_for(osname):
    """Parsers to try on a shell command. On Windows run_command may be PowerShell or bash: block if either
    finds a create, because the two parse quoting differently."""
    return ("Bash", "PowerShell") if osname == "nt" else ("Bash",)


def verify_files(argv):
    """Deny unless this adapter, the gate, its parser and the deny list match the hashes sync wrote into hooks.json."""
    if "--expect" not in argv[:-1]:
        raise Refused("Blocked: hooks.json carries no file hashes for the review gate. Run nousfx_sync again.")
    want = argv[argv.index("--expect") + 1].lower().split(",")
    paths = (os.path.abspath(__file__), GATE, PARSER, DENY_LIST)
    if len(want) != len(paths):
        hint = (" If sync already ran, restart agy: this session still holds the old hooks.json."
                if len(want) == len(paths) - 1 else "")
        raise Refused(f"Blocked: the review gate hashes in hooks.json are malformed. Run nousfx_sync again.{hint}")
    for path, expected in zip(paths, want):
        try:
            with open(path, "rb") as f:
                actual = hashlib.sha256(f.read()).hexdigest()
        except OSError:
            actual = None
        if actual != expected:
            raise Refused(f"Blocked: {os.path.basename(path)} does not match the version sync installed, so the "
                          "review gate may have been changed. Run nousfx_sync again.")


def split_safe_gate_command(command):
    """Split a single POSIX gate invocation into (token, unquoted_tilde) pairs, or None if unsafe.
    Rejects Windows (no PowerShell parser here), newlines/NUL, and every unquoted shell operator or
    expansion (`;`, `&`, `|`, `<`, `>`, `(`, `)`, `=`, `$`, `` ` ``, `*`, `?`, `[`, `]`, `{`, `}`, `#`, `!`)."""
    if os.name == "nt" or any(c in command for c in "\n\r\0"):
        return None
    tokens, buf, started, unquoted_tilde, state = [], [], False, False, "OUT"
    i, n = 0, len(command)

    def flush():
        nonlocal buf, started, unquoted_tilde
        if started:
            tokens.append(("".join(buf), unquoted_tilde))
            buf, started, unquoted_tilde = [], False, False

    while i < n:
        c = command[i]
        if state == "SQ":
            if c == "'":
                state = "OUT"
            else:
                buf.append(c)
        elif state == "DQ":
            if c == '"':
                state = "OUT"
            elif c in "$`":
                return None
            elif c == "\\":
                if i + 1 >= n:
                    return None
                nxt = command[i + 1]
                if nxt in '$`"\\':
                    buf.append(nxt)
                    i += 1
                else:
                    buf.append("\\")
            else:
                buf.append(c)
        else:
            if c in " \t":
                flush()
            elif c == "'":
                started, state = True, "SQ"
            elif c == '"':
                started, state = True, "DQ"
            elif c == "\\":
                if i + 1 >= n:
                    return None
                nxt = command[i + 1]
                if not (nxt.isalnum() or nxt in SAFE_UNQUOTED or nxt == " "):
                    return None
                started = True
                buf.append(nxt)
                i += 1
            elif c == "~" and not started and i + 1 < n and command[i + 1] == "/":
                started = unquoted_tilde = True
                buf.append("~")
            elif c.isalnum() or c in SAFE_UNQUOTED:
                started = True
                buf.append(c)
            else:
                return None
        i += 1
    if state != "OUT":
        return None
    flush()
    return tokens


def is_own_gate_call(command):
    """"call" or "waiver" for `python3 -I -B <gate> <subcommand> ...` targeting the hash-verified review-gate.py
    beside this adapter, else False. "call": `run-check --stamp`, `attest`, or `--mark` without a waiver flag.
    "waiver": `--mark` with one, or the plain `--allow-branch`/`--via-skip` forms; main asks the user
    (waiver_answer). The flags are read from the parsed tokens, so quoting (`--sk'ip'`) cannot hide one."""
    tokens = split_safe_gate_command(command)
    if not tokens or len(tokens) < 5:
        return False
    if any(tilde for _, tilde in tokens[:3] + tokens[4:]):
        return False
    argv = [tok for tok, _ in tokens]
    if argv[:3] != ["python3", "-I", "-B"]:
        return False
    gate_arg, unquoted_tilde = tokens[3]
    path = os.path.expanduser(gate_arg) if unquoted_tilde else gate_arg
    if not os.path.isabs(path):
        return False
    norm = os.path.normpath(path)
    if os.path.islink(norm):
        return False
    if os.path.realpath(path) != os.path.realpath(GATE):
        return False
    if norm not in (os.path.normpath(GATE), os.path.realpath(GATE)):
        return False
    sub = argv[4]
    if sub == "attest":
        return "call" if len(argv) == 5 else False
    if sub == "run-check":
        return "call" if argv[5:] == ["--stamp"] else False
    if sub == "--mark":
        return "waiver" if WAIVER_FLAGS & set(argv[5:]) else "call"
    if sub in ("--allow-branch", "--via-skip"):
        return "waiver"
    return False


def has_waiver(command):
    """Best effort for a gate that is not the plugin's (Claude's copy): the waiver pattern in the text as written
    or as the shell would unquote it. A command the shell parser cannot read counts when it names the gate."""
    try:
        unquoted = " ".join(shlex.split(command))
    except ValueError:
        return "review-gate" in command.lower()
    return any(p.search(t) for p in (WAIVER, GATE_ONLY_FLAGS) for t in (command, unquoted))


def load_deny_list():
    """{"read": [...], "edit": [...], "no_access_dirs": [...]} from deny-list.json (already hash-checked)."""
    with open(DENY_LIST, encoding="utf-8") as f:
        data = json.load(f)
    for key in ("read", "edit", "no_access_dirs"):
        if not isinstance(data.get(key), list) or not all(isinstance(x, str) and x for x in data[key]):
            raise ValueError(f"deny-list.json has no list of strings under {key}")
    return data


def _fold(path):
    """A path in one comparable form: normalised, forward slashes, lower case (macOS and Windows disks
    ignore case, and matching too much only denies more)."""
    folded = os.path.normpath(path).replace("\\", "/").lower()
    return re.sub(r"^//[?.]/(unc/)?", "//" if folded.startswith(("//?/unc/", "//./unc/")) else "", folded)


def name_hit(path, patterns):
    """The first pattern (a file name glob, or a few path parts like gradle/dependency-locks/*.lockfile) that
    matches the end of path, or None. Each part is matched alone, so a `*` never spans a folder."""
    parts = [p for p in _fold(path).split("/") if p]
    for pattern in patterns:
        want = pattern.lower().split("/")
        # each part also as it reads before a colon: a Windows stream (`x.pem::$DATA`) is the same file
        if len(want) <= len(parts) and all(fnmatch.fnmatchcase(a, b) or fnmatch.fnmatchcase(a.split(":", 1)[0], b)
                                           for a, b in zip(parts[-len(want):], want)):
            return pattern
    return None


def under(path, folders):
    """True when path is one of folders or inside one, by text or by file identity (another spelling of the same
    folder: a symlink, a UNC or device path on Windows)."""
    p = _fold(path)
    folders = [*folders, *map(os.path.realpath, folders)]
    if any(p == f or p.startswith(f.rstrip("/") + "/") for f in map(_fold, folders)):
        return True
    stats = []
    for f in folders:
        try:
            stats.append(os.stat(f))
        except OSError:
            pass
    current = path
    while stats:
        try:
            st = os.stat(current)
            if any(os.path.samestat(st, s) for s in stats):
                return True
        except OSError:
            pass
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return False


def path_forms(value):
    """The spellings a tool might read value as: as sent, trimmed, and a file:// URI as a path (percent-decoded,
    with `/C:/` as `C:/`)."""
    forms = [value, value.strip()]
    m = re.match(r"\s*file://(localhost)?(.*?)\s*$", value, re.I | re.S)
    if m:
        path = m.group(2)
        forms += [path, urllib.parse.unquote(path)]
        forms += [f[1:] for f in forms[-2:] if re.match(r"/[a-z]:", f, re.I)]
    return list(dict.fromkeys(f for f in forms if f))


def file_paths(payload, args):
    """Every absolute path a file tool call names, as given and with links resolved. Raises ValueError when
    there is none or one cannot be read."""
    found = [v for k, v in args.items() if PATH_KEY.fullmatch(k)]
    if not found or not all(isinstance(v, str) and v.strip() for v in found):
        raise ValueError("the file tool call names no file path")
    cwd = payload.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        raise ValueError("cwd is not a folder name")
    roots = payload.get("workspacePaths")
    roots = [r for r in roots if isinstance(r, str) and r] if isinstance(roots, list) else []
    bases = list(dict.fromkeys(([cwd] if cwd else []) + roots))  # agy may resolve against either: check all
    out = []
    for value in found:
        for form in path_forms(value):
            path = os.path.expanduser(form)
            if os.path.isabs(path):
                candidates = [path]
            elif bases:
                candidates = [os.path.join(b, path) for b in bases]
            else:
                raise ValueError(f"relative path {value!r} and no folder to resolve it from")
            for c in candidates:
                out += [os.path.abspath(c), os.path.realpath(c)]
    return list(dict.fromkeys(out))


def file_kind(name, args):
    """"read" or "edit" for a file tool: one of FILE_TOOLS, or a longer name holding one (the matcher is an
    unanchored regex, e.g. an MCP `fs_write_file`) that names a path. None for any other tool."""
    if not isinstance(name, str):
        return None
    if name in FILE_TOOLS:
        return FILE_TOOLS[name]
    base = next((FILE_TOOLS[t] for t in FILE_TOOLS if t in name), None)
    if base and isinstance(args, dict) and any(PATH_KEY.fullmatch(k) for k in args):
        return "edit" if base == "edit" or re.search(r"write|edit", name, re.I) else "read"
    return None


def file_block(payload, kind, args):
    """The reason to deny a file tool call, or None."""
    deny_list = load_deny_list()
    for path in file_paths(payload, args):
        if under(path, deny_list["no_access_dirs"]):
            return (f"Blocked: {path} is in the NousFX state folder, which agy's file tools may not touch. "
                    "Change it by hand or through nousfx_sync.")
        if kind == "edit" and under(path, [PLUGIN_DIR]):
            return ("Blocked: this file belongs to the NousFX agy plugin. Change the sources in the nousfx repo "
                    "and run nousfx_sync instead.")
        hit = name_hit(path, deny_list[kind])
        if hit:
            what = "read" if kind == "read" else "change"
            return (f"Blocked: agy may not {what} {path} (it matches {hit}, on the NousFX deny list for secrets, "
                    "lockfiles and review gate files). Ask the user to do it by hand if it is really needed.")
    return None


def is_agy(args):
    """True when a process command line is the agy CLI: `agy ...`, or an interpreter running a file named agy."""
    head = args.split()[:2]
    return any(re.fullmatch(r"agy(\.exe|\.js|\.cmd)?", os.path.basename(a), re.I) for a in head)


def skip_permissions_ancestor():
    """True when an ancestor process carries --dangerously-skip-permissions, False only when the walk reaches
    the agy CLI and nothing up to it carries the flag, None when it cannot be told (Windows, no ps, no agy
    found within a few levels, a ps error). agy may start the hook through a shell."""
    if os.name == "nt":
        return None
    pid, seen = os.getppid(), set()
    for _ in range(8):
        if pid <= 0 or pid in seen:
            return None
        seen.add(pid)
        try:
            r = subprocess.run(["ps", "-ww", "-o", "ppid=", "-o", "args=", "-p", str(pid)], capture_output=True,
                               text=True, timeout=3, env=CLEAN_ENV)
        except (OSError, subprocess.SubprocessError):
            return None
        line = r.stdout.strip()
        if r.returncode != 0 or not line:
            return None
        ppid, _, args = line.partition(" ")
        if SKIP_PERMISSIONS in args:
            return True
        if is_agy(args.strip()):
            return False
        try:
            pid = int(ppid)
        except ValueError:
            return None
    return None


def waiver_answer(command, skip):
    """force_ask for a review-gate waiver, or a deny when agy would skip the prompt or that cannot be told
    (skip: skip_permissions_ancestor's answer)."""
    if skip is False:
        print(json.dumps({"decision": "force_ask",
                          "reason": "This waives part of the review gate. Only the user may approve a waiver: "
                                    f"{command[:300]}"}))
        return 0
    why = ("agy runs with --dangerously-skip-permissions, which skips the prompt" if skip
           else "the hook cannot tell whether agy would ask the user")
    return deny(f"Blocked: review-gate waivers need the user's approval, and {why}. Ask the user to run the "
                "waiver in their own terminal.")


def read_call(payload):
    """(tools, command, folders, body, waiver) to check, or None when this hook is not meant for the tool.
    Raises ValueError on anything unreadable and Refused on a call that must not run."""
    call = payload["toolCall"]
    name = call["name"]
    if not isinstance(name, str):
        raise ValueError("no tool name")
    shell = "run_command" in name  # the matcher is an unanchored regex, so any name holding it is a shell call
    if not shell and not MCP_CREATE.search(name):
        return None
    args = call.get("args") or {}
    if not isinstance(args, dict):
        raise ValueError("tool arguments are not an object")
    command = args.get("CommandLine") if shell else name
    if not isinstance(command, str) or not command.strip():
        raise ValueError("no command")
    own = shell and PLUGIN_FOLDER.search(command) and is_own_gate_call(command)
    if shell and PLUGIN_FOLDER.search(command) and not own:
        raise Refused("Blocked: this command touches the review gate's own files. Change the sources in the "
                      "nousfx repo and run nousfx_sync instead.")
    workspaces = payload["workspacePaths"]
    if not isinstance(workspaces, list) or not all(isinstance(w, str) for w in workspaces):
        raise ValueError("workspacePaths is not a list of folder names")
    workspaces = [w for w in workspaces if os.path.isdir(w)]  # a removed root has nothing to check
    if not workspaces:
        raise ValueError("no usable workspace folder")
    folders = list(workspaces)
    candidate = not shell or bool(CREATE_CANDIDATE.search(command))
    cwd = payload.get("cwd")  # the folder agy started in (NFX-313 item 7); a `cd x &&` inside is the gate's job
    if cwd is not None:
        if not isinstance(cwd, str):
            raise ValueError("cwd is not a folder name")
        if os.path.isdir(cwd):
            folders.append(cwd)
        elif cwd and candidate:
            raise ValueError("cwd is not an existing folder")
    for key, value in args.items():
        if FOLDER_KEY.fullmatch(key) and value not in ("", None):
            folder = os.path.join(workspaces[0], value) if isinstance(value, str) else None  # absolute stays
            if folder and os.path.isdir(folder):
                folders.append(folder)
            elif candidate:  # a folder that does not exist cannot run anything, but a create must not slip by
                raise ValueError(f"argument {key} is not an existing folder")
    body = None if shell else next((args[k] for k in ("body", "Body") if isinstance(args.get(k), str)), None)
    waiver = own == "waiver" or (shell and not own and has_waiver(command))
    return (shells_for(os.name) if shell else (name,)), command, folders, body, waiver


def total_seconds(argv):
    """The --budget hooks.json passes (sync keeps it below the hook's timeout), else TOTAL_SECONDS."""
    try:
        value = float(argv[argv.index("--budget") + 1])
    except (ValueError, IndexError):
        return TOTAL_SECONDS
    return value if 0 < value < float("inf") else TOTAL_SECONDS


def first_block(tools, command, folders, total=TOTAL_SECONDS, body=None):
    """The gate's reason for the first check that blocks, or None. One deadline covers all checks.
    body: a create-PR tool's PR body, handed to the gate as --body-file."""
    if body is None:
        return run_checks(tools, command, folders, total, [])
    with tempfile.TemporaryDirectory(prefix="agy-gate-") as d:
        path = os.path.join(d, "body.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        return run_checks(tools, command, folders, total, ["--body-file", path])


def run_checks(tools, command, folders, total, extra):
    deadline = time.monotonic() + total
    for folder in dict.fromkeys(folders):
        for tool in tools:
            left = deadline - time.monotonic()
            if left <= 0:
                return f"Blocked: the review gate took longer than {total} s."
            try:
                gate_budget = f"{max(0.5, left - 1):.2f}"  # a second less, so the gate itself says it ran out
                r = subprocess.run([sys.executable, "-I", "-B", GATE, "check", "--cwd", folder, "--command", command,
                                    "--tool", tool, "--allow-non-repo", "--budget", gate_budget, *extra],
                                   capture_output=True, text=True, timeout=left, env=CLEAN_ENV)
            except (OSError, subprocess.SubprocessError) as e:
                return f"Blocked: the review gate did not answer ({type(e).__name__})."
            if r.returncode != 0:
                reason = r.stderr.strip()[:1500] or f"Blocked: the review gate exited {r.returncode}."
                return f"[{tool} parser] {reason}" if len(tools) > 1 else reason
    return None


def main(argv):
    try:
        verify_files(argv)
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        call = payload["toolCall"]
        name = call["name"]
        kind = file_kind(name, call.get("args"))
        if kind:
            args = call.get("args") or {}
            if not isinstance(args, dict):
                raise ValueError("tool arguments are not an object")
            reason = file_block(payload, kind, args)
            return deny(reason) if reason else 0
        call = read_call(payload)
    except Refused as e:
        return deny(str(e))
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
        return deny(f"Blocked: the review gate could not read agy's tool call ({type(e).__name__}: {e}).")
    if call is None:
        return 0
    tools, command, folders, body, waiver = call
    reason = first_block(tools, command, folders, total_seconds(argv), body)
    if reason:
        return deny(reason)
    if waiver:
        return waiver_answer(command, skip_permissions_ancestor())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
