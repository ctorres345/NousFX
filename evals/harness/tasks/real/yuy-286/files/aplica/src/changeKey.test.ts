import { describe, expect, it } from 'vitest'
import { changeKey } from './changeKey'
import { createSaveQueue, showAndSave, type Screen } from './saveQueue'

// YUY-286: an edit made while the vault password is being changed must never be lost, and the
// vault must never end up saved with the old key after the new one.

interface Data { n: number; pending?: boolean }
type Key = 'old' | 'new'

const deferred = <T,>() => {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((r) => { resolve = r })
  return { promise, resolve }
}

function setup(initial: Data) {
  const queue = createSaveQueue<Data>()
  queue.reset(initial)
  let shown: Data | null = initial
  const keys: { current: Key | null } = { current: 'old' }
  const screen: Screen<Data> = { get: () => shown, show: (d) => { shown = d } }
  const writes: { data: Data; key: Key }[] = []
  let failNext = false
  const persistLikeVault = (data: Data) => {
    const actual = keys.current
    if (!actual) return Promise.reject(new Error('locked'))
    return queue.save(data, async () => {
      await Promise.resolve()
      if (failNext) {
        failNext = false
        throw new DOMException('Quota exceeded', 'QuotaExceededError')
      }
      writes.push({ data, key: actual })
    })
  }
  const persist = persistLikeVault
  const update = (change: (d: Data) => Data) => showAndSave(queue, screen, change(shown!), persist)
  const untilKeySwitched = async () => { while (keys.current !== 'new') await Promise.resolve() }
  return {
    queue, screen, keys, writes, persist, update, untilKeySwitched,
    shown: () => shown,
    key: () => keys.current,
    lock: () => { keys.current = null; shown = null },
    failNextWrite: () => { failNext = true },
    disk: () => writes.at(-1),
  }
}

const noPending = async () => undefined
const addNothing = (d: Data) => d

describe('changing the vault key (YUY-286)', () => {
  it('keeps an edit made while the new key is derived, and saves it with the new key last', async () => {
    const s = setup({ n: 0 })
    const derived = deferred<Key>()
    const changing = changeKey(s.keys, s.queue, s.screen, () => derived.promise, noPending, addNothing, s.persist)
    const editing = s.update((d) => ({ ...d, n: 1 }))
    derived.resolve('new')
    await Promise.all([changing, editing])
    expect(s.writes.map((w) => w.key), 'the edit saves first with the old key, then everything with the new one').toEqual(['old', 'new'])
    expect(s.disk()).toEqual({ data: { n: 1 }, key: 'new' })
    expect(s.shown()).toEqual({ n: 1 })
    expect(s.key()).toBe('new')
  })

  it('keeps an edit made while the pending records are read with the old key', async () => {
    const s = setup({ n: 0 })
    const read = deferred<void>()
    const changing = changeKey(s.keys, s.queue, s.screen, async () => 'new' as const, () => read.promise, (d) => ({ ...d, pending: true }), s.persist)
    await Promise.resolve()
    const editing = s.update((d) => ({ ...d, n: 1 }))
    read.resolve()
    await Promise.all([changing, editing])
    expect(s.disk()).toEqual({ data: { n: 1, pending: true }, key: 'new' })
    expect(s.shown()).toEqual({ n: 1, pending: true })
  })

  it('saves an edit made right after the switch with the new key, after the key change', async () => {
    const s = setup({ n: 0 })
    const derived = deferred<Key>()
    const changing = changeKey(s.keys, s.queue, s.screen, () => derived.promise, noPending, addNothing, s.persist)
    derived.resolve('new')
    await s.untilKeySwitched()
    const editing = s.update((d) => ({ ...d, n: 2 }))
    await Promise.all([changing, editing])
    expect(s.writes.map((w) => w.key), 'never the old key after the new one').toEqual(['new', 'new'])
    expect(s.disk()).toEqual({ data: { n: 2 }, key: 'new' })
  })

  it('goes back to the old key if the key change cannot be saved', async () => {
    const s = setup({ n: 0 })
    s.failNextWrite()
    await expect(changeKey(s.keys, s.queue, s.screen, async () => 'new' as const, noPending, addNothing, s.persist)).rejects.toThrow()
    expect(s.key(), 'the old password still opens what is saved').toBe('old')
    await s.update((d) => ({ ...d, n: 1 }))
    expect(s.disk()).toEqual({ data: { n: 1 }, key: 'old' })
  })

  it('saves again with the old key when an edit saved with the new key after the key change failed', async () => {
    const s = setup({ n: 0 })
    s.failNextWrite()
    const changing = changeKey(s.keys, s.queue, s.screen, async () => 'new' as const, noPending, addNothing, s.persist)
    await s.untilKeySwitched()
    const editing = s.update((d) => ({ ...d, n: 1 }))
    await expect(changing).rejects.toThrow()
    await editing
    await s.queue.settled()
    expect(s.key()).toBe('old')
    expect(s.disk(), 'what is on disk opens with the key the vault now uses').toEqual({ data: { n: 1 }, key: 'old' })
  })

  it('saves nothing with the new key when the vault is locked while it is derived', async () => {
    const s = setup({ n: 0 })
    const derived = deferred<Key>()
    const changing = changeKey(s.keys, s.queue, s.screen, () => derived.promise, noPending, addNothing, s.persist)
    s.lock()
    derived.resolve('new')
    await expect(changing).rejects.toThrow()
    expect(s.writes).toEqual([])
    expect(s.key()).toBeNull()
  })
})
