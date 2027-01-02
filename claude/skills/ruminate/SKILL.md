---
name: ruminate
description: Mine a project's past Claude Code chats for corrections and preferences the user gave 2 or more times that no memory note, rule, check or watch-ledger slug covers yet, then save each approved one. Use when asked to ruminate, mine my history, or find what I keep correcting.
argument-hint: "[--from YYYY-MM-DD] [--to YYYY-MM-DD] (default: the last 30 days)"
---

Mine the past chats of the current project (the git top level) for: $ARGUMENTS

A retro only sees what reached a PR. This skill reads the chats themselves and finds what Cesar had to say twice. Steps 1 to 5 write nothing except a temp folder outside the repo. Step 6 writes only what Cesar says yes to, one line at a time.

Idea and extractor adapted from brainmaxxing's `ruminate` skill (MIT, github.com/poteto/brainmaxxing at ec4d8e4; notice in `NOTICE.md`). NousFX keeps no `brain/` folder: findings go to the watch ledger, project memory or a ticket.

## 1. Extract

Use `python` on Windows.

```bash
python3 -I ~/.agents/skills/ruminate/scripts/extract_conversations.py --repo . [--from YYYY-MM-DD] [--to YYYY-MM-DD]
```

No range given: pass `--from` 30 days ago and say so. It reads `~/.claude/projects/<slug>/*.jsonl` for the main checkout and all its worktrees, keeps only what Cesar typed and the assistant's text, redacts secret-shaped strings, and writes to `~/Releases/<project>/ruminate/<today>/` (the docstring has the details). Batches are capped by bytes (`--max-batch-bytes`, default 250000), so one batch fits a helper. Exit 2 is refused input: read the message (a non-empty folder means today's run is still there; run `--cleanup` on it). Exit 3 means no chats in range: say so and stop.

stdout is JSON: `out_dir` (the temp folder, used below), the batch manifests, their bytes and the count of conversations. Never read the raw JSONL or the extracted text yourself; the helpers do.

## 2. List what is already covered

Write `known.md` in the temp folder, short, one line each:
- Each note's `description` from the project's memory folder (`~/.claude/projects/<slug>/memory/`) and the lines of its `MEMORY.md`.
- `python3 -B ~/.agents/skills/review-loop/scripts/session_report.py watch list` (run from the repo): each slug and its meaning. If it fails, say so and go on.
- The headings and bullet starts of `~/.claude/CLAUDE.md` and the project's `CLAUDE.md` or `AGENTS.md`.

## 3. Helpers read the batches

One helper per batch, at most 3 at a time (start the next when one returns). Use the Agent tool with `subagent_type: general-purpose` and `model: sonnet` (`haiku` when budget mode is on). Each prompt is `references/helper-prompt.md` with its batch manifest, `known.md` and its output path `findings_<N>.md` in the temp folder filled in. Helpers only read and write that one file.

## 4. Merge and count

Read every `findings_<N>.md`. Merge findings that are the same correction in other words. The evidence count is the number of distinct sessions (the `# session` header; parts of one session count once).

- **2 or more** sessions, and not covered by anything in `known.md`: a candidate.
- **One-off** (1 session): not proposed. Give only their count, and one line each if Cesar asks.
- Covered already: drop it. If a memory note or rule says the opposite of what Cesar now wants, that is a candidate at any count: propose running `memory-upkeep` or a ticket to fix the rule.

Discard hard. Three real findings beat nine noisy ones. Before proposing a candidate, grep the memory folder and the rules for its key words once more.

## 5. Show the table

| # | Finding | Evidence | Cesar's words | Proposed place |
|---|---|---|---|---|

- Evidence: the count, then the sessions' dates and ticket keys.
- Cesar's words: one short quote (at most 200 characters) from a helper's file. Never quote a string that looks like a token, key, password or `[redacted]`; paraphrase instead.
- Proposed place, by after-merge's `references/retro.md` fix order (take the first level that can do the job):
  1. **Ticket draft** when a script, check, test or hook could stop it. Harness mistakes are NousFX tickets; project mistakes go to the project's tracker. A wish for a rule or skill change is a ticket too.
  2. **Watch ledger** when it is a mistake Claude repeats that a later fix could catch but the count or cost is not yet worth a ticket. One row per distinct ticket key from the headers; a session with no ticket key cannot be a row.
  3. **Memory note** for a project fact or a preference of Cesar's that only judgment can follow.

End with the one-off count and "Reply yes, no or a change for each line."

## 6. Apply on yes per line

Nothing is written until Cesar answers. Apply only the lines he says yes to, as he changed them:
- **Watch ledger**: `python3 -B ~/.agents/skills/review-loop/scripts/session_report.py watch add --slug <kebab> --ticket <KEY> --evidence <pointer> --note "<one line>"` from the repo, once per ticket key; reuse a listed slug for the same mistake, `--new` only for a new one; outside NousFX add `--harness` or `--project` as `retro.md` says. Evidence is a pointer (a PR, SHA or URL), never the transcript path.
- **Memory note**: update the note for that subject in the project's memory folder, or start one with `name` and `description` front matter, and add its line to `MEMORY.md`. One note per subject.
- **Ticket**: file it as after-merge's `references/retro.md` "Filing" says (search first, at most 2, `needs-triage` and `agent-filed`), naming the sessions' dates and tickets as evidence.

Then report what was written, one line each.

## 7. Clean up

```bash
python3 -I ~/.agents/skills/ruminate/scripts/extract_conversations.py --cleanup <out_dir>
```

Run it even when Cesar says no to every line or the run stops early. It deletes only a folder the script made; a folder a crash left behind is deleted by the next run after a day. Never copy the temp files into the repo, a PR or a ticket.

## Do not

- Write to memory, the ledger or Jira without Cesar's yes per line.
- Never edit rules or skills from here: an approved rule or skill change becomes a ticket.
- Read agy transcripts (out of scope) or run this on a schedule.
