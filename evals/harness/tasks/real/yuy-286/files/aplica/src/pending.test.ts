import { describe, expect, it } from 'vitest'
import { deriveKey, seal, type Vault } from './crypto'
import { DATA_VERSION, emptyData } from './model'
import { dropUnopenable, PENDING, readPending, type PendingStore } from './pending'

// YUY-286: after a restore, pending records sealed with the replaced key can never be opened,
// so restore deletes the ones readPending lists as unopenable.

const ITER = 1000

function memoryStore(entries: Record<string, Vault>) {
  const map = new Map<string, Vault>(Object.entries(entries))
  const store: PendingStore = {
    keys: async () => [...map.keys()],
    read: async (at) => map.get(at),
    remove: async (at) => map.delete(at),
  }
  return { store, map }
}

describe('pending records (YUY-18, YUY-286)', () => {
  it('opens only the pending records the key fits', async () => {
    const mine = await deriveKey('restaurada123', undefined, ITER)
    const other = await deriveKey('reemplazada123', undefined, ITER)
    const data = { ...emptyData(), personas: [{ id: 'p1', alias: 'A', anioNacimiento: null, sexo: 'F' }] }
    const { store } = memoryStore({
      principal: await seal(mine, emptyData()),
      [PENDING + 'a']: await seal(mine, data),
      [PENDING + 'b']: await seal(other, data),
    })
    const { found, used } = await readPending(store, mine)
    expect(used).toEqual([PENDING + 'a'])
    expect(found[0].personas.map((p) => p.id)).toEqual(['p1'])
  })

  it('lists the pending records the key cannot open, but not one only a newer Aplica can read', async () => {
    const restored = await deriveKey('restaurada123', undefined, ITER)
    const replaced = await deriveKey('reemplazada123', undefined, ITER)
    const { store } = memoryStore({
      principal: await seal(replaced, emptyData()),
      [PENDING + 'old']: await seal(replaced, emptyData()),
      [PENDING + 'mine']: await seal(restored, emptyData()),
      [PENDING + 'onlyNewerAplicaReads']: await seal(restored, { ...emptyData(), dataVersion: DATA_VERSION + 1 }),
    })
    const { used, unopenable } = await readPending(store, restored)
    expect(unopenable).toEqual([PENDING + 'old'])
    expect(used).toEqual([PENDING + 'mine'])
  })

  it('after a restore, deletes the records the restored key cannot open and keeps the rest, even if one delete fails', async () => {
    const restored = await deriveKey('restaurada123', undefined, ITER)
    const replaced = await deriveKey('reemplazada123', undefined, ITER)
    const { store, map } = memoryStore({
      principal: await seal(restored, emptyData()),
      [PENDING + 'a']: await seal(replaced, emptyData()),
      [PENDING + 'b']: await seal(replaced, emptyData()),
      [PENDING + 'mine']: await seal(restored, emptyData()),
    })
    const busy: PendingStore = { ...store, remove: async (at) => { if (at === PENDING + 'a') throw new Error('busy'); return store.remove(at) } }
    await dropUnopenable(busy, restored)
    expect([...map.keys()].sort()).toEqual(['principal', PENDING + 'a', PENDING + 'mine'].sort())
  })
})
