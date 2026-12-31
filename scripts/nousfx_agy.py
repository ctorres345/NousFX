"""nousfx_agy: generate the agy (Antigravity CLI) plugin files. Used by nousfx_sync.py.

Sync owns one folder, <home>/.gemini/config/plugins/nousfx/:
  plugin.json       the plugin manifest
  rules/AGENTS.md   generated header + neutral rules + agy overlay + local.md + local.agy.md
  hooks.json        the review gate, the file-tool deny list and the device guard (PreToolUse) and the SessionStart
                    drift hook (nousfx-drift.py)
  hooks/            agy_gate.py (harness/agy), the gate/parser/drift copies (claude/hooks), deny-list.json (generated)
(skills/<name> links come from nousfx_skills.plan). Nothing else under .gemini is touched.
"""
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

import nousfx_deny
import nousfx_prefix

PLUGIN_REL = os.path.join(".gemini", "config", "plugins", "nousfx")
MAX_BYTES = 24000
GATE_FILES = ("review-gate.py", "pr_create_parser.py")  # copied from claude/hooks next to the adapter
MARK_FILES = ("git_refs.py",)  # also copied, not hashed: only --mark and run-check import it, lazily, never the hook or `check` (NFX-108)
DRIFT_FILE = "nousfx-drift.py"  # copied from claude/hooks for the SessionStart hook (NFX-317)
DRIFT_TIMEOUT = 5  # seconds; the hook keeps its own 2 s budget and skips quietly past it
MIN_SESSION_START_VERSION = (1, 5, 18)  # NFX-313 proved SessionStart on 1.5.18+; 1.5.0 lacked it
GUARD_FILE = "device_guard.py"  # copied from claude/hooks: no new devices without Cesar's OK (NFX-341)
GUARD_TIMEOUT = 5
GUARD_MATCHER = "run_command"
ADAPTER = "agy_gate.py"  # copied from harness/agy
GATE_BUDGET = 55  # seconds the gate may take; it blocks when they run out (NFX-102)
GATE_TIMEOUT = GATE_BUDGET + 5  # the hook's own limit: a hook that times out lets the call through
MATCHER = "run_command|.*create_pull_request"  # shell calls and any create-PR tool (regex on the tool name)
# agy's file tools (NFX-313 item 2: read_file, write_file, edit_file; view_file is hooks.md's name). The adapter
# also checks a longer name the unanchored regex catches when it carries a path argument; others are left to agy.
FILE_MATCHER = "read_file|view_file|write_file|edit_file"
DENY_LIST_FILE = "deny-list.json"  # generated next to the adapter, hash-pinned as the fourth --expect entry
MANUAL_DRIFT_LINE = (
    '- agy has no session-start hook. At the start of a session, run '
    '`python3 -B "{{NOUSFX_REPO}}/scripts/nousfx_sync.py" --check --summary --tools agy` (`python` on Windows). '
    'If it exits 1, tell the user in one line that this machine is out of date and that the same command '
    'without `--check --summary` updates it. Never run the sync yourself.'
)

CLAUDE_ONLY_TERMS = (
    r"Skill tool", r"ToolSearch", r"\bOpus\b", r"\bHaiku\b", r"\bFable\b", r"\bSonnet\b",
    r"\bExplore\b", r"CLAUDE\.md", r"~/\.claude", r"/goal\b", r"review-gate\.py",
    r"subagent_type", r"Claude Code",
)


def plugin_dir(home):
    return os.path.join(home, PLUGIN_REL)


def claude_only_terms(text):
    """The Claude-only terms found in text, in CLAUDE_ONLY_TERMS order."""
    return [t for t in CLAUDE_ONLY_TERMS if re.search(t, text)]


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


REPO_PLACEHOLDER = "{{NOUSFX_REPO}}"  # in the agy overlay: where this machine's clone is


# A setting in local.md, not a rule: read by nousfx_sync.rules_budget and left out of the generated rules.
BUDGET_LINE = re.compile(r"^[ \t]*rules-budget:[ \t]*(\d+)[ \t]*(?:\n|$)", re.M)
HEADER_END = " -->\n\n"


def header_path(path, home):
    """A source path for the header: `~/...` under home (stable however the home was spelled), else as is."""
    if not home:
        return path
    try:
        rel = os.path.relpath(path, home)
    except ValueError:  # another Windows drive
        return path
    return path if rel.startswith("..") else "~/" + rel.replace(os.sep, "/")


def assemble_rules(sources, SyncError, edit=None, home=None, settings=None):
    """Header + each found source, in order. The header holds a hash of the source texts (never their paths
    or the commit) and names the files it was made from. `edit(label, text)` may rewrite a source first.
    `settings` (local.toml) goes into the hash and the names when it exists, never into the rules."""
    parts, used, digest = [], [], hashlib.sha256()
    for label, path, required in sources:
        text = _read(path)
        if text is None:
            if required:
                raise SyncError(f"missing {label}: {path}", 2)
            continue
        if edit:
            text = edit(label, text)
        digest.update(f"{label}\0{text}\0".encode("utf-8"))
        used.append(header_path(path, home))
        part = (BUDGET_LINE.sub("", text) if label == "local file" else text).strip("\n")  # only local.md sets it
        if part:
            parts.append(part)
    text = _read(settings) if settings else None
    if text is not None:
        digest.update(f"local settings\0{text}\0".encode("utf-8"))
        used.append(header_path(settings, home))
    header = (f"<!-- generated by nousfx_sync src:{digest.hexdigest()[:12]}. "
              f"Do not edit; change the sources and re-run.\nsources: {', '.join(used)}{HEADER_END}")
    return header + "\n\n".join(parts) + "\n"


def rules_body(text):
    """The generated rules without their header: what the budget measures."""
    return text.split(HEADER_END, 1)[-1]


def rule_sources(repo, state, tool):
    """(label, path, required) for one tool's rules: the harness files first, then the local layers.
    The labels go into the header hash, so they never change."""
    name = "Claude" if tool == "claude" else tool
    return [("neutral rules", os.path.join(repo, "harness", "AGENTS.md"), True),
            (f"{name} overlay", os.path.join(repo, "harness", "overlays", f"{tool}.overlay.md"), True),
            ("local file", os.path.join(state, "local.md"), False),
            (f"{name} local file", os.path.join(state, f"local.{tool}.md"), False)]


AGY_VERSION_CACHE = "agy-version.json"


def parse_agy_version(text):
    m = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", text or "")
    return tuple(int(g) for g in m.groups()) if m else None


def detect_agy_version(state=None, write_cache=False):
    override = os.environ.get("NOUSFX_AGY_VERSION", "").strip()
    if override:
        return parse_agy_version(override)
    return detect_cli_version("agy", AGY_VERSION_CACHE, state, write_cache)


def detect_cli_version(name, cache_file, state=None, write_cache=False, timeout=2):
    """`<name> --version` as an (x, y, z) tuple, or None when the CLI is missing or answers oddly. Cached in
    <state>/<cache_file>, keyed by the binary's real path, mtime and size; only write_cache=True writes it.
    Shared by agy and Claude Code (nousfx_release.py, NFX-354)."""
    exe = shutil.which(name)
    if not exe:
        return None
    cache_path = os.path.join(state, cache_file) if state else None
    key = None
    try:
        real = os.path.realpath(exe)
        st = os.stat(real)
        key = {"path": real, "mtime_ns": st.st_mtime_ns, "size": st.st_size}
    except OSError:
        pass
    if cache_path and key:
        try:
            with open(cache_path, encoding="utf-8") as f:
                cached = json.load(f)
            if (isinstance(cached, dict) and all(cached.get(k) == key[k] for k in key)
                    and isinstance(cached.get("version"), list) and len(cached["version"]) == 3
                    and all(type(x) is int for x in cached["version"])):
                return tuple(cached["version"])
        except (OSError, ValueError, TypeError):
            pass
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    ver = parse_agy_version(r.stdout + "\n" + r.stderr) if r.returncode == 0 else None
    if write_cache and cache_path and key and ver is not None and not os.path.islink(cache_path):
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            tmp = f"{cache_path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({**key, "version": list(ver)}, f)
            os.replace(tmp, cache_path)
        except OSError:
            pass
    return ver


def supports_session_start(agy_version=None, state=None):
    ver = detect_agy_version(state=state) if agy_version is None else agy_version()
    return ver is None or ver >= MIN_SESSION_START_VERSION


def build_rules(repo, state, SyncError, repo_text=None, home=None, prefix=None, session_start=True):
    put_prefix = nousfx_prefix.edit(state, SyncError, prefix)

    def fill(label, text):
        text = put_prefix(label, text)
        if label == "agy overlay":
            if not session_start:
                text = text.rstrip("\n") + "\n" + MANUAL_DRIFT_LINE + "\n"
            text = text.replace(REPO_PLACEHOLDER, repo_text or repo)
        return text
    out = assemble_rules(rule_sources(repo, state, "agy"), SyncError, fill, home, nousfx_prefix.path(state))
    size = len(out.encode("utf-8"))
    if size > MAX_BYTES:
        raise SyncError(f"agy rules are {size} bytes, over the {MAX_BYTES} byte limit. "
                        "Shorten the sources. Nothing was written.", 2)
    return out


def manifest_text():
    """plugin.json text. Also used for a project's plugin folder, which carries only MCP."""
    manifest = {"name": "nousfx", "description": "NousFX rules and skills, generated by nousfx_sync"}
    return json.dumps(manifest, indent=2) + "\n"


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def deny_list_text(state, home, SyncError, native=lambda p: p):
    """deny-list.json for the adapter's file-tool check: the same Read and Edit deny rules Claude gets (minus the
    deny.toml exclusions), as bare patterns, and the folders no file tool may touch (the state home)."""
    lists = {"read": [], "edit": []}
    for rule in nousfx_deny.wanted_rules(nousfx_deny.load_excludes(state, SyncError)):
        tool, pattern = nousfx_deny._RULE.match(rule).groups()
        lists["read" if tool == "Read" else "edit"].append(pattern.removeprefix("//**/"))
    data = {"generated_by": "nousfx_sync; do not edit (the hook denies every call when it no longer matches)",
            **lists, "no_access_dirs": [native(state)]}
    return json.dumps(data, indent=2) + "\n"


def hooks_text(adapter_path, python, hashes, drift=None, guard_path=None):
    """hooks.json: run the adapter before every shell command and file tool (and optionally the SessionStart
    drift hook). -I keeps PYTHONPATH from shadowing the stdlib. hashes (adapter, gate, parser, deny list) go into
    the command: the adapter denies when a file no longer matches."""
    hook = {"type": "command", "timeout": GATE_TIMEOUT,
            "command": f'{python} -I -B "{adapter_path}" --budget {GATE_BUDGET} --expect {",".join(hashes)}'}
    cfg = {"nousfx-review-gate": {"PreToolUse": [{"matcher": MATCHER, "hooks": [hook]},
                                                 {"matcher": FILE_MATCHER, "hooks": [dict(hook)]}]}}
    if guard_path:
        guard = {"type": "command", "timeout": GUARD_TIMEOUT, "command": f'{python} -I -B "{guard_path}" --format agy'}
        cfg["nousfx-device-guard"] = {"PreToolUse": [{"matcher": GUARD_MATCHER, "hooks": [guard]}]}
    if drift:
        drift_path, repo, tools = drift
        cfg["nousfx-drift"] = {
            "SessionStart": [{
                "type": "command",
                "timeout": DRIFT_TIMEOUT,
                "command": f'{python} -I -B "{drift_path}" --repo "{repo}" --tools {",".join(tools)} --format agy',
            }]
        }
    return json.dumps(cfg, indent=2) + "\n"


def plan_agy(repo, home, state, SyncError, python="python3", native=lambda p: p, prefix=None,
             tools=("agy",), agy_version=None):
    """{absolute path: text} for plugin.json, rules/AGENTS.md, hooks.json and hooks/*.
    python and native (path -> the form the hook command needs) differ on Windows."""
    session_start = supports_session_start(agy_version, state=state)
    base = plugin_dir(home)
    wanted = {os.path.join(base, "plugin.json"): manifest_text(),
              os.path.join(base, "rules", "AGENTS.md"): build_rules(
                  repo, state, SyncError, native(repo), home, prefix, session_start=session_start)}
    sources = [(os.path.join(repo, "harness", "agy", ADAPTER), ADAPTER)]
    extra = (*GATE_FILES, *MARK_FILES, GUARD_FILE) + ((DRIFT_FILE,) if session_start else ())
    sources += [(os.path.join(repo, "claude", "hooks", name), name) for name in extra]
    texts = {}
    for src, name in sources:
        text = _read(src)
        if text is None:
            raise SyncError(f"missing agy gate source: {src}", 2)
        texts[name] = wanted[os.path.join(base, "hooks", name)] = text
    deny_list = wanted[os.path.join(base, "hooks", DENY_LIST_FILE)] = deny_list_text(state, home, SyncError, native)
    hashes = [sha256(texts[name]) for name in (ADAPTER, *GATE_FILES)] + [sha256(deny_list)]
    drift = (native(os.path.join(base, "hooks", DRIFT_FILE)), native(repo), tools) if session_start else None
    wanted[os.path.join(base, "hooks.json")] = hooks_text(
        native(os.path.join(base, "hooks", ADAPTER)), python, hashes, drift=drift,
        guard_path=native(os.path.join(base, "hooks", GUARD_FILE)))
    return wanted


def self_test(base, SyncError):
    """Run the written hook as agy would, with the command from hooks.json: a PR create in a repo on a wrong
    branch must be denied by the branch rule, a harmless command must get no answer, reading the review marker
    (a deny deny.toml cannot drop) must be denied and reading a normal file must get no answer (NFX-318). A broken, missing or always-allow adapter
    fails one of them."""
    try:
        with open(os.path.join(base, "hooks.json"), encoding="utf-8") as f:
            groups = json.load(f)["nousfx-review-gate"]["PreToolUse"]
        command = groups[0]["hooks"][0]["command"]
        if not any(g.get("matcher") == FILE_MATCHER and g["hooks"][0]["command"] == command for g in groups[1:]):
            raise ValueError(f"no {FILE_MATCHER} group running the same adapter command")
        argv = [a.strip('"') for a in shlex.split(command, posix=os.name != "nt")]
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
        raise SyncError(f"agy gate self-test failed: cannot read the hook command from hooks.json ({e}).")
    with tempfile.TemporaryDirectory(prefix="nousfx-agy-selftest-") as d:
        # no inherited GIT_DIR and friends: run from a git hook they would point at another repo
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_CONFIG_SYSTEM": os.devnull}
        for git in (["init", "-q", "-b", "selftest/none"],
                    ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init"]):
            if subprocess.run(["git", *git], cwd=d, capture_output=True, env=env).returncode:
                raise SyncError("agy gate self-test could not create a temp git repo")

        def run(command, tool="run_command", key="CommandLine"):
            payload = {"toolCall": {"name": tool, "args": {key: command}}, "workspacePaths": [d]}
            try:
                r = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True, timeout=60, env=env)
            except (OSError, subprocess.SubprocessError) as e:
                return None, f"{type(e).__name__}: {e}"
            try:
                out = json.loads(r.stdout) if r.stdout.strip() else {}
            except ValueError:
                return r.returncode, "unreadable"
            return r.returncode, (out.get("decision"), out.get("reason", "")) if out else None
        blocked, allowed = run("gh pr create"), run("git status")
        secret = run(os.path.join(d, ".git", "claude-review-ok"), "read_file", "Path")  # deny.toml cannot drop it
        normal = run(os.path.join(d, "notes.txt"), "read_file", "Path")
    denied_by_branch_rule = (blocked[0] == 0 and isinstance(blocked[1], tuple) and blocked[1][0] == "deny"
                             and "/<JIRA-KEY>" in blocked[1][1])
    if not denied_by_branch_rule or allowed != (0, None):
        raise SyncError(f"agy gate self-test failed: PR create gave {blocked} (want a deny for the branch name), "
                        f"harmless command gave {allowed} (want (0, None)). Fix the adapter source and run "
                        f"sync again; --restore undoes the files a run wrote.")
    secret_denied = (secret[0] == 0 and isinstance(secret[1], tuple) and secret[1][0] == "deny"
                     and "claude-review-ok" in secret[1][1])
    if not secret_denied or normal != (0, None):
        raise SyncError(f"agy gate self-test failed: read_file of the review marker gave {secret} (want a deny), read_file of a "
                        f"normal file gave {normal} (want (0, None)). Fix the adapter source and run sync again; "
                        f"--restore undoes the files a run wrote.")
