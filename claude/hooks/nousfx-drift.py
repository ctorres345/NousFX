#!/usr/bin/env python3
"""NousFX session-start drift warning (SessionStart hook for Claude Code and agy). NFX-57, NFX-317.

Tells me when this machine's harness is behind, so the Mac and the Windows PC do not drift apart:
  1. the installed files differ from what sync would write (`nousfx_sync.py --check --summary`);
  2. my local NousFX clone is behind origin/main (the origin/main of the last fetch);
  3. the generated rules are over their byte budget or repeat a harness rule (the summary's `rules`, NFX-78).
     Sync exits 0 for that, since the budget only warns.
It prints one JSON line (a message for me and the same text as context for the model), or nothing.

Rules this file keeps:
  - It never fixes anything: no sync, no pull. The only write is the background `git fetch`
    that keeps origin/main fresh for the NEXT session (never waited for, at most every 10 minutes).
  - It never fails the session start: every error, timeout or odd output means "say nothing", exit 0.
  - It stays under a 2 second budget; whatever is not finished by then is skipped quietly.
  - It checks only from `main` (NFX-109): on a feature branch the clone's own sync script and files would run at
    every session start and their output would reach the model. A detached HEAD counts as main only when it
    equals origin/main. Anywhere else it prints one note for me (not the model) and runs no check. If git
    cannot say where the clone is, it says nothing.
  - Standard library only. The hook changes into the clone first, so on Windows a `git.exe` sitting in the
    project I opened is never the one that runs.

Arguments (sync writes them into the hook command): --repo DIR --tools claude[,agy] [--format claude|agy].
Test seams: --home, --state-home (passed on to sync), --platform posix|windows and --budget SECONDS, so a loaded
machine cannot fail a test. Sync never writes --budget into the hook command: a real session keeps the 2 seconds.
"""
import argparse
import json
import os
import subprocess
import sys
import time

BUDGET = 2.0  # seconds for the whole hook
GIT_BUDGET_SHARE = 0.3
FETCH_EVERY = 600  # seconds between background fetches


def run(cmd, cwd, timeout):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def rules_issue(counts):
    """The summary's rules numbers (bytes, budget, repeats as ints) when the rules are over budget or repeat a
    harness rule, else None."""
    rules = counts.get("rules") if isinstance(counts, dict) else None
    try:
        rules = {k: int(rules[k]) for k in ("bytes", "budget", "repeats")}
    except (TypeError, KeyError, ValueError):
        return None
    return rules if rules["bytes"] > rules["budget"] or rules["repeats"] > 0 else None


def drift_counts(args, deadline):
    """(counts, stale) from sync's summary, or None when it says clean or cannot be trusted. stale is True
    when sync exits 1 (files to write); an exit 0 counts only for a rules warning."""
    sync = os.path.join(args.repo, "scripts", "nousfx_sync.py")
    # -E -s: PYTHON* variables and user site-packages must not shadow the standard library. Not -I: sync
    # imports its sibling modules, and -I would leave its own folder off the module path.
    cmd = [sys.executable, "-E", "-s", "-B", sync, "--check", "--summary", "--tools", args.tools]
    for flag, value in (("--home", args.home), ("--state-home", args.state_home)):
        if value:
            cmd += [flag, value]
    left = deadline - time.monotonic()
    r = run(cmd, args.repo, left) if left > 0 else None
    if r is None or r.returncode not in (0, 1):  # 0 = in step; 2 or a crash = nothing to trust
        return None
    try:
        counts = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if not isinstance(counts, dict) or (r.returncode == 0 and not rules_issue(counts)):
        return None
    return counts, r.returncode == 1


def clone_position(args, deadline):
    """"main" when the clone is on main, or detached at origin/main; a label ("branch x" or "detached at abc1234")
    for anywhere else; None when git cannot say."""
    def git(*cmd):
        left = min(args.budget * GIT_BUDGET_SHARE, deadline - time.monotonic())
        r = run(["git", *cmd], args.repo, left) if left > 0 else None
        return r.stdout.strip() if r is not None and r.returncode == 0 else None

    head = git("rev-parse", "HEAD")
    if not head:
        return None
    branch = git("symbolic-ref", "-q", "--short", "HEAD")
    if branch:
        return "main" if branch == "main" else f"branch {branch[:60]}"
    origin = git("rev-parse", "--verify", "-q", "refs/remotes/origin/main")  # full ref: a local `origin/main` branch or tag must not win
    if origin is None:  # no origin/main, or git ran out of time: cannot say
        return None
    return "main" if head == origin else f"detached at {head[:7]}"


def commits_behind(args, deadline):
    left = min(args.budget * GIT_BUDGET_SHARE, deadline - time.monotonic())
    r = run(["git", "rev-list", "--count", "HEAD..origin/main"], args.repo, left) if left > 0 else None
    if r is None or r.returncode != 0:
        return 0
    try:
        return max(int(r.stdout.strip()), 0)
    except ValueError:
        return 0


def start_background_fetch(args):
    """Refresh origin/main for the next session. Never waited for; skipped when one ran recently."""
    try:
        stamp = os.path.join(args.repo, ".git", "FETCH_HEAD")
        if os.path.exists(stamp) and time.time() - os.path.getmtime(stamp) < FETCH_EVERY:
            return
        kwargs = {"cwd": args.repo, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                  "stderr": subprocess.DEVNULL}
        # never ask for a password: no terminal here, and a credential helper must not pop a window
        kwargs["env"] = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
        if os.name == "nt":  # the real OS, not the --platform test seam (Popen rejects creationflags on POSIX)
            kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(["git", "fetch", "--quiet", "origin", "main"], **kwargs)
    except (OSError, ValueError):
        pass


def plural(n, noun):
    return f"{n} {noun}" + ("" if n == 1 else "s")


def sync_command(args):
    win = args.platform == "windows" or (args.platform is None and os.name == "nt")
    sync = f"{'python' if win else 'python3'} -B scripts/nousfx_sync.py"
    return sync + (f" --tools {args.tools}" if args.tools != "claude" else "")


def rules_message(args, rules):
    """One line for rules that are over budget or repeat the harness: sync's dry run lists the details."""
    parts = []
    if rules["bytes"] > rules["budget"]:
        parts.append(f"{rules['bytes']} bytes, over the {rules['budget']} byte budget")
    if rules["repeats"]:
        parts.append(f"{plural(rules['repeats'], 'sentence')} in my local files "
                     f"{'repeats' if rules['repeats'] == 1 else 'repeat'} a harness rule")
    return (f"NousFX rules: {' and '.join(parts)}. Run {sync_command(args)} --dry-run in {args.repo} "
            f"to see which, then trim the local files (docs/sync.md).")


def message(args, counts, behind):
    sync = sync_command(args)
    if counts:
        parts = []
        if counts.get("files"):
            parts.append(plural(counts["files"], "file"))
        if counts.get("skills"):
            parts.append(f"{plural(counts['skills'], 'skill')} {'needs' if counts['skills'] == 1 else 'need'} a decision")
        if counts.get("outside"):
            parts.append(f"{plural(counts['outside'], 'outside skill')} to fetch")
        head = "NousFX on this machine is out of date" + (f" ({', '.join(parts)})" if parts else "")
        if behind:
            head += f", and the clone is {plural(behind, 'commit')} behind origin/main"
    else:
        head = f"Your NousFX clone is {plural(behind, 'commit')} behind origin/main"
    action = f"Run git pull, then {sync}" if behind else f"Run {sync}"
    return f"{head}. {action} in {args.repo}."


def emit(text, fmt, user_only=False):
    if fmt == "agy":
        msg = {"systemMessage": "", "metadata": {"user_markdown": text}} if user_only else {"systemMessage": text}
        print(json.dumps({"injectSteps": [{"systemMessage": msg}]}))
        return
    if user_only:
        print(json.dumps({"systemMessage": text}))
    else:
        print(json.dumps({"systemMessage": text,
                          "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))


def main(argv=None):
    started = time.monotonic()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--tools", default="claude")
    ap.add_argument("--format", choices=("claude", "agy"), default="claude")
    ap.add_argument("--home")
    ap.add_argument("--state-home")
    ap.add_argument("--platform", choices=("posix", "windows"))
    ap.add_argument("--budget", type=float, default=BUDGET)
    args, _ = ap.parse_known_args(argv)
    if not os.path.isfile(os.path.join(args.repo, "scripts", "nousfx_sync.py")):
        return 0  # no clone on this machine: nothing to compare
    # Windows looks for a bare `git` in this process's own folder first, and Claude Code starts the hook in
    # the project I opened. Standing in the clone makes that folder one of mine.
    os.chdir(args.repo)
    start_background_fetch(args)  # first, so a slow check can never starve it; it is not waited for
    deadline = started + args.budget
    where = clone_position(args, deadline)
    if where is None:
        return 0
    if where != "main":  # a note for me only: nothing from a branch reaches the model
        emit(f"NousFX drift check skipped: the clone at {args.repo} is on {where}, not main.",
             args.format, user_only=True)
        return 0
    counts, stale = drift_counts(args, deadline) or (None, False)
    behind = commits_behind(args, deadline)
    rules = rules_issue(counts)
    if not stale and not behind and not rules:
        return 0
    lines = [message(args, counts if stale else None, behind)] if stale or behind else []
    if rules:
        lines.append(rules_message(args, rules))
    text = "\n".join(lines)
    emit(text, args.format)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:  # a warning must never fail or hang the start of a session
        sys.exit(0)
