import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import phq9 from '../../data/pruebas/phq-9.json'
import type { Test } from '@core/domain/types'
import { CODE_PREFIX, deriveSessionKey, isPin, isRemoteRoute, newCodeKeys, newPin, newProSession, newSession, open, openCode, parseSessionHash, seal, sealCode, sessionLink } from './remote/crypto'
import { proTokenMatches } from '../worker/rules'
import { attemptsAfterUnopened, deviceKind, isBundleFrom, EXPIRED, LIMIT, RelaySocket, isTestIndex, offersBackupCode, parseEnvelope, relayProtocols } from './remote/protocol'
import { PRO_PROTOCOL_PREFIX, proTokenOf, RELAY_PROTOCOL } from '../worker/rules'
import { cleanReadAloud, isValidResult, remoteApplication } from './remote/session'
import { cleanItemTimes, formatDuration, ItemClock, totalMs } from './timing'
import { Taking } from './screens/Taking'

const test = phq9 as unknown as Test
const all = (v: number) => Object.fromEntries(test.items.map((i) => [i.n, v]))

describe('ItemClock', () => {
  it('measures each item, adds returns to it and leaves out hidden time', () => {
    let now = 0
    const clock = new ItemClock(() => now)
    clock.show(1)
    now = 3000
    clock.show(2)
    now = 5000
    clock.hide()
    now = 60_000
    clock.unhide()
    now = 61_000
    clock.show(1)
    now = 62_000
    expect(clock.snapshot()).toEqual({ 1: { ms: 4000, changes: 0 }, 2: { ms: 3000, changes: 0 } })
    expect(clock.take()).toEqual({ 1: { ms: 4000, changes: 0 }, 2: { ms: 3000, changes: 0 } })
    expect(clock.take()).toEqual({})
  })

  it('counts a change only when a different answer replaces an earlier one', () => {
    const clock = new ItemClock(() => 0)
    clock.answer(1, undefined, 2)
    clock.answer(1, 2, 2)
    clock.answer(1, 2, 3)
    expect(clock.take()[1].changes).toBe(1)
  })

  it('formats and cleans times', () => {
    expect(formatDuration(8_400)).toBe('8,4 s')
    expect(formatDuration(400)).toBe('0,4 s')
    expect(formatDuration(12_400)).toBe('12 s')
    expect(formatDuration(161_000)).toBe('2 min 41 s')
    expect(formatDuration(120_000)).toBe('2 min')
    expect(totalMs({ 1: { ms: 1000, changes: 0 }, 2: { ms: 500, changes: 1 } })).toBe(1500)
    expect(cleanItemTimes({ 1: { ms: 10, changes: 0 }, x: { ms: 1, changes: 0 }, 2: { ms: -1, changes: 0 } })).toEqual({ 1: { ms: 10, changes: 0 } })
    expect(cleanItemTimes('nope')).toBeUndefined()
  })
})

describe('remote session crypto', () => {
  it('builds a link whose secret is only after the #', () => {
    const s = newSession()
    const link = sessionLink('https://yuyay-aplica.cjtech.dev', s)
    const url = new URL(link)
    expect(url.pathname).toBe('/')
    expect(url.hash).toBe(`#/r/${s.id}.${s.secret}`)
    expect(parseSessionHash(url.hash)).toEqual(s)
    expect(isRemoteRoute(url.hash)).toBe(true)
    expect(isRemoteRoute('#/r')).toBe(true)
    expect(isRemoteRoute('#/persona/1')).toBe(false)
    expect(parseSessionHash('#/r/abc.def')).toBeNull()
  })

  it('lets only the professional who created the session join as "pro", and keeps the token out of the link', async () => {
    const s = await newProSession()
    expect(await proTokenMatches(s.proToken, s.id)).toBe(true)
    const other = await newProSession()
    expect(await proTokenMatches(other.proToken, s.id)).toBe(false)
    expect(await proTokenMatches(null, s.id)).toBe(false)
    expect(await proTokenMatches('not-a-token', s.id)).toBe(false)
    const link = sessionLink('https://yuyay-aplica.cjtech.dev', s)
    expect(link).not.toContain(s.proToken)
    expect(parseSessionHash(new URL(link).hash)).toEqual({ id: s.id, secret: s.secret })
  })

  it('makes 6-digit PINs', () => {
    for (let i = 0; i < 50; i++) expect(isPin(newPin())).toBe(true)
    expect(isPin('12345')).toBe(false)
    expect(isPin('12345a')).toBe(false)
  })

  it('opens a message only with the same link, the same PIN and the same direction', async () => {
    const s = newSession()
    const key = await deriveSessionKey(s, '123456')
    const sealed = await seal(key, s.id, 'to-pro', { hola: 1 })
    expect(await open(await deriveSessionKey(s, '123456'), s.id, 'to-pro', sealed)).toEqual({ hola: 1 })
    expect(await open(await deriveSessionKey(s, '123457'), s.id, 'to-pro', sealed)).toBeNull()
    expect(await open(await deriveSessionKey(newSession(), '123456'), s.id, 'to-pro', sealed)).toBeNull()
    expect(await open(key, s.id, 'to-person', sealed)).toBeNull()
    expect(await open(key, s.id, 'to-pro', sealed.slice(0, -2) + 'AA')).toBeNull()
  })
})

describe('the WhatsApp backup code (YUY-252)', () => {
  const bundle = { device: 'tablet-1', msg: { type: 'bundle', results: [{ type: 'result', test: 0, answers: { 1: 2 }, extra: null, times: {} }] } }

  it('opens only with the private key of the professional screen that made the session', async () => {
    const s = newSession()
    const pro = await newCodeKeys()
    const code = await sealCode(pro.publicKey, s.id, bundle)
    expect(code?.startsWith(CODE_PREFIX)).toBe(true)
    expect(await openCode(pro, s.id, code!)).toEqual(bundle)
    // Pasted from WhatsApp with line breaks and spaces.
    expect(await openCode(pro, s.id, ` ${code!.slice(0, 40)}\n${code!.slice(40)} `)).toEqual(bundle)
    expect(await openCode(await newCodeKeys(), s.id, code!)).toBeNull()
    expect(await openCode(pro, newSession().id, code!)).toBeNull()
    expect(await openCode(pro, s.id, code!.slice(0, -2) + 'AA')).toBeNull()
    expect(await openCode(pro, s.id, CODE_PREFIX + 'AAAA')).toBeNull()
  })

  it('cannot be opened with the link secret and the correct PIN', async () => {
    // Everything a person with the chat and the PIN has: the link, the PIN, and the public key from `start`.
    const s = newSession()
    const pin = '123456'
    const pro = await newCodeKeys()
    const code = (await sealCode(pro.publicKey, s.id, bundle))!
    const sessionKey = await deriveSessionKey(s, pin)
    const body = code.slice(CODE_PREFIX.length)
    expect(await open(sessionKey, s.id, 'to-pro', body)).toBeNull()
    expect(await open(sessionKey, s.id, 'to-person', body)).toBeNull()
    // No part of the code is sealed with the session key either (after the 65-byte public key).
    const raw = Uint8Array.from(atob(body.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (body.length % 4)) % 4)), (c) => c.charCodeAt(0))
    const rest = btoa(String.fromCharCode(...raw.slice(65))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
    expect(await open(sessionKey, s.id, 'to-pro', rest)).toBeNull()
    // The private key cannot leave the professional's screen.
    await expect(crypto.subtle.exportKey('pkcs8', pro.privateKey)).rejects.toThrow()
  })

  it('refuses old YUYAY1 codes, which link + PIN could open', async () => {
    const s = newSession()
    const pro = await newCodeKeys()
    const old = 'YUYAY1.' + (await seal(await deriveSessionKey(s, '123456'), s.id, 'to-pro', bundle))
    expect(await openCode(pro, s.id, old)).toBeNull()
  })

  it('is not made when the key that arrived is not a valid public key', async () => {
    const s = newSession()
    expect(await sealCode('', s.id, bundle)).toBeNull()
    expect(await sealCode('not-a-key', s.id, bundle)).toBeNull()
    expect(await sealCode('A'.repeat(87), s.id, bundle)).toBeNull()
  })

  it('counts only a bundle from a device the professional let in', () => {
    const ok = bundle as Parameters<typeof isBundleFrom>[0]
    const tablet = new Set(['tablet-1'])
    expect(isBundleFrom(ok, tablet)).toBe(true)
    // The person changed devices: a code from the first one still counts.
    expect(isBundleFrom(ok, new Set(['tablet-1', 'phone-2']))).toBe(true)
    expect(isBundleFrom(ok, new Set(['phone-2']))).toBe(false)
    expect(isBundleFrom(ok, new Set())).toBe(false)
    expect(isBundleFrom(null, tablet)).toBe(false)
    expect(isBundleFrom({ device: 'tablet-1', msg: { type: 'left' } }, tablet)).toBe(false)
    expect(isBundleFrom({ device: 'tablet-1', msg: { type: 'bundle', results: 'x' } } as never, tablet)).toBe(false)
    expect(isBundleFrom({ device: 'tablet-1', msg: { type: 'bundle', results: [null] } } as never, tablet)).toBe(false)
    expect(isBundleFrom({ device: 'tablet-1', msg: { type: 'bundle', results: [{ type: 'left' }] } } as never, tablet)).toBe(false)
  })
})

describe('remote protocol', () => {
  it('accepts only known envelopes', () => {
    expect(parseEnvelope('{"e":"abc"}')).toEqual({ e: 'abc' })
    expect(parseEnvelope('{"k":"peer","online":true}')).toEqual({ k: 'peer', online: true })
    expect(parseEnvelope('{"k":"closed","reason":"attempts"}')).toEqual({ k: 'closed', reason: 'attempts' })
    expect(parseEnvelope('{"k":"closed","reason":"x"}')).toBeNull()
    expect(parseEnvelope('hola')).toBeNull()
    expect(parseEnvelope(42)).toBeNull()
  })

  it('counts a frame that does not open as a PIN guess only until a device is in (YUY-265)', () => {
    expect(attemptsAfterUnopened(5, false)).toBe(4)
    expect(attemptsAfterUnopened(5, true)).toBe(5)
    expect(attemptsAfterUnopened(1, true)).toBe(1)
  })

  it('indexes a test only with a whole number inside the session (YUY-265)', () => {
    expect(isTestIndex(0, 2)).toBe(true)
    expect(isTestIndex(1, 2)).toBe(true)
    for (const bad of [2, -1, 0.5, '0', NaN, null, '__proto__', 'constructor']) expect(isTestIndex(bad, 2), String(bad)).toBe(false)
  })

  it('sends the professional token as a subprotocol the relay reads, never in the address (YUY-265)', async () => {
    const { proToken } = await newProSession()
    const protocols = relayProtocols(proToken)
    expect(protocols).toEqual([RELAY_PROTOCOL, PRO_PROTOCOL_PREFIX + proToken])
    expect(relayProtocols()).toEqual([RELAY_PROTOCOL])
    const request = new Request('https://yuyay-aplica.cjtech.dev/relay/x?role=pro', { headers: { 'Sec-WebSocket-Protocol': protocols.join(', ') } })
    expect(proTokenOf(request)).toBe(proToken)
    // Tabs opened before this version still send it in the address.
    expect(proTokenOf(new Request(`https://yuyay-aplica.cjtech.dev/relay/x?role=pro&token=${proToken}`))).toBe(proToken)
  })

  it('tells tablets, phones and computers apart', () => {
    expect(deviceKind('Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X)')).toBe('tablet')
    expect(deviceKind('Mozilla/5.0 (Linux; Android 14; SM-X200) AppleWebKit Safari')).toBe('tablet')
    expect(deviceKind('Mozilla/5.0 (Linux; Android 14; Pixel 8) Mobile Safari')).toBe('phone')
    expect(deviceKind('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)')).toBe('computer')
  })
})

describe('results from the person device', () => {
  const result = (answers: Record<number, number>, extra: number | null = null) => ({ type: 'result' as const, test: 0, answers, extra, times: { 1: { ms: 1200, changes: 0 } } })

  it('accepts a complete, well-formed test', () => {
    expect(isValidResult(test, result(all(1), 2))).toBe(true)
  })

  it('rejects missing items, unknown items, out-of-range values and a bad extra answer', () => {
    const missing = all(1)
    delete missing[9]
    expect(isValidResult(test, result(missing))).toBe(false)
    expect(isValidResult(test, result({ ...all(1), 99: 1 }))).toBe(false)
    expect(isValidResult(test, result(all(7)))).toBe(false)
    expect(isValidResult(test, result(all(1), 9))).toBe(false)
  })

  it('saves it with the professional clock, the times and the remote mode', () => {
    const now = new Date('2026-10-29T17:00:00Z')
    const a = remoteApplication('p1', test, { idioma: 'es', tipo: 'oficial' }, result(all(2), 1), now)
    expect(a).toMatchObject({ personaId: 'p1', pruebaId: test.id, fecha: now.toISOString(), adicional: 1, mode: 'remote', itemTimes: { 1: { ms: 1200, changes: 0 } } })
    expect(a.respuestas[1]).toBe(2)
    expect(a.readAloud).toBeUndefined()
  })

  it('keeps only real item numbers of the test among the items listened to (YUY-187)', () => {
    expect(cleanReadAloud(test, [3, 1, 3, 99, '2', -1])).toEqual([1, 3])
    expect(cleanReadAloud(test, [])).toBeUndefined()
    expect(cleanReadAloud(test, 'all')).toBeUndefined()
    const a = remoteApplication('p1', test, { idioma: 'es', tipo: 'oficial' }, { ...result(all(2)), readAloud: [2, 5] })
    expect(a.readAloud).toEqual([2, 5])
  })
})

describe('the person device (YUY-289)', () => {
  it('offers the WhatsApp code only while answers still wait, and drops it once they arrived', () => {
    const sentAt = 1_000
    expect(offersBackupCode(1, false, sentAt, sentAt + 5_000)).toBe(false)
    expect(offersBackupCode(1, false, sentAt, sentAt + 21_000)).toBe(true)
    expect(offersBackupCode(1, true, null, 0)).toBe(true)
    expect(offersBackupCode(0, false, sentAt, sentAt + 60_000)).toBe(false)
    expect(offersBackupCode(0, true, sentAt, sentAt + 60_000)).toBe(false)
  })

  it('shows the sent screen when nothing is left to answer instead of crashing', () => {
    const html = renderToStaticMarkup(
      createElement(Taking, {
        tests: [],
        versions: [],
        mode: 'remote',
        onTestDone: async () => {},
        onExit: () => {},
        renderSent: () => createElement('h1', null, 'sent-screen'),
      }),
    )
    expect(html).toContain('sent-screen')
  })
})

describe('the relay socket (YUY-256)', () => {
  class FakeWebSocket {
    static all: FakeWebSocket[] = []
    static OPEN = 1
    readyState = 0
    onopen: (() => void) | null = null
    onmessage: ((ev: { data: string }) => void) | null = null
    onclose: ((ev: { code: number }) => void) | null = null
    constructor() {
      FakeWebSocket.all.push(this)
    }
    close() {}
  }
  const start = () => {
    FakeWebSocket.all = []
    vi.useFakeTimers()
    vi.stubGlobal('window', globalThis)
    vi.stubGlobal('WebSocket', FakeWebSocket)
    const states: string[] = []
    const socket = new RelaySocket('wss://x/relay/y', () => {}, (s) => states.push(s), [])
    return { socket, states, last: () => FakeWebSocket.all.at(-1)! }
  }
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('stops reconnecting when the relay says the session is over or its limit was reached', () => {
    for (const code of [EXPIRED, LIMIT]) {
      const { last, states } = start()
      last().onclose!({ code })
      vi.advanceTimersByTime(60_000)
      expect(FakeWebSocket.all).toHaveLength(1)
      expect(states.at(-1)).toBe('ended')
      vi.useRealTimers()
    }
  })

  it('keeps retrying when the relay says to try later (1013), without showing it as connected', () => {
    const { last, states } = start()
    last().onopen?.()
    last().onclose!({ code: 1013 })
    expect(states).toEqual(['connecting', 'offline'])
    vi.advanceTimersByTime(1000)
    expect(FakeWebSocket.all).toHaveLength(2)
  })

  it('waits longer each time a link opens and drops at once, and starts over once it stays open', () => {
    const { last } = start()
    const speak = () => last().onmessage!({ data: '{"k":"peer","online":true}' })
    const drop = () => {
      speak()
      last().onclose!({ code: 1006 })
    }
    drop()
    vi.advanceTimersByTime(1000)
    expect(FakeWebSocket.all).toHaveLength(2)
    drop()
    vi.advanceTimersByTime(1000)
    expect(FakeWebSocket.all).toHaveLength(2) // the second wait is 2 s, not 1 s again
    vi.advanceTimersByTime(1000)
    expect(FakeWebSocket.all).toHaveLength(3)
    speak()
    vi.advanceTimersByTime(5000)
    last().onclose!({ code: 1006 })
    vi.advanceTimersByTime(1000)
    expect(FakeWebSocket.all).toHaveLength(4) // stable for 5 s: back to 1 s
  })
})
