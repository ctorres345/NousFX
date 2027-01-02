# Worktrees and durable files

Claude Code sessions in the desktop app run in git worktrees under `<repo>/.claude/worktrees/<name>`. The app keeps a small pool of them per repo (three to five in practice) and hands a free one to each new session. A worktree is a workspace, not storage: assume anything in it is gone when the session ends.

## Why worktrees

- **Parallel sessions stay apart.** Each session has its own branch and files, so two tickets never edit the same checkout.
- **My main checkout stays mine.** I keep working in `~/Projects/<repo>` while agents work beside it.
- **One `.git`.** Worktrees share the object store, refs and stash with the main checkout, so a new one costs seconds, not a clone.
- **Warm caches.** A recycled worktree keeps its build output (Gradle, `node_modules`, DerivedData), so the next build is incremental.

## Removing stale worktrees

Worktrees fill the disk: each keeps its own build output (often 1 to 2 GB for an Android app). On 2027-01-02 the Mac had 62 old ticket worktrees using about 43 GB (NFX-365).

| Kind | Where | Who removes it |
|---|---|---|
| Desktop app pool | `<repo>/.claude/worktrees/<name>` | The app, after about 30 days idle. NousFX only lists these. |
| Ticket worktree (`git worktree add`) | beside the repo, `~/Projects/<repo>-<KEY>` | Nobody did before NFX-365. Now `after-merge` removes the ticket's own one, and `worktrees.py sweep` clears the rest. |

`worktrees.py` lives in the `after-merge` skill (`~/.agents/skills/after-merge/scripts/worktrees.py`):

- `worktrees.py sweep --root ~/Projects` lists every linked worktree of every repo there, with its size and `remove` or `keep` and why. Add `--apply` to remove the `remove` ones. `--repo <path>` sweeps one repo.
- `worktrees.py remove --worktree <path>` checks and removes one (after-merge uses it).

A worktree is removed only when nothing in it lives only there:

| Check | Kept when |
|---|---|
| Changes | `git status` shows a change or an untracked file that is not ignored |
| Commits | HEAD is not merged (reachable from `origin/<default>`, or a merged PR at this exact commit per `gh`) and not every commit is on a remote |
| Secrets | a file git does not track looks like one (`.env*`, `*.jks`, `*.keystore`, `keystore.properties`, `*.p12`, `*.pem`, `*.key`, any case), also inside `build/` or another ignored folder |
| Unreadable | a folder in it cannot be read, so the checks above could miss something |
| In use | it is locked, the command runs inside it, or any file in it (build output included) changed in the last day (merged) or the last 7 days (`--idle-days`, unmerged but pushed) |
| Kind | it is the main checkout or in the app pool |

Removing deletes the folder and its build output, never the branch. An unmerged but pushed worktree idle for 7 days is removed too: its commits are on the remote and the branch stays, so `git worktree add <path> <branch>` brings it back (the next build starts cold). A long run that only reads a worktree (an eval, a device test) should lock it with `git worktree lock <path>` and unlock it after.

## The trade-off

- **Git-ignored files and build output don't survive.** The next session that gets the folder may run `git clean`, switch branches or rebuild over them. A signed `.aab` left in `app/build/` is gone by the next release (ANI-198).
- **The main checkout's `.claude/` is blocked.** The app's own PreToolUse guard stops a worktree session from editing files in the main checkout's `.claude/`, so a note there cannot be updated from a worktree.
- **The worktree's `.claude/` is a copy.** The app copies `.claude/` into each new worktree, so files there are stale and local to that folder.
- **Untracked secrets are missing.** A git-ignored `keystore.properties` or `.env` in the main checkout is not in the worktree.

## Where durable files go

| What | Where | Rule |
|---|---|---|
| Release artifacts (`.aab`, `.ipa`, signed builds) | `~/Releases/<project>/<version>-code<n>/` | Copy them there before the session ends; never hand over a worktree path. |
| Logs worth keeping | `~/Releases/<project>/<version>-code<n>/` or another fixed folder outside the repo | Same. |
| Secrets (keystores, signing configs, API keys) | `~/.config/nousfx/secrets/<project>/` | Builds read them from there (ANI-199). Agents only check that a file exists; they never open or print it. |
| Handoff note | `~/.local/state/nousfx/handoffs/<key>.md` (folder 0700, file 0600) | Claude and agy sessions of the repo, main checkout or worktree, read and write this one file (NFX-158, NFX-319); for the old path the app's guard did not cover it (checked from a worktree session in auto mode with Write and Edit, 2026-11-16: no block, no prompt); the new folder is not checked yet. `handoff_path.py` in the `handoff` skill prints the path. Its first home, `~/.claude/projects/<key>/handoff.md`, is read only when the new note is missing. |

## The main checkout

From a worktree, agents treat my main checkout as read-only: no edits, no git writes (switch, pull, commit, stash, reset) and no builds there. They may read it (for example an old handoff copy). A session that runs in the main checkout itself (a thread) works there as usual.

## Rules

`harness/AGENTS.md` ("Durable files") carries the short form of this page into every session's rules. The `project-setup` skill creates the secrets folder for a new project.
