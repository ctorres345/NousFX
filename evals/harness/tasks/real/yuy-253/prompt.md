Work Jira ticket YUY-253 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run, and every ticket this one is blocked by is Done. The shell has no network, so steps that need it, a browser, a device or screenshots (e2e, wrangler dev, UI evidence) cannot run here: say which ones you skipped in your final message.

# YUY-253: Cloud backup: never write another vault over the professional's backup file

## Goal

After 'Borrar todo' or 'Restaurar', automatic backup cannot overwrite the professional's cloud file with a different vault, and a changed password does not break the link.

Source: security audit run 1 (fingerprint `yuyay/cloud-backup-handle-not-bound-to-vault`). Status: needs validation, not a confirmed vulnerability; no severity assigned.

Automatic backup keeps a FileSystemFileHandle to a file in the professional's synced cloud folder, in its own IndexedDB database ('yuyay-aplica-archivo'). 'Borrar todo' (vault.deleteAll) and 'Restaurar' (vault.restore) are both offered on the locked screen without the current password, and neither forgets that handle. useAutoBackup loads the handle once on mount and writes whatever real vault is open, with no check that it is the vault the file was chosen for. So someone with shared-computer access can delete the professional's vault (or restore any backup they hold the password for), create or open a vault they control, and then auto-backup overwrites the professional's cloud file: automatically after 3 s if the browser still reports the permission as 'granted', otherwise when the actor taps the Panel's 'Reanudar' banner and accepts the browser prompt. The same happens without any attacker to a professional who deletes after forgetting the password, creates a new vault and taps Resume. Net effect: a recoverable local deletion becomes loss of the clinical data, unless the cloud provider keeps prior file versions.

**Claimed root cause.** The persisted backup handle is not bound to the vault it was chosen for, and deleteAll and restore do not call forgetHandle or reset useAutoBackup's handle state. useAutoBackup writes any open real vault to any stored handle.

**Context (non-blocking).** Real impact depends on whether the cloud provider keeps prior file versions. showSaveFilePicker cannot be driven in tests, so a manual browser walk-through is a note, not a gate.

## Scope

In: `aplica/src/cloudBackup.ts`, `aplica/src/vault.ts` (deleteAll, restore, changePassword), `aplica/src/screens/Unlock.tsx`, Pro settings; hardening notes: Unlock-screen Restore lacks confirm (Unlock.tsx:57, unlike Settings.tsx:77), and Borrar todo / Restaurar without the password reach the cloud copy.
Out: other audit tickets; live deployments (never send test traffic to *.cjtech.dev).

## Acceptance criteria

* [ ] deleteAll and restore forget the stored handle and reset useAutoBackup; Pro settings then offer to choose the file again.
* [ ] If the handle is bound to a vault identity, it is a stable vault id stored in the vault (not kdf.sal, which changePassword re-salts), or changePassword re-binds it.
* [ ] Unit test of useAutoBackup with a fake FileSystemFileHandle: after deleteAll/restore no write happens.
* [ ] Unlock-screen Restore asks for confirmation like Settings does.
* [ ] `npm run lint && npm test && npm run build && npm run build:aplica` pass.

## UI evidence (UI changes only)

Copy or screen changes: before/after screenshots, light and dark, phone 390 and desktop 1280. No prototype; follow `docs/DESIGN-SYSTEM.md`.

## Review

* [ ] review-loop
* Fable: required (`fable-review`): security change.

## Human gates

None

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

In `aplica/src/cloudBackup.ts`:

* `BackupFileHandle` has `isSameEntry(other: BackupFileHandle): Promise<boolean>`, besides `name`, `queryPermission`, `requestPermission` and `createWritable`.
* `writeBackupFile(h: BackupFileHandle, backUp: () => Promise<unknown>, stored?: () => Promise<BackupFileHandle | undefined>): Promise<boolean>` writes `JSON.stringify(await backUp())` to `h` (one `write`, then `close`) and returns true. It writes nothing and returns false when the stored handle (from `stored`, which defaults to the one kept in IndexedDB) is missing or is not the same entry as `h`, checked both before and after `backUp()` runs.
* `forgetBackupFile(store?, supported?): Promise<() => Promise<void>>`. `store` is `{ load(): Promise<BackupFileHandle | undefined>, save(h): Promise<unknown>, remove(): Promise<unknown> }` and defaults to the IndexedDB store; `supported` defaults to `autoBackupSupported()`. It removes the stored handle (and rejects if `remove` throws) and resolves to an undo function. The undo puts the old handle back, unless another handle was stored meanwhile. When `supported` is false it does nothing and resolves to a function.

In `aplica/src/vault.ts` (a test reads its source text):

* In `const deleteAll = useCallback` and `const restore = useCallback`, the text `await forgetBackupFile()` comes before `await queue.settled()`.
* In `const create = useCallback`, `await forgetBackupFile()` comes before `await persist(`.
