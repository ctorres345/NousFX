---
name: emulator-slot
description: Use before running an Android app, instrumented test or screenshot on an emulator. Gives this worktree one of two read-only emulator slots booted from the shared agent-base AVD, so no agent creates an AVD per ticket. Also when an emulator is busy, owned by another session, or a schema change must not reach a shared emulator.
---

Script: `python3 ~/.agents/skills/emulator-slot/scripts/emulator_slot.py <command>` (macOS and Linux only). Run it from the worktree; it uses the git top folder as the owner.

## Never make an AVD

Do not run `avdmanager create` and do not copy an AVD (a hook asks Cesar before the create, and denies it when nobody can answer). For iOS, use the `simulator-slot` skill. Every agent uses the one base AVD, `agent-base` (android-34, Pixel 9, no apps), through a slot. If a ticket truly needs another API level or screen size, ask Cesar first; once he agrees, name the AVD after the ticket key and delete it when the ticket ends (`after-merge` lists it).

## Use

```bash
python3 ~/.agents/skills/emulator-slot/scripts/emulator_slot.py acquire
```

- `acquire` can take up to 6 minutes (a 75 s wait for a busy slot, then up to 4 min of boot). Give its command a timeout of at least 400 s, or run it in the background; a killed `acquire` leaves a half-booted slot that the next one has to throw away.
- `acquire` prints the adb serial (`emulator-5570` or `emulator-5572`) and nothing else on stdout. A repeat call from the same worktree returns the same serial and extends the lease. Check its exit code before going on (table below).
- Each shell command you run starts fresh, so an `export` does not reach the next one. Name the serial in every adb, Gradle or Flutter command itself: `adb -s emulator-5570 ...`, `ANDROID_SERIAL=emulator-5570 ./gradlew connectedDebugAndroidTest`, `flutter run -d emulator-5570`. Without it, adb picks whatever device is attached, which can be another session's emulator or one of Cesar's in Android Studio (ports 5554 to 5568).
- The lease lasts 50 min from `acquire` or the last `refresh`. Run `acquire` again right before each batch of emulator commands, and use only the serial that run printed, never one from earlier: once a lease expires, another session may own that port. A repeat `acquire` is quick and extends the lease. Run `refresh` before a step that may take longer than that (a full instrumented suite, a long screenshot run).
- `release` when done with the emulator for this ticket. `after-merge` runs it too.

Each slot boots read-only: installs, app data and schema changes live only until that emulator stops, and the other slot never sees them. So a Room or SQLite schema bump is safe to install, and every `acquire` after a `release` starts clean.

## Seeding

Per-project seed data goes in right after `acquire`, before the app runs: push fixture files over adb (`adb -s <serial> push <fixtures> /data/local/tmp/`, then `run-as <package>` to copy them in, or the project's own seed script). Name the seed command in the project's `docs/agents/` or RUNBOOK; this skill only fixes when it runs.

## Exit codes

| Code | Meaning | Do |
|---|---|---|
| 0 | Done | |
| 1 | `refresh`/`release`: this worktree has no slot, or `refresh` found its emulator dead (now freed) | After `refresh`, run `acquire` again |
| 2 | Base AVD or its system image missing | Ask Cesar to run `setup` (it creates `agent-base` once and saves its clean snapshot) |
| 3 | Both slots busy after a 75 s wait (owners and ages printed), or another `acquire` or a `release` for this worktree met one still booting | Wait and retry, or ask Cesar. Never start an emulator outside the slots |
| 4 | Boot failed or timed out (the instance is stopped, the slot freed; the boot log path is printed) | Retry once, then report with the log |
| 5 | `agent-base` is open writable, for example in Android Studio | Ask Cesar to close it |
| 64 | Bad command line | Fix the command |
| 70 | The script crashed (traceback printed) | Report it; do not assume the slot was freed |

`reap` frees slots whose emulator is gone, whose worktree was removed or whose lease expired, and deletes overlay files a killed emulator left in the emulator temp folder. `acquire` runs it first, so you rarely need it. It only kills a process whose command line is `-avd agent-base -port <that port>`.

Background and measurements (RAM, boot time, disk per slot): NFX-336.
