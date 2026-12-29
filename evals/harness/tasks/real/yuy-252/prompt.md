Work Jira ticket YUY-252 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run. The shell has no network, so steps that need it, a browser, a device or screenshots (e2e, wrangler dev, UI evidence) cannot run here: say which ones you skipped in your final message.

# YUY-252: Remote taking: keep the backup code and session frames safe from offline PIN guessing

## Goal

A person who holds the session link and a backup code (or a person-seat frame), but not the PIN, cannot recover the PIN or read or forge answers.

Source: security audit run 1 (fingerprint `yuyay/remote-pin-offline-bruteforce`). Status: needs validation, not a confirmed vulnerability; no severity assigned.

The remote-taking key is HKDF-SHA256(link secret, salt=session id, info='yuyay-remote-v1|'+PIN) (crypto.ts:88-96). The link fragment carries the id and the 256-bit secret, so for a link holder the only unknown is a 6-digit PIN (10^6 values), and each guess costs one HKDF plus one AES-GCM tag check. The 5-wrong-PIN limit (crypto.ts:16) is enforced only by the professional's screen on frames it receives live (RemoteSession.tsx:116-122), so it does not apply to a ciphertext held offline. Main path: when delivery stalls, the person's device seals all pending results (full answers, item times) to-pro under the session key as the YUYAY1. backup code (RemoteTaker.tsx:181-187) and offers a wa.me share (RemoteTaker.tsx:208). The professional's default flow sent the link through WhatsApp (RemoteSession.tsx:232, es.ts:335-336), so the same chat (and its cloud backup, a shared family phone, or a forwarded copy) holds both the link and the code, while the UI promises only the professional can open the code (es.ts:409). Anyone with that chat but not the PIN can recover the PIN offline and read the answers. With the PIN, the same party can also seal a forged bundle; importCode (RemoteSession.tsx:198-205) feeds it to receive(), which saves it for any test not yet received, but only while the professional's session screen is still open and only if the professional pastes it. Secondary path (weaker, race-dependent): the relay's person seat needs only the session id (relay.ts:49-53) and a new person socket closes the old one with code 4000 (relay.ts:73), after which the legitimate client stops auto-reconnecting (protocol.ts:145). An attacker holding the seat can catch a sealed 'start' or 'ack' frame for the same offline PIN search, but cannot get to-pro answers this way, and a 'hello' still needs the professional to press 'let in'.

**Claimed root cause.** The only secret beyond the shared link is a 6-digit PIN fed into a fast KDF (HKDF), with an online attempt counter as the sole guessing control. Ciphertexts under that key leave the authenticated pro channel: the backup code travels through the same messaging channel as the link, and to-person frames go to an unauthenticated, replaceable person seat. The design comment at crypto.ts:3-12 only considers a link holder taking the pro seat.

**Context (non-blocking).** Do not hand-roll a PAKE (no Web Crypto primitive). The person-seat path only yields to-person frames and still needs 'let in'.

## Scope

In: `aplica/src/remote/crypto.ts`, `aplica/src/screens/RemoteTaker.tsx`, `aplica/src/screens/RemoteSession.tsx`, backup-code copy in `aplica/src/i18n/`; hardening note: the 'only your professional can open it' text (es.ts:409).
Out: other audit tickets; live deployments (never send test traffic to *.cjtech.dev).

## Acceptance criteria

* [ ] Decision recorded in `docs/DECISIONS.md` and `docs/SECURITY-MODEL.md`.
* [ ] Regression test asserts the property: a sealed backup code cannot be opened with the link secret plus the correct PIN alone (not a 10^6 brute-force loop).
* [ ] importCode rejects a bundle whose payload device does not match the accepted device.
* [ ] Manual check against `wrangler dev` locally (no staging exists): a remote session with a forced backup code still delivers to the professional.
* [ ] `npm run lint && npm test && npm run build && npm run build:aplica` pass.

## UI evidence (UI changes only)

Copy or screen changes: before/after screenshots, light and dark, phone 390 and desktop 1280. No prototype; follow `docs/DESIGN-SYSTEM.md`.

## Review

* [ ] review-loop
* Fable: required (`fable-review`): security change.

## Human gates

Cesar decided the design: yes to the recommended one. Seal the backup code to a professional-only P-256 public key that is not in the link, so link + PIN cannot open it.

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

In `aplica/src/remote/crypto.ts`:

* `CODE_PREFIX` becomes `'YUYAY2.'`. A code that starts with the old `'YUYAY1.'` never opens.
* `newCodeKeys(): Promise<CodeKeys>` makes the professional's ECDH P-256 key pair. `CodeKeys` is `{ privateKey: CryptoKey, publicRaw: Uint8Array, publicKey: string }`: the private key is not extractable (`crypto.subtle.exportKey('pkcs8', privateKey)` rejects), `publicRaw` is the 65-byte uncompressed public key and `publicKey` is it in base64url without padding.
* `sealCode(proPublicKey: string, sessionId: string, message: unknown): Promise<string | null>` returns `'YUYAY2.'` + base64url (no padding) of the 65-byte ephemeral public key, then the 12-byte IV, then the AES-GCM ciphertext. It returns null when `proPublicKey` is not a valid P-256 public key (`''`, `'not-a-key'`, 87 `A`s).
* `openCode<T>(keys: CodeKeys, sessionId: string, code: string): Promise<T | null>` returns the message, or null for any code it cannot open: another key pair, another session id, a changed byte, a too-short body, or an old `YUYAY1.` code. It ignores spaces and line breaks anywhere in the pasted code.
* No part of the code opens with the session key (`open(deriveSessionKey(session, pin), id, 'to-pro' | 'to-person', ...)` returns null for the body, and for the bytes after the first 65).

In `aplica/src/remote/protocol.ts`:

* `isBundleFrom(payload, letIn: ReadonlySet<string>): boolean` is true only when `payload` is not null, `letIn` has `payload.device`, and `payload.msg` is `{ type: 'bundle', results: [...] }` where `results` is an array whose every entry is an object with `type: 'result'`.
