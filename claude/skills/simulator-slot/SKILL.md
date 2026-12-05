---
name: simulator-slot
description: Use before running an iOS app, test or screenshot on a simulator. Gives this worktree one of two throwaway clones of a clean base simulator (iPhone or iPad), so no agent creates a simulator per ticket. Also when a simulator is busy or owned by another session.
---

Script: `python3 ~/.agents/skills/simulator-slot/scripts/simulator_slot.py <command>` (macOS only). Run it from the worktree; it uses the git top folder as the owner.

## Never make a simulator

Do not run `simctl create` or `simctl clone`, and never boot `agent-base-iphone` or `agent-base-ipad`. A hook asks Cesar before those commands, and denies them when nobody can answer. If a ticket truly needs another device or iOS version, ask Cesar first; once he agrees, name it after the ticket key and delete it when the ticket ends.

## Use

```bash
python3 ~/.agents/skills/simulator-slot/scripts/simulator_slot.py acquire --device iphone
```

- `--device` is `iphone` or `ipad`. Two slots exist in total, in any mix. Ask for the second only while you need both, because it leaves none for other sessions.
- `acquire` usually takes seconds, but when `simctl` is slow it can take over 10 minutes (a 75 s wait for a busy slot, up to 4 min to clone and boot, plus cleanup of stale slots). Give its command a timeout of at least 700 s, or run it in the background.
- It prints the simulator's UDID and nothing else on stdout. A repeat call from the same worktree returns the same UDID and extends the lease. Check its exit code before going on (table below).
- Name that UDID in every command: `xcrun simctl <verb> <udid> ...`, `xcodebuild -destination id=<udid> -parallel-testing-enabled NO ...`, `flutter run -d <udid>`, and the simulator tool's `udid`. Never use `booted` or a device name: it can pick another session's simulator, or one of Cesar's.
- Without `-parallel-testing-enabled NO`, Xcode makes its own clones.
- The lease lasts 50 min from `acquire` or the last `refresh`. An expired clone is deleted with everything in it, so run `acquire` again right before each batch of simulator commands and use the UDID that run printed. Run `refresh` before a step that may take longer.
- `release` when done: it deletes this worktree's clones (`--device` picks one). `after-merge` runs it too.

Never shut down or erase your clone: any session's `acquire` deletes a clone that is not booted. For a clean one, `release` and `acquire` again.

Each clone starts clean from its base: installs and app data are gone after `release`.

## Exit codes

| Code | Meaning | Do |
|---|---|---|
| 0 | Done | |
| 1 | `refresh`/`release`: this worktree has no slot, or `refresh` found its simulator gone (now freed) | After `refresh`, run `acquire` again |
| 2 | Base simulator or iOS runtime missing, or not macOS | Ask Cesar to run `setup` (it makes the two bases once) |
| 3 | Both slots busy after a 75 s wait (owners and ages printed), or this worktree has one still booting | Wait and retry, or ask Cesar. Never create a simulator outside the slots |
| 4 | `simctl` failed or timed out (a failed clone is deleted; a failed delete keeps its record) | Retry once, then report with the message. After a failed delete, run `reap` |
| 5 | A base simulator is booted | Ask Cesar to shut it down |
| 64 | Bad command line | Fix the command |
| 70 | The script crashed (traceback printed) | Report it; do not assume the slot was freed |

`reap` frees slots whose simulator is gone or shut down, whose worktree was removed or whose lease expired. `acquire` runs it first. It deletes only clones recorded in a lease; an `agent-slot-` simulator with no record is only reported.

Background and measurements (disk and boot time per clone): NFX-341.
