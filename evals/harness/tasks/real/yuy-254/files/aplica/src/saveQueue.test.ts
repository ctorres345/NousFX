import { describe, expect, it } from 'vitest'
import { createSaveQueue, inBackground, SaveFailed, showAndSave, type Screen } from './saveQueue'

// YUY-292: a save the browser refuses (storage full or evicted) must not look saved.

interface Data { n: number }

function setup(initial: Data) {
  const queue = createSaveQueue<Data>()
  queue.reset(initial)
  let shown: Data | null = initial
  const screen: Screen<Data> = { get: () => shown, show: (d) => { shown = d } }
  const disk = { data: initial }
  const queuedWrite = (fail = false, wait?: Promise<void>) => (data: Data) =>
    queue.save(data, async () => {
      await wait
      if (fail) throw new DOMException('Quota exceeded', 'QuotaExceededError')
      disk.data = data
    })
  return { queue, screen, disk, shown: () => shown, lock: () => { shown = null }, queuedWrite }
}

describe('saving the vault (YUY-292)', () => {
  it('shows a change right away and keeps it once saved', async () => {
    const s = setup({ n: 0 })
    const one = { n: 1 }
    const saving = showAndSave(s.queue, s.screen, one, s.queuedWrite())
    expect(s.shown()).toBe(one)
    await saving
    expect(s.shown()).toBe(one)
    expect(s.disk.data).toBe(one)
    expect(s.queue.saved).toBe(one)
  })

  it('goes back to what is saved when the write fails, and passes the error on', async () => {
    const s = setup({ n: 0 })
    const saved = s.disk.data
    const one = { n: 1 }
    const failed = showAndSave(s.queue, s.screen, one, s.queuedWrite(true))
    await expect(failed).rejects.toBeInstanceOf(SaveFailed)
    await expect(failed).rejects.toHaveProperty('cause.name', 'QuotaExceededError')
    expect(s.shown()).toBe(saved)
    expect(s.disk.data).toBe(saved)
    expect(s.queue.saved).toBe(saved)
  })

  it('does not go back over a newer change whose save is still queued, and keeps it when that save works', async () => {
    const s = setup({ n: 0 })
    let release!: () => void
    const gate = new Promise<void>((r) => { release = r })
    const one = { n: 1 }
    const two = { n: 2 }
    const first = showAndSave(s.queue, s.screen, one, s.queuedWrite(true, gate))
    const second = showAndSave(s.queue, s.screen, two, s.queuedWrite())
    release()
    await expect(first).rejects.toThrow('Quota exceeded')
    await expect(first, 'nothing went back, so the change is not lost yet').rejects.not.toBeInstanceOf(SaveFailed)
    expect(s.shown(), 'the newer change stays on screen: its save decides').toBe(two)
    await second
    expect(s.shown()).toBe(two)
    expect(s.disk.data).toBe(two)
  })

  it('goes back to the last confirmed save when every queued save fails', async () => {
    const s = setup({ n: 0 })
    const one = { n: 1 }
    await showAndSave(s.queue, s.screen, one, s.queuedWrite())
    const two = { n: 2 }
    const three = { n: 3 }
    const second = showAndSave(s.queue, s.screen, two, s.queuedWrite(true))
    const third = showAndSave(s.queue, s.screen, three, s.queuedWrite(true))
    await expect(second).rejects.toThrow()
    await expect(third).rejects.toThrow()
    expect(s.shown()).toBe(one)
    expect(s.disk.data).toBe(one)
  })

  it('never goes back to older data than a save confirmed later in the queue', async () => {
    const s = setup({ n: 0 })
    const one = { n: 1 }
    const two = { n: 2 }
    const three = { n: 3 }
    const first = showAndSave(s.queue, s.screen, one, s.queuedWrite(true))
    const second = showAndSave(s.queue, s.screen, two, s.queuedWrite())
    const third = showAndSave(s.queue, s.screen, three, s.queuedWrite(true))
    await expect(first).rejects.toThrow()
    await second
    await expect(third).rejects.toThrow()
    expect(s.shown(), 'back to the last save that worked, not to the data before the first one').toBe(two)
    expect(s.disk.data).toBe(two)
  })

  it('shows nothing when the vault was locked while the save was running', async () => {
    const s = setup({ n: 0 })
    const one = { n: 1 }
    const saving = showAndSave(s.queue, s.screen, one, s.queuedWrite(true))
    s.lock()
    await expect(saving).rejects.not.toBeInstanceOf(SaveFailed)
    expect(s.shown()).toBeNull()
  })

  it('handles the error of a save nobody waits for', async () => {
    const s = setup({ n: 0 })
    const one = { n: 1 }
    const unhandled: unknown[] = []
    const onUnhandled = (reason: unknown) => unhandled.push(reason)
    const process = (globalThis as unknown as { process: { on: (e: string, f: typeof onUnhandled) => void; off: (e: string, f: typeof onUnhandled) => void } }).process
    process.on('unhandledRejection', onUnhandled)
    try {
      inBackground(showAndSave(s.queue, s.screen, one, s.queuedWrite(true)))
      await s.queue.settled()
      await new Promise((r) => setTimeout(r, 0))
    } finally {
      process.off('unhandledRejection', onUnhandled)
    }
    expect(unhandled).toEqual([])
    expect(s.shown()).toEqual({ n: 0 })
  })
})

describe('forgetting the data on lock (YUY-254)', () => {
  it('drops the last confirmed save, so no plaintext stays in memory', async () => {
    const { queue } = setup({ n: 1 })
    await queue.forget()
    expect(queue.saved).toBeNull()
  })

  it('lets a save queued before the lock compare against its baseline, then drops it', async () => {
    const { queue } = setup({ n: 1 })
    let release!: () => void
    const gate = new Promise<void>((r) => { release = r })
    let baseline: Data | null | undefined
    const queued = queue.save({ n: 2 }, async () => {
      await gate
      baseline = queue.saved
    })
    const forgotten = queue.forget()
    release()
    await queued
    await forgotten
    expect(baseline).toEqual({ n: 1 })
    expect(queue.saved).toBeNull()
  })

  it('a reset before the queued saves end cancels the forget', async () => {
    const { queue } = setup({ n: 1 })
    let release!: () => void
    const gate = new Promise<void>((r) => { release = r })
    const queued = queue.save({ n: 2 }, () => gate)
    const forgotten = queue.forget()
    queue.reset({ n: 3 })
    release()
    await queued
    await forgotten
    expect(queue.saved).toEqual({ n: 2 })
  })
})

describe('forgetting from inside a save (YUY-254, the newer-Aplica lock in vault.ts)', () => {
  it('gives the save queued behind the same baseline, then drops it', async () => {
    const { queue } = setup({ n: 1 })
    let second: Data | null | undefined
    const first = queue.save({ n: 2 }, async () => {
      void queue.forget()
      throw new Error('newer Aplica')
    })
    const queued = queue.save({ n: 3 }, async () => {
      second = queue.saved
      throw new Error('newer Aplica')
    })
    await expect(first).rejects.toThrow()
    await expect(queued).rejects.toThrow()
    await queue.settled()
    await Promise.resolve()
    expect(second).toEqual({ n: 1 })
    expect(queue.saved).toBeNull()
  })
})
