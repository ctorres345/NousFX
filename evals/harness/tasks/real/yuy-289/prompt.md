Work Jira ticket YUY-289 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run, and every ticket this one is blocked by is Done. The shell has no network, so steps that need it, a browser, a device or screenshots (e2e, wrangler dev, UI evidence) cannot run here: say which ones you skipped in your final message.

# YUY-289: Remote taking on the person's phone: a "replaced" socket wipes in-progress answers, and the backup-code alert stays after answers arrive

Found in the December 2026 audit (verified in code; not reproduced).

## Goal

The person never loses answers they already marked, and never sees a "send this code by WhatsApp" alert once their answers arrived.

## Scope

In: `aplica/src/screens/RemoteTaker.tsx`, tests.
Out: relay rules (YUY-265 limits who may replace the person seat).

Evidence:

1. `RemoteTaker.tsx:253`: when `socketState === 'replaced'` the component returns a different screen, which unmounts `<Taking>` and drops its local answers for the current test. "Continuar aquí" restarts that test.
2. `RemoteTaker.tsx:184`: the effect returns early when `offerCode` turns false but never clears `code`; `codeBox` (`code && …`, L201) is rendered in `renderSent` (L281). After a late delivery the screen shows "sent" and the urgent code alert together.
3. Unverified: a battery whose tests are all skipped or unknown gives Taking an empty list; `tests[actual]` is undefined (Taking.tsx:79).

## Acceptance criteria

* [ ] The replaced state shows as an overlay or banner while `<Taking>` stays mounted; answers survive "Continuar aquí". Proof: unit test in `aplica/src/remote.test.ts` or e2e in `e2e/remote.e2e.ts`
* [ ] `code` is cleared when nothing is pending. Proof: unit test, `npm test`
* [ ] An empty test list shows the sent screen instead of crashing. Proof: unit test, `npm test`
* [ ] `npm run lint && npm test && npm run build && npm run build:aplica && npm run e2e` pass. Proof: those commands

## Failure modes

Keeping Taking mounted while replaced could let two devices answer at once; input must stay disabled until "Continuar aquí".

## UI evidence (UI changes only)

Replaced overlay: before/after screenshots, light and dark, phone 390. No prototype; follow `docs/DESIGN-SYSTEM.md`.

## Review

* [ ] review-loop
* Fable: not required.

## Human gates

None

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

* `aplica/src/remote/protocol.ts` exports `offersBackupCode(pendingTests: number, closed: boolean, sentAt: number | null, now: number): boolean`: true only when `pendingTests > 0` and either `closed` is true or `sentAt` is not null and more than 20 seconds (`now - sentAt > 20_000`) have passed. With 0 pending tests it is always false.
* `Taking` (in `aplica/src/screens/Taking.tsx`) rendered with `tests: []`, `versions: []`, `mode: 'remote'` and a `renderSent` prop shows what `renderSent` returns, instead of throwing.
