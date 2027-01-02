Work Jira ticket YUY-265 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run, and every ticket this one is blocked by is Done. The shell has no network, so steps that need it, a browser, a device or screenshots (e2e, wrangler dev, UI evidence) cannot run here: say which ones you skipped in your final message.

# YUY-265: Hardening: remote-taking relay protocol

## Goal

Tighten relay frames and session lifetime so a link holder cannot end or disturb a session. Hardening notes from security audit run 1 (§6); none is a finding.

## Scope

In: `aplica/worker/relay.ts`, `aplica/worker/rules.ts`, `aplica/src/remote/protocol.ts`, `aplica/src/screens/RemoteSession.tsx`, tests.
Out: PIN offline guessing (YUY-252); per-room cumulative cap (YUY-256).

## Acceptance criteria

* [ ] Junk frames that fail to decrypt after a device was accepted no longer consume MAX_PIN_ATTEMPTS or end the session (RemoteSession.tsx:116-122).
* [ ] The relay drops `k` presence frames sent by clients, so a link holder cannot spoof online/offline (RemoteSession.tsx:112).
* [ ] receive() checks `Number.isInteger(msg.test)` and its range before indexing (RemoteSession.tsx:88-93).
* [ ] MAX_FRAME is compared against the UTF-8 byte length, not UTF-16 code units (relay.ts:83).
* [ ] The relay DO enforces a server-side session lifetime (for example 2 h from first connect), matching the client timer.
* [ ] The pro token moves out of the WebSocket query string (protocol.ts:79), for example to Sec-WebSocket-Protocol or a first frame.
* [ ] Replacing the person seat (relay.ts:73) is limited (for example only after the current person socket is gone, or with a cooldown); decide the rule in the PR.
* [ ] relay.test.ts and remote.test.ts cover each change; `npm run lint && npm test && npm run build && npm run build:aplica` pass.

## Review

* [ ] review-loop
* Fable: not required.

## Human gates

None

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

In `aplica/src/remote/protocol.ts`:

* `attemptsAfterUnopened(attempts: number, deviceAccepted: boolean): number` is `attempts - 1` while no device is accepted, and `attempts` unchanged once one is.
* `isTestIndex(test: unknown, count: number): boolean` is true only for an integer from 0 to `count - 1` (false for `0.5`, `'0'`, `NaN`, `null`, `'__proto__'`).
* `relayProtocols(proToken?: string): string[]` is `[RELAY_PROTOCOL, PRO_PROTOCOL_PREFIX + proToken]` with a token and `[RELAY_PROTOCOL]` without.

In `aplica/worker/rules.ts`:

* `RELAY_PROTOCOL = 'yuyay-relay'`, `PRO_PROTOCOL_PREFIX = 'yuyay-pro.'`.
* `proTokenOf(request: Request): string | null` reads the token from a `Sec-WebSocket-Protocol` entry that starts with `PRO_PROTOCOL_PREFIX` (entries are comma-separated, spaces trimmed), else from the old `?token=` query parameter.
* `EXPIRED = 4001` (also exported from protocol.ts), `SESSION_LIFETIME_MS = 2 * 3_600_000`, `FORGET_AFTER_MS = 24 * 3_600_000`, `PERSON_SEAT_COOLDOWN_MS = 3_000`.
* `frameTooLarge(message: string): boolean` compares the UTF-8 byte length with `MAX_FRAME`.
* `isPresence(message: string): boolean` parses the JSON and is true when it is an object whose `k` is `'peer'` (so `{"k":"pe\u0065r"}` counts); text that is not JSON is false.

In `aplica/worker/relay.ts`, `RelayRoom` (the tests give it a `ctx.storage` with `get`, `put`, `deleteAll` and `setAlarm`, and set socket attachments `{ frames, since, until, tookOver }`):

* `fetch`: after the role check, it reads `started` from storage; on the first connection it stores `started = now` and calls `setAlarm(started + SESSION_LIFETIME_MS)`. Once `now >= started + SESSION_LIFETIME_MS` it answers 410. Only then, for role `person`: when a current person socket has `tookOver: true` and its `since` is less than `PERSON_SEAT_COOLDOWN_MS` ago, it answers 429. A person socket with `tookOver: false` can be replaced at once. A new socket's attachment is `{ frames: 0, since: now, until: started + SESSION_LIFETIME_MS, tookOver: <a socket held the seat> }`.
* `webSocketMessage`: a frame over `MAX_FRAME` bytes closes the socket with 1009; a frame on a socket whose `until` has passed closes it with `EXPIRED` and is not forwarded; a presence frame from a client is not forwarded (other frames, such as `{"k":"busy"}`, still are). An attachment without `since`, `until` or `tookOver` counts as `0`, `Infinity` and `false`.
* `alarm()`: while `now < started + SESSION_LIFETIME_MS + FORGET_AFTER_MS` it closes every socket with `EXPIRED` and sets the next alarm at `started + SESSION_LIFETIME_MS + FORGET_AFTER_MS`; after that it calls `storage.deleteAll()`.
