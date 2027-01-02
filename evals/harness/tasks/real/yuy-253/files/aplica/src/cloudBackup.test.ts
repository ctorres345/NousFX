import { describe, expect, it } from 'vitest'
import { autoBackupSupported, backupKey, forgetBackupFile, shareableFile, writeBackupFile, type BackupFileHandle } from './cloudBackup'
import { emptyData } from './model'

describe('backup to your cloud', () => {
  it('saves again when the data changes, but not when only the backup date changes', () => {
    const d = emptyData()
    expect(backupKey(null)).toBeNull()
    expect(backupKey({ ...d, ultimoRespaldo: '2026-10-31T10:00:00Z' })).toBe(backupKey(d))
    expect(backupKey({ ...d, crisisLine: false })).not.toBe(backupKey(d))
  })

  it('offers the .aplica file to the share sheet, or plain text when the browser refuses JSON', () => {
    expect(shareableFile('{}', '2026-10-31', () => true)?.name).toBe('respaldo-aplica-2026-10-31.aplica')
    const chrome = shareableFile('{"a":1}', '2026-10-31', (files) => files[0].type === 'text/plain')
    expect(chrome?.name).toBe('respaldo-aplica-2026-10-31.aplica.txt')
    expect(shareableFile('{}', '2026-10-31', () => false)).toBeNull()
  })

  it('does not offer automatic backup where the browser cannot save to a chosen file', () => {
    expect(autoBackupSupported()).toBe(false)
  })
})

describe('the automatic backup file belongs to one vault (YUY-253)', () => {
  function fakeFile(name = 'respaldo.aplica') {
    const writes: string[] = []
    const handle: BackupFileHandle = {
      name,
      queryPermission: async () => 'granted',
      requestPermission: async () => 'granted',
      createWritable: async () => ({ write: async (d: string) => { writes.push(d) }, close: async () => {} }),
      isSameEntry: async (other) => other.name === name,
    }
    return { handle, writes }
  }

  it('writes the open vault to the chosen file', async () => {
    const { handle, writes } = fakeFile()
    expect(await writeBackupFile(handle, async () => ({ v: 1 }), async () => handle)).toBe(true)
    expect(writes).toEqual(['{"v":1}'])
  })

  it('never writes once the file was forgotten, also from another tab (Borrar todo, Restaurar)', async () => {
    const { handle, writes } = fakeFile()
    expect(await writeBackupFile(handle, async () => ({ other: 'vault' }), async () => undefined)).toBe(false)
    expect(await writeBackupFile(handle, async () => ({ other: 'vault' }), async () => fakeFile('otro.aplica').handle)).toBe(false)
    expect(writes).toEqual([])
  })

  it('drops a write already running when the file is forgotten meanwhile', async () => {
    const { handle, writes } = fakeFile()
    let stored: BackupFileHandle | undefined = handle
    const wrote = writeBackupFile(handle, async () => {
      stored = undefined
      return { other: 'vault' }
    }, async () => stored)
    expect(await wrote).toBe(false)
    expect(writes).toEqual([])
  })
})

describe('forgetting the file when the vault is replaced (YUY-253)', () => {
  const file = { name: 'respaldo.aplica', isSameEntry: async () => true } as unknown as BackupFileHandle
  function store(fail = false) {
    let kept: BackupFileHandle | undefined = file
    return {
      get kept() { return kept },
      load: async () => kept,
      save: async (h: BackupFileHandle) => { kept = h },
      remove: async () => {
        if (fail) throw new DOMException('Quota', 'QuotaExceededError')
        kept = undefined
      },
    }
  }

  it('deletes the stored file, so no tab writes to it again', async () => {
    const s = store()
    await forgetBackupFile(s, true)
    expect(s.kept).toBeUndefined()
    expect(await writeBackupFile(file, async () => ({ other: 'vault' }), s.load)).toBe(false)
  })

  it('gives the file back to the old vault when replacing it fails', async () => {
    const s = store()
    const keepFile = await forgetBackupFile(s, true)
    await keepFile()
    expect(s.kept).toBe(file)
  })

  it('does not give it back over a file chosen meanwhile', async () => {
    const s = store()
    const keepFile = await forgetBackupFile(s, true)
    const chosen = { name: 'nuevo.aplica' } as unknown as BackupFileHandle
    await s.save(chosen)
    await keepFile()
    expect(s.kept).toBe(chosen)
  })

  it('stops Borrar todo and Restaurar when the file cannot be forgotten', async () => {
    await expect(forgetBackupFile(store(true), true)).rejects.toThrow()
  })

  it('does nothing where automatic backup does not exist', async () => {
    const s = store(true)
    await expect(forgetBackupFile(s, false)).resolves.toBeTypeOf('function')
  })
})

describe('vault wiring (YUY-253)', () => {
  it('forgets the backup file in Borrar todo, Restaurar and a new vault, before the vault changes', async () => {
    const source = (await import('./vault.ts?raw')).default
    for (const name of ['deleteAll', 'restore']) {
      const body = source.slice(source.indexOf(`const ${name} = useCallback`))
      expect(body.indexOf('await forgetBackupFile()'), name).toBeGreaterThan(-1)
      expect(body.indexOf('await forgetBackupFile()'), name).toBeLessThan(body.indexOf('await queue.settled()'))
    }
    const create = source.slice(source.indexOf('const create = useCallback'))
    expect(create.indexOf('await forgetBackupFile()')).toBeLessThan(create.indexOf('await persist('))
    expect(create.indexOf('await forgetBackupFile()')).toBeGreaterThan(-1)
  })
})
