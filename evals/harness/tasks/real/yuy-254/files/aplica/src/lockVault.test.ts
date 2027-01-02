import { describe, expect, it } from 'vitest'
import { forgetVault } from './lockVault'
import { createSaveQueue } from './saveQueue'
import vaultSource from './vault.ts?raw'

describe('locking the vault (YUY-254)', () => {
  it('leaves no key or decrypted data in memory, even with a save still running', async () => {
    const queue = createSaveQueue<{ n: number }>()
    queue.reset({ n: 1 })
    const key = { current: 'key' as unknown }
    const data = { current: { n: 2 } as unknown }
    let release!: () => void
    const gate = new Promise<void>((r) => { release = r })
    const saving = queue.save({ n: 2 }, () => gate)
    const forgotten = forgetVault(key, data, queue)
    expect(key.current).toBeNull()
    expect(data.current).toBeNull()
    release()
    await saving
    await forgotten
    expect(queue.saved).toBeNull()
  })

  it('is what every path of vault.ts that ends locked runs', () => {
    const lockedStates = vaultSource.split("setState({ phase: 'locked' })").length - 1
    expect(lockedStates).toBe(2)
    // Each of them (the lock button and the newer-Aplica lock) and unlock's failure path forget the vault.
    for (const part of vaultSource.split("setState({ phase: 'locked' })").slice(0, -1)) {
      expect(part.slice(-160)).toContain('forgetVault(key, dataRef, queue)')
    }
    expect(vaultSource).toMatch(/catch \(err\) \{\s*\/\/[^\n]*\n\s*void forgetVault\(key, dataRef, queue\)\s*throw err/)
  })
})
