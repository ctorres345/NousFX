---
status: accepted
---

# Untracked files that must outlive a session live outside the repo

Sessions run in recycled worktrees, so release artifacts and logs go to `~/Releases/<project>/`. The desktop app's own guard stops a worktree session from editing the main checkout's `.claude/`, so the handoff note lives outside the repo (NFX-158). It first sat at `~/.claude/projects/<key>/handoff.md`, beside the project's Claude Code memory. Since NFX-319 it sits at `~/.local/state/nousfx/handoffs/<key>.md`, a folder both Claude and agy can write: agy could not write under `~/.claude`, and `~/.config/nousfx` holds secrets, so an agy grant there would be too wide. We moved the handoff note instead of asking for a one-path exception, because NousFX cannot widen the app's guard, and a write through Bash would dodge it on purpose.

## Consequences

- These files are never committed or reviewed. Every project's `/handoff` and session start read the outside path. The old places (`~/.claude/projects/<key>/handoff.md`, then `.claude/handoff.md`) are only read as a fallback. The table of what goes where is in `docs/worktrees.md`.
- The note's key is Claude Code's project folder name, computed by `handoff_path.py`; the folder itself is NousFX's, so Claude Code's clean-up never touches it.
