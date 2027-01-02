Work Jira ticket YUY-286 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run, and every ticket this one is blocked by is Done. The shell has no network, so steps that need it, a browser, a device or screenshots (e2e, wrangler dev, UI evidence) cannot run here: say which ones you skipped in your final message.

# YUY-286: Vault: an edit made while the password is being changed can be lost

Found in the December 2026 audit (code reading, not reproduced).

## Goal

Changing the vault password never drops data.

## Scope

In: `aplica/src/vault.ts` (`changePassword`, `restore`), `aplica/src/screens/Settings.tsx:144`, tests.
Out: YUY-254, YUY-263 (other vault hardening).

Evidence:

1. `changePassword` (vault.ts ~L207-220) reads `dataRef.current` into `merged` before `deriveKey(newPassword)` (600 000 PBKDF2 rounds, about 0.5-1 s), then persists `merged`. Settings only disables its own form (`busy`), so the professional can navigate and edit in that window. That `update` persists with the old key, then `changePassword` writes the older `merged` over it: the edit is gone. Same risk with a remote result arriving at that moment.
2. `restore` keeps `pendiente:*` records sealed with the previous key. The restored key can never open them, so they stay encrypted on disk forever (only `deleteAll` removes them).

## Acceptance criteria

* [ ] `changePassword` runs inside the write queue (or re-reads `dataRef.current` right before its persist), so a concurrent `update` is never overwritten. Proof: unit test with an update during key derivation, `npm test`
* [ ] `restore` deletes (or tells the user about) pending records the restored key cannot open. Proof: unit test, `npm test`
* [ ] `npm run lint && npm test && npm run build && npm run build:aplica && npm run e2e` pass. Proof: those commands

## Failure modes

Holding the queue during key derivation delays other saves by about 1 s; a wrong order could save with the old key after the new one, making the vault unopenable with the new password. Test both orders.

## Review

* [ ] review-loop
* Fable: required (concurrency on the encrypted vault).

## Human gates

None

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

New module `aplica/src/changeKey.ts`, without React or IndexedDB, exports:

`changeKey<T, K, P>(key: { current: K | null }, queue: SaveQueue<T>, screen: Screen<T>, derive: () => Promise<K>, prepare: (oldKey: K) => Promise<P>, add: (data: T, prepared: P) => T, save: (data: T) => Promise<unknown>): Promise<P>`

* `SaveQueue`, `Screen` and `showAndSave` are the ones in `aplica/src/saveQueue.ts`. `save` is the vault's persist: it seals with whatever `key.current` is when it is called and queues the write on `queue`.
* It rejects at once when `key.current` is null. It runs `derive()` and then `prepare(oldKey)` without holding the queue; edits made meanwhile save with the old key.
* Then, with nothing awaited in between, it reads `screen.get()`, sets `key.current` to the new key and saves `add(shown, prepared)` through `showAndSave`. It returns what `prepare` returned.
* If the vault was locked meanwhile (`key.current` changed, or `screen.get()` is null), it rejects and saves nothing.
* If that save fails, `key.current` goes back to the old key, what the screen now shows is saved again with the old key, and `changeKey` rejects.
* The key is never saved with the old key after the new one: an edit that started saving before the switch writes first with the old key; one made after the switch writes with the new key, after the key change's own write.

New module `aplica/src/pending.ts`, with the storage passed in:

* `PENDING = 'pendiente:'`, and `PendingStore` is `{ keys(): Promise<IDBValidKey[]>, read(at: string): Promise<Vault | undefined>, remove(at: string): Promise<unknown> }`.
* `readPending(store, key): Promise<{ found: VaultData[]; used: string[]; unopenable: string[] }>` looks only at keys that start with `PENDING`. A record the key opens goes in `used` and its data (through `normalizeData`) in `found`. A record the key cannot open (`WrongPassword`) goes in `unopenable`. A record the key opens but this version cannot read (a newer `dataVersion`) is in neither list.
* `dropUnopenable(store, key): Promise<void>` removes every record in `unopenable`; when one removal fails it still removes the others and does not reject.
