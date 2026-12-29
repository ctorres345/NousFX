Work Jira ticket YUY-263 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run, and every ticket this one is blocked by is Done. The shell has no network, so steps that need it, a browser, a device or screenshots (e2e, wrangler dev, UI evidence) cannot run here: say which ones you skipped in your final message.

# YUY-263: Hardening: vault and client input validation

## Goal

Malformed backups, links or exports cannot hang, blank or weaken the app. Hardening notes from security audit run 1 (§6); none is a finding.

## Scope

In: `aplica/src/crypto.ts`, `aplica/src/vault.ts`, `aplica/src/model.ts`, `aplica/src/screens/Unlock.tsx`, `aplica/src/export.ts`, `src/navigation.ts`, `aplica/src/routes.ts`, `src/screens/ValidationStudies.tsx`, `scripts/prerender.mjs`, onboarding/settings password checks.
Out: cloud-backup handle and Unlock-screen restore confirm (own ticket); audit lead tickets.

## Acceptance criteria

* [ ] The 10-character vault password minimum is enforced in vault.create and changePassword, not only in the UI (Onboarding.tsx:186, Settings.tsx:139).
* [ ] isVault/unseal accept kdf.iteraciones only as an integer in [600000, 10000000] (crypto.ts:71, 92-103).
* [ ] Restore and unlock re-derive at the current ITERATIONS when the stored count is lower, instead of keeping the backup's salt and iterations (crypto.ts:61, vault.ts:207-208).
* [ ] Unlock.tsx:85 rejects a backup file above a size cap before file.text().
* [ ] Restore validates aplicaciones entries and re-applies MAX_BATTERY_NAME (model.ts:233,241).
* [ ] decodeURIComponent in `src/navigation.ts:25` and `aplica/src/routes.ts:27` is wrapped in try/catch with a fallback route.
* [ ] CSV export prefixes cells starting with = + - @ tab or CR with a quote (export.ts:8-11).
* [ ] ValidationStudies.tsx:63 and prerender.mjs:89-93 allow only https: URLs and escape them.
* [ ] Enabling auto-backup shows a password-strength hint (decide wording in the PR; screenshots light and dark, phone and desktop).
* [ ] Unit tests cover each validation; `npm run lint && npm test && npm run build && npm run build:aplica` pass.

## UI evidence (UI changes only)

Only the auto-backup hint: before/after screenshots, light and dark, phone 390 and desktop 1280. No prototype; follow `docs/DESIGN-SYSTEM.md`.

## Review

* [ ] review-loop
* Fable: not required.

## Human gates

None

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

In `aplica/src/crypto.ts`:

* `MAX_ITERATIONS = 10_000_000` is exported. `isVault` is false, and `unseal` throws a `RangeError` (before it tries the password), when `kdf.iteraciones` is not an integer from `ITERATIONS` (600 000) to `MAX_ITERATIONS`: 1000, 599 999, 10 000 001, 600 000.5, `'600000'`, `Infinity`, `NaN` and `1e12` are all refused.
* `currentKey(key: Key, password: string, iterations = ITERATIONS): Promise<Key>` returns `key` itself when `key.iterations >= iterations`, else a new key derived from `password` with a new salt and `iterations` rounds.
* `checkPassword(password: string)` throws a `RangeError` for a password under 10 characters and returns normally from 10 up.

In `aplica/src/model.ts`:

* `MAX_BATTERY_NAME` is exported. `normalizeData` cuts every battery name to `MAX_BATTERY_NAME` characters.
* `validForRestore(data: VaultData): VaultData` drops every administration that is not an object with string `id`, `personaId`, `pruebaId` and `fecha`, an object `respuestas`, and `adicional` a number, null or missing. From the ones it keeps it removes each optional field that is present but malformed, so `{ ...good, readAloud: 'x' }` comes back as `good`. The well-formed shapes are: `readAloud` an array of numbers, `itemTimes` an object whose values are objects with a number `ms`, `version` an object with a string `idioma` and `tipo` one of `'original'`, `'oficial'`, `'no_oficial'`, and `mode` `'here'` or `'remote'`. `normalizeData` itself (used at unlock) still keeps every entry it kept before.

In `aplica/src/export.ts`: `historyCsv` writes a cell that starts with `=`, `+`, `-`, `@`, tab or CR with a `'` in front (for example `'=HYPERLINK(...`).

Routes: `readAplicaRoute('#/persona/%E0%A4%A')` returns `{ screen: 'person', id: '%E0%A4%A' }` and `readAplicaRoute('#/%')` returns `{ screen: 'panel' }`; `readRoute('/prueba/%E0%A4%A')` returns `{ screen: 'sheet', id: '%E0%A4%A' }`.

New module `src/urls.ts`:

* `decodeSegment(segment: string): string` returns `decodeURIComponent(segment)`, or the segment unchanged when that throws.
* `httpsUrl(url: string | undefined): string | null` returns `url` when it parses as a URL with protocol `https:`, else null (also for `''`, `undefined` and text that is not a URL).

In `scripts/prerender.mjs`:

* `httpsOnly(url)` returns the URL when it is `https:` and throws otherwise (`javascript:alert(1)`, `http://yuyay.cjtech.dev/`).
* `pageFor(template, { title, description, path, image })` is exported. The canonical link and the `og:url` and `og:image` values are passed through `httpsOnly` and HTML-escaped: a path `/prueba/a"b<c` gives `href="https://yuyay.cjtech.dev/prueba/a&quot;b&lt;c"`, and the raw `a"b<c` never appears in the page.
