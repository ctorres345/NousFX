#!/usr/bin/env python3
"""Tell an unattended run that nobody will answer, so it carries the work to a commit instead of stopping (NFX-367).

    python3 -I -B unattended.py      # SessionStart, every source (startup, resume, clear, compact)

A run is unattended when VIA_UNATTENDED is 1, true or yes: the NFX-358 eval runner sets it, and so should any headless
driver (Hermes, a `claude -p` wave). Then the hook adds RULES as context; a compaction or /clear starts a new
SessionStart, so the rules come back. Otherwise it prints nothing, so a session with Cesar there pays nothing and keeps
asking him. The rules only change what happens where a rule would ask or pause; every hook and the gate still apply.
Never blocks: exit 0 always, and any error prints nothing.
"""
import json
import os
import sys

RULES = """Unattended run (VIA_UNATTENDED is set): nobody will answer. A question, a pause or a printed command for a person ends the run and the work is lost. For this session these rules win over the ones that ask:
- Never stop between steps or at a skill's phase break (review-loop, simplify, ticket-check): when a step ends, start the next one in the same turn. End only when the task is done or a safety block stops you.
- Where a rule says to ask or offer (the PR question, /handoff, /clear, Fable), do not: take the safe default and list each choice in your final message, and in the PR body if there is one, under "Decisions made without you".
- Branch: a branch the task names wins over the `<prefix>/<KEY>` rule; without one, stay on the current branch if it is a ticket branch, else create `<prefix>/<KEY>`. Never ask about the branch.
- Commit your reviewed work with plain `git commit -m` or `-F` (the repo's git identity is already set). Never `git -c`, `--author`, `--no-verify` or git variables. Open a PR only if the task says to; otherwise stop after the commit.
- Safety blocks stay: never skip or override the review gate, lower a tier, work around a hook, push to the default branch or merge. If one blocks you or a commit is refused, stop and say why in the final message."""


def unattended(env=os.environ):
    return env.get("VIA_UNATTENDED", "").strip().lower() in ("1", "true", "yes")


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        if not unattended() or data.get("hook_event_name") != "SessionStart" or data.get("agent_id"):
            return 0
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": RULES}}))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
