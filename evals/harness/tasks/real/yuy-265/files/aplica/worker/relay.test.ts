import { describe, expect, it } from 'vitest'
import worker, { RelayRoom } from './relay'
import { allowedOrigin, EXPIRED, FORGET_AFTER_MS, frameTooLarge, isPresence, MAX_FRAME, MAX_FRAMES_PER_SOCKET, PERSON_SEAT_COOLDOWN_MS, SESSION_LIFETIME_MS } from './rules'

class FakeSocket {
  sent: string[] = []
  closed: number | null = null
  attachment: unknown = null
  send(m: string) {
    this.sent.push(m)
  }
  close(code?: number) {
    this.closed = code ?? 1000
  }
  serializeAttachment(v: unknown) {
    this.attachment = v
  }
  deserializeAttachment() {
    return this.attachment
  }
}

function room() {
  const sockets: { ws: FakeSocket; tags: string[] }[] = []
  const stored = new Map<string, unknown>()
  const alarms: number[] = []
  const storage = {
    get: async (k: string) => stored.get(k),
    put: async (k: string, v: unknown) => void stored.set(k, v),
    deleteAll: async () => stored.clear(),
    setAlarm: async (at: number) => void alarms.push(at),
  }
  const ctx = {
    storage,
    acceptWebSocket: (ws: FakeSocket, tags: string[]) => sockets.push({ ws, tags }),
    getWebSockets: (tag?: string) => sockets.filter((s) => s.ws.closed === null && (!tag || s.tags.includes(tag))).map((s) => s.ws),
    getTags: (ws: FakeSocket) => sockets.find((s) => s.ws === ws)?.tags ?? [],
  }
  const join = (role: string) => {
    const ws = new FakeSocket()
    for (const old of ctx.getWebSockets(role)) old.close(4000)
    ctx.acceptWebSocket(ws, [role])
    ws.serializeAttachment({ frames: 0, since: 0, until: Infinity })
    return ws
  }
  return { r: new RelayRoom(ctx as never), join, stored, alarms }
}

describe('relay', () => {
  it('only accepts sockets from the same site (or localhost)', () => {
    expect(allowedOrigin('https://yuyay-aplica.cjtech.dev', 'https://yuyay-aplica.cjtech.dev/relay/x')).toBe(true)
    expect(allowedOrigin('https://evil.example', 'https://yuyay-aplica.cjtech.dev/relay/x')).toBe(false)
    expect(allowedOrigin(null, 'https://yuyay-aplica.cjtech.dev/relay/x')).toBe(false)
    expect(allowedOrigin('http://localhost:5173', 'http://localhost:8787/relay/x')).toBe(true)
  })

  it('forwards frames verbatim to the other side only', () => {
    const { r, join } = room()
    const pro = join('pro')
    const person = join('person')
    r.webSocketMessage(person as never, '{"e":"cifrado"}')
    expect(pro.sent).toEqual(['{"e":"cifrado"}'])
    expect(person.sent).toEqual([])
    r.webSocketMessage(pro as never, '{"e":"otro"}')
    expect(person.sent).toEqual(['{"e":"otro"}'])
  })

  it('drops binary or oversized frames and stops a socket that sends too many', () => {
    const { r, join } = room()
    const pro = join('pro')
    const person = join('person')
    r.webSocketMessage(person as never, 'x'.repeat(MAX_FRAME + 1))
    expect(person.closed).toBe(1009)
    expect(pro.sent).toEqual([])
    const again = join('person')
    again.serializeAttachment({ frames: MAX_FRAMES_PER_SOCKET })
    r.webSocketMessage(again as never, 'hola')
    expect(again.closed).toBe(1008)
  })

  it('tells the other side when one leaves, but not when it was replaced by a newer socket', () => {
    const { r, join } = room()
    const pro = join('pro')
    const first = join('person')
    join('person')
    r.webSocketClose(first as never, 4000)
    expect(pro.sent).toEqual([])
    const [second] = [join('person')]
    second.closed = 1006
    r.webSocketClose(second as never, 1006)
    expect(pro.sent).toEqual(['{"k":"peer","online":false}'])
  })
})

describe('relay hardening (YUY-265)', () => {
  const request = (role: string) => new Request(`https://yuyay-aplica.cjtech.dev/relay/AAAAAAAAAAAAAAAAAAAAAA?role=${role}`)

  it('never forwards presence frames a client sends', () => {
    const { r, join } = room()
    const pro = join('pro')
    const person = join('person')
    r.webSocketMessage(person as never, '{"k":"peer","online":false}')
    r.webSocketMessage(person as never, '{"k":"busy"}')
    expect(pro.sent).toEqual(['{"k":"busy"}'])
    expect(isPresence('{"e":"peer"}')).toBe(false)
    expect(isPresence('{"k":"pe\\u0065r","online":false}')).toBe(true)
    expect(isPresence('{ "online": true, "k" : "peer" }')).toBe(true)
  })

  it('measures frames in bytes, not UTF-16 units', () => {
    const accents = 'ñ'.repeat(MAX_FRAME / 2 + 1)
    expect(accents.length).toBeLessThan(MAX_FRAME)
    expect(frameTooLarge(accents)).toBe(true)
    expect(frameTooLarge('x'.repeat(MAX_FRAME))).toBe(false)
    const { r, join } = room()
    const person = join('person')
    r.webSocketMessage(person as never, accents)
    expect(person.closed).toBe(1009)
  })

  it('stores the start on the first connection and refuses connections once 2 hours passed', async () => {
    const { r, join, stored, alarms } = room()
    const person = join('person')
    person.serializeAttachment({ frames: 0, since: Date.now(), until: Infinity, tookOver: true })
    // Taking the seat again right away is refused (cooldown), after the start was stored.
    expect((await r.fetch(request('person'))).status).toBe(429)
    expect(stored.get('started')).toBeTypeOf('number')
    expect(alarms).toEqual([(stored.get('started') as number) + SESSION_LIFETIME_MS])
    stored.set('started', Date.now() - SESSION_LIFETIME_MS)
    expect((await r.fetch(request('pro'))).status).toBe(410)
  })

  it('does not let the person seat be taken again right after it was taken over', async () => {
    const { r, join } = room()
    const person = join('person')
    person.serializeAttachment({ frames: 0, since: Date.now() - PERSON_SEAT_COOLDOWN_MS + 1000, until: Infinity, tookOver: true })
    expect((await r.fetch(request('person'))).status).toBe(429)
    // A socket that did not take the seat from anyone (the first device) can be replaced at once.
    person.serializeAttachment({ frames: 0, since: Date.now(), until: Infinity, tookOver: false })
    await expect(r.fetch(request('person'))).rejects.toThrow() // gets past the checks to WebSocketPair, which node lacks
  })

  it('closes a socket whose session ended, and the alarm closes the room and later forgets it', async () => {
    const { r, join, stored, alarms } = room()
    const pro = join('pro')
    const person = join('person')
    person.serializeAttachment({ frames: 0, since: 0, until: Date.now() - 1 })
    r.webSocketMessage(person as never, '{"e":"x"}')
    expect(person.closed).toBe(EXPIRED)
    expect(pro.sent).toEqual([])
    const started = Date.now() - SESSION_LIFETIME_MS
    stored.set('started', started)
    await r.alarm()
    expect(pro.closed).toBe(EXPIRED)
    expect(alarms.at(-1)).toBe(started + SESSION_LIFETIME_MS + FORGET_AFTER_MS)
    stored.set('started', Date.now() - SESSION_LIFETIME_MS - FORGET_AFTER_MS)
    await r.alarm()
    expect(stored.size).toBe(0)
  })
})

describe('worker routes', () => {
  const assets: string[] = []
  const env = {
    ASSETS: { fetch: async (r: Request) => (assets.push(new URL(r.url).pathname), new Response('spa')) },
    RELAY: { idFromName: () => 'id', get: () => ({ fetch: async () => new Response('room') }) },
    SYNC: { idFromName: () => 'id', get: () => ({ fetch: async () => new Response('box') }) },
  }
  const get = (path: string, headers: Record<string, string> = {}) => worker.fetch(new Request(`https://yuyay-aplica.cjtech.dev${path}`, { headers }), env as never)

  it('answers unknown /relay and /sync paths with a 404, never the SPA', async () => {
    for (const path of ['/relay', '/relay/', '/relay/short', '/relay/AAAAAAAAAAAAAAAAAAAAAA/x', '/sync', '/sync/unknown']) {
      const res = await get(path)
      expect(res.status, path).toBe(404)
      expect(res.headers.get('X-Content-Type-Options'), path).toBe('nosniff')
    }
    expect(assets).toEqual([])
  })

  it('sends nosniff on its own error responses', async () => {
    const id = 'AAAAAAAAAAAAAAAAAAAAAA'
    const noUpgrade = await get(`/relay/${id}`)
    expect(noUpgrade.status).toBe(426)
    expect(noUpgrade.headers.get('X-Content-Type-Options')).toBe('nosniff')
    const badOrigin = await get(`/relay/${id}?role=person`, { Upgrade: 'websocket', Origin: 'https://evil.example' })
    expect(badOrigin.status).toBe(403)
    expect(badOrigin.headers.get('X-Content-Type-Options')).toBe('nosniff')
    const sync = await get('/sync/hello')
    expect(sync.status).toBe(405)
    expect(sync.headers.get('X-Content-Type-Options')).toBe('nosniff')
  })
})
