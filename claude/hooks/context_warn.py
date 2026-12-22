#!/usr/bin/env python3
"""Remind Claude to run /handoff when the context gets big, before auto-compaction drops details (NFX-188).

PostToolUse and UserPromptSubmit hook (a long autonomous turn has no prompts, so both). It adds one line of context when
the main thread's size crosses a threshold, and never blocks: exit 0 always, and any error prints nothing.

Size: the last main-thread assistant entry's usage in `transcript_path`, read backwards up to BYTE_CAP
(the widest gap between two replies in 60 real transcripts was 3.6 MB). An entry before a
compact boundary does not count, nor does one with no tokens (an API error). Checked on Claude Code 2.1.355; if the
fields change shape, the hook goes quiet. A subagent's call carries `agent_id` and is ignored: its transcript_path can be
the main one.

Thresholds: 150000 tokens, or 60% of the auto-compact window when lower, then 80% of the window. The window is
`autoCompactWindow` in the project's .claude/settings.json, then ~/.claude/settings.json, else DEFAULT_WINDOW. The
project's .nousfx/project.toml overrides either one, in tokens:

    [context_warn]
    first = 100000
    second = 200000

Each threshold warns once, and again only after the size was seen below it. What was said is kept as empty files in
~/.local/state/nousfx/context-warn/. If they cannot be written the hook stays quiet, so it never repeats on every call.
Standard library only; on Python below 3.11 there is no tomllib, so the project.toml override is ignored.
Run as `python3 -I -B context_warn.py`.
"""
import contextlib
import hashlib
import json
import os
import sys
import time

try:
    import tomllib
except ImportError:
    tomllib = None

FIRST_TOKENS = 150_000
FIRST_PERCENT, SECOND_PERCENT = 60, 80
DEFAULT_WINDOW = 300_000
CHUNK = 256 * 1024
BYTE_CAP = 8 * 1024 * 1024
STATE = (".local", "state", "nousfx", "context-warn")
STATE_DAYS = 30
USAGE_KEYS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def lines_backwards(path):
    """The file's lines, last first, reading at most BYTE_CAP bytes. A line the cap cuts is left out.
    `tail` holds the pieces of a line whose start is not read yet, the last piece first."""
    with open(path, "rb") as f:
        pos = f.seek(0, os.SEEK_END)
        floor = max(0, pos - BYTE_CAP)
        tail = []
        while pos > floor:
            size = min(CHUNK, pos - floor)
            pos -= size
            f.seek(pos)
            first, *rest = f.read(size).split(b"\n")
            if rest:
                yield rest.pop() + b"".join(reversed(tail))
                yield from reversed(rest)
                tail = []
            tail.append(first)
        if pos == 0:
            yield b"".join(reversed(tail))


def context_tokens(path):
    """Tokens in the main thread's context at its last reply, or None when that is unknown (also right after a compact).
    Lines without the marker words are not parsed, which keeps this cheap. A line still being written is skipped."""
    for line in lines_backwards(path):
        if b'"usage"' not in line and b"compact_boundary" not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain"):
            continue
        if entry.get("subtype") == "compact_boundary":
            return None
        if entry.get("type") == "assistant":
            usage = entry["message"].get("usage") or {}
            total = sum(usage.get(key) or 0 for key in USAGE_KEYS)
            if total > 0:
                return total
    return None


def read_or_none(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


def tokens_or_none(value):
    """value when it is a positive whole number, else None. A bool is an int to isinstance, so the type is compared."""
    return value if type(value) is int and value > 0 else None


def settings_window(root):
    text = read_or_none(os.path.join(root, ".claude", "settings.json"))
    return tokens_or_none(json.loads(text).get("autoCompactWindow")) if text else None


def thresholds(project, home):
    """(first, second) in tokens."""
    window = settings_window(project) or settings_window(home) or DEFAULT_WINDOW
    text = read_or_none(os.path.join(project, ".nousfx", "project.toml")) if tomllib else None
    override = tomllib.loads(text).get("context_warn", {}) if text else {}
    return (tokens_or_none(override.get("first")) or min(FIRST_TOKENS, window * FIRST_PERCENT // 100),
            tokens_or_none(override.get("second")) or window * SECOND_PERCENT // 100)


def drop_old_state(folder):
    oldest = time.time() - STATE_DAYS * 86400
    for entry in os.scandir(folder):
        with contextlib.suppress(OSError):
            if entry.stat(follow_symlinks=False).st_mtime < oldest:
                os.unlink(entry.path)


def crossed(tokens, limits, session, home):
    """True when this call is the first of the session to see `tokens` past the highest threshold it crosses; records
    every threshold crossed, and re-arms the others. Tool calls run in parallel: the exclusive create of that one
    marker picks the single call that warns."""
    folder = os.path.join(home, *STATE)
    name = hashlib.sha256(session.encode("utf-8")).hexdigest()[:32]
    new = False
    for limit, which in sorted(zip(limits, ("first", "second"))):
        said = os.path.join(folder, f"{name}.{which}")
        if tokens < limit:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(said)
            continue
        new = False
        if not os.path.exists(said):
            os.makedirs(folder, mode=0o700, exist_ok=True)
            with contextlib.suppress(FileExistsError):
                os.close(os.open(said, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                new = True
    return new


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        if data.get("agent_id"):
            return 0
        tokens = context_tokens(data["transcript_path"])
        if tokens is None:
            return 0
        home = os.path.expanduser("~")
        project = os.environ.get("CLAUDE_PROJECT_DIR") or data["cwd"]
        if crossed(tokens, thresholds(project, home), data["session_id"], home):
            text = (f"Context is at {tokens} tokens. Finish the current step, run /handoff, "
                    "then suggest a new session.")
            print(json.dumps({"systemMessage": text, "hookSpecificOutput": {
                "hookEventName": data["hook_event_name"], "additionalContext": text}}))
            drop_old_state(os.path.join(home, *STATE))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
