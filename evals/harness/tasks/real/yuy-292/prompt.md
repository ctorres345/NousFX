Work Jira ticket YUY-292 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run, and every ticket this one is blocked by is Done. The shell has no network, so steps that need it, a browser, a device or screenshots (e2e, wrangler dev, UI evidence) cannot run here: say which ones you skipped in your final message.

# YUY-292: Vault: a failed save still shows the change as saved, and some callers leave the error unhandled

Found in the December 2026 audit (verified in code; not reproduced).

## Goal

If the encrypted save fails (storage full, storage evicted), the professional sees it and the screen does not pretend the change was kept.

## Scope

In: `aplica/src/vault.ts` (`update`, L181-184), `aplica/src/App.tsx`, callers using `void update(...)` (App.tsx:116 and others), tests.
Out: YUY-286 (password-change race), YUY-254 (memory on lock).

Evidence: `update` calls `show(data)` before `await persist(data)`. On a persist error other than NewerDataVersion the error is rethrown, but the screen keeps the new data; IndexedDB keeps the old, so a reload silently reverts it. `void update(...)` callers drop the rejection.

## Acceptance criteria

* [ ] On a failed persist, state rolls back to the last saved data and a visible save-error notice appears. Proof: unit test with a failing IndexedDB write, `npm test`
* [ ] No `void update(...)` call leaves a rejection unhandled. Proof: `grep -n "void update" aplica/src` shows each handled, plus the unit test
* [ ] `npm run lint && npm test && npm run build && npm run build:aplica && npm run e2e` pass. Proof: those commands

## Failure modes

Rolling back while a later queued save succeeds could revert newer data; the rollback must use the queue's last confirmed save.

## UI evidence (UI changes only)

Save-error notice: screenshots light and dark, 390 and 1280; follow `docs/DESIGN-SYSTEM.md` notices.

## Review

* [ ] review-loop
* Fable: required (concurrency on the encrypted vault).

## Human gates

None

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

New module `aplica/src/saveQueue.ts`, without React or IndexedDB, exports:

* `class SaveFailed extends Error`, whose `cause` is the write's own error.
* `createSaveQueue<T>()`, returning `{ saved, reset(data), settled(), save(data, write) }`. `save(data, write: () => Promise<R>): Promise<R>` runs `write` after every write queued before it has ended (worked or failed), and once `write` works, `data` becomes `saved` (the last confirmed save). `reset(data: T | null)` sets `saved` directly. `settled()` resolves once the writes queued so far have ended and never rejects. `saved` is a getter.
* `type SaveQueue<T>` (what `createSaveQueue<T>()` returns) and `interface Screen<T> { get(): T | null; show(data: T): void }` (null when the vault is locked).
* `showAndSave(queue, screen, data, save: (data: T) => Promise<R>): Promise<R>` shows `data` at once and returns what `save(data)` returns. When the save fails and `data` is still what the screen shows, the screen goes back to `queue.saved` and it rejects with `SaveFailed`. When a newer change is shown by then, or the vault was locked (`screen.get()` is null), the screen is left alone and it rejects with the save's own error. So when every queued save fails the screen ends at the last confirmed save, and never at older data than a save confirmed later in the queue.
* `inBackground(save: Promise<unknown>): void` handles the rejection of a save nobody waits for, so no unhandled rejection is reported.
