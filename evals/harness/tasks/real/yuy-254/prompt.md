Work Jira ticket YUY-254 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run, and every ticket this one is blocked by is Done. The shell has no network, so steps that need it, a browser, a device or screenshots (e2e, wrangler dev, UI evidence) cannot run here: say which ones you skipped in your final message.

# YUY-254: Vault: clear decrypted data from memory on lock

## Goal

After lock (button, auto-lock, end of an in-person taking) no hook ref in the open tab still holds the decrypted vault.

Source: security audit run 1 (fingerprint `yuyay/vault-lock-retains-plaintext-savedref`). Status: needs validation, not a confirmed vulnerability; no severity assigned.

useVault.lock() nulls key.current and dataRef.current and sets phase 'locked', but leaves savedRef.current pointing at the full decrypted VaultData (persons, administrations, answers, alerts) last loaded or saved. App stays mounted across a lock, so that plaintext remains reachable from the same tab for its lifetime. This applies to the lock after an in-person taking (App.tsx:219), the header lock button (App.tsx:277) and the idle/hidden-tab auto-lock (App.tsx:562). A person left with the professional's locked device who can open DevTools could read it via the React fiber of #root. The documented control is that locking discards the in-memory secret (SECURITY-MODEL.md:23); savedRef defeats it for the data itself. No other source-visible copy: useSync's latest ref follows data to null (useSync.ts:25-28) and App's realData is null when locked (App.tsx:83).

**Claimed root cause.** `aplica/src/vault.ts` lock() (lines 170-174) resets key.current and dataRef.current but not savedRef.current, which unlock (153), persist (131) and restore (209) fill with the plaintext VaultData; only deleteAll (237) clears it.

**Context (non-blocking).** Likelihood depends on whether the person can open DevTools on the device used for in-person takings.

## Scope

In: `aplica/src/vault.ts` lock(); keep the NewerDataVersion path in persist (vault.ts:122) as is.
Out: other audit tickets; live deployments.

## Acceptance criteria

* [ ] lock() sets savedRef.current = null; persist's NewerDataVersion lock keeps its merge baseline.
* [ ] Unit test: after lock() no useVault ref holds VaultData, and queued saves after a NewerDataVersion lock still only write new items to PENDING.
* [ ] `npm run lint && npm test && npm run build && npm run build:aplica` pass.

## Review

* [ ] review-loop
* Fable: required (`fable-review`): security change.

## Human gates

None

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win. The line numbers above are from an older version: today the last confirmed save lives in the save queue (`aplica/src/saveQueue.ts`, `queue.saved`), not in a `savedRef`.

* The queue from `createSaveQueue` gets `forget(): Promise<void>`. It waits for the writes already queued (they still compare against `saved`), then sets `saved` to null. A `reset(...)` called after `forget()` and before those writes end cancels the forget: `saved` is then whatever the writes confirmed. A write queued behind a failing one still sees the old `saved` as its baseline, even when the failing write called `forget()` itself.
* New module `aplica/src/lockVault.ts` exports `forgetVault(key: { current: unknown }, data: { current: unknown }, queue: { forget(): Promise<void> }): Promise<void>`. It sets `key.current` and `data.current` to null at once and returns `queue.forget()`.
* A test reads the source text of `aplica/src/vault.ts`. It must hold `setState({ phase: 'locked' })` exactly twice (the lock button and the newer-Aplica lock), and the 160 characters before each must contain `forgetVault(key, dataRef, queue)`. Unlock's failure path must match `catch (err) {`, then a `//` comment line, then `void forgetVault(key, dataRef, queue)`, then `throw err`.
