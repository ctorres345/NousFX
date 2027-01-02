---
name: reflect
description: Save what was learned in a session that has no ticket, so a correction is not lost when no after-merge retro runs. Use when the user says "reflect" or "remember this", when wrapping up a session where the user corrected you, or after learning a project fact a later session would have to ask again.
argument-hint: "[optional focus]"
---

Look back over this session and save each lasting lesson in the one place where it will help most. $ARGUMENTS

A ticket that merges gets a retro from `after-merge`, so its lessons are kept. A session with no ticket (a question, a quick fix, a setup chat) has no retro, and a correction the user gave there is lost with the context. This skill is that missing step. `after-merge` never calls it, and it does not replace the retro.

Adapted from the `reflect` skill in brainmaxxing by Lauren Tan (MIT, github.com/poteto/brainmaxxing, commit ec4d8e4). NousFX keeps its routing idea and drops the `brain/` folder: notes go to Claude Code's memory, and anything about the harness becomes a ticket.

## 1. Read what is already saved

Run the memory check for the project first (`python` on Windows):

```bash
python3 -I ~/.agents/skills/memory-upkeep/scripts/check_memory.py <project folder> --json
```

Exit 0 means no findings and exit 1 means findings; both are normal, so read the JSON. It gives the project's memory folder (`memory`, the main checkout's folder even from a worktree) and its findings. Keep the findings as the "before" list. Then read that folder's `MEMORY.md` and the notes whose names touch this session.

- `memory` is null with a `memory-missing` finding: the project has no folder yet. It is the "looked in" path from that finding's evidence plus `/memory` (Claude Code's `~/.claude/projects/<slug of the main checkout>/memory`). Step 4 creates it with a `MEMORY.md`.
- Exit 2 or 3: the check could not run (the reason is on stderr). Write no notes; print them in the reply for the user to save, and put "check could not run" on the summary's Check line.

## 2. Find the lessons

Scan the session for:
- corrections the user gave, and mistakes you made and fixed;
- the user's preferences and ways of working;
- project facts you had to discover (a gotcha, a command that works, a decision and its reason);
- tool or library quirks;
- steps you repeated by hand that a script could do.

Keep a lesson only if it passes the **durability test: would this help a different task in this project, weeks from now?** A detail that only matters to this session (a file you were editing, a temporary error, today's plan) fails it.

Skip what is already recorded: a memory note that says it, the repo (code, `CLAUDE.md`, docs, rules), or git history and tickets. If a note says it in part, it gets updated in step 4, not duplicated.

Nothing found is a normal result: say "nothing to save" in the summary.

## 3. Route each lesson, in this order

Take the first destination that fits.

1. **Can a check, a test or a script enforce it?** Then it becomes a **ticket draft**, not a note: a check stops the mistake, while a note only asks the next session to remember.
2. **Is it a fact or preference about this project?** Then it becomes a **memory note** (step 4).
3. **Is it about a skill, a rule, a hook or the sync?** Then it becomes a **ticket draft** in the NousFX project (NFX). A user preference stays a memory note (step 2) while it is about this project; once it should hold in every project, it is a rule change and goes here instead.

**Never edit rules or skills from this skill**, not even a one-line fix: rules and skills change only through a ticket, a review and the review gate. The same goes for `CLAUDE.md`, `AGENTS.md` and the harness files.

Ticket drafts use the project's ticket template (`docs/agents/ticket-template.md` in NousFX) and carry the labels `needs-triage` and `agent-filed`, never `ready-for-agent`. Show each draft to the user; **file it only after the user says yes to that draft**. Before filing, search the tracker for a similar open ticket and comment there instead when one matches. A project with no tracker keeps the draft in the reply.

## 4. Write the memory notes

- **One note per subject**, such as a system, a tool or the user's working style, never one note per fact. Look for the note that already covers the subject and update it; create a new one only when none does.
- A new note starts with frontmatter:

  ```markdown
  ---
  name: <kebab-case subject>
  description: <one line, under 80 characters, saying when to read it>
  type: <user | feedback | project | reference>
  ---
  ```

  The file name is the `name` plus `.md`.
- Write the lesson and its reason in a line or two. For a correction, say what to do, not only what went wrong.
- Add a line linking each new note in `MEMORY.md` (`- [name](name.md): description`). Change no other index line except one your note makes out of date. `MEMORY.md` holds links only, never notes.
- Put a path, a function or a branch in backticks only if it really exists: the memory check treats backticked text as a claim about the repo.
- Do not copy a sentence from another note; link the note instead. Six or more words in common count as a duplicate.
- Never write a secret, a token or a credential value. Point to where it is kept instead.
- Writing is refused (a declined prompt, or agy without access to the folder): print the note in the reply for the user to save, and do not try again this session.

Then run the check from step 1 again. Every finding that was not in the "before" list is yours, including those on `MEMORY.md` (a dangling or missing index, an index too long): fix it and run the check again until none is left. A finding is old only when its kind, its file and its evidence with the numbers taken out all match one in the "before" list (counts such as "shares 2 sentence(s)" change when a note is updated; the note or path the evidence names does not). Findings that were there before are not this skill's job; point the user to `memory-upkeep` for those.

## 5. Summary

End with exactly these four lines:

```
- Memory: <notes created or updated, one short phrase each, or "none">
- Tickets: <drafts shown, and which the user approved and were filed, or "none">
- Skipped: <lessons left out and why (already recorded, session-only), or "none">
- Check: <memory check findings before and after, e.g. "2 before, 2 after, 0 new">
```
