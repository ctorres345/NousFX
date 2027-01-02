import { describe, expect, it } from 'vitest'
import gad7 from '../../data/pruebas/gad-7.json'
import phq9 from '../../data/pruebas/phq-9.json'
import type { Test } from '@core/domain/types'
import { checkPassword, currentKey, unseal, seal, WrongPassword, deriveKey, isVault, ITERATIONS, LEGACY_FORMAT, MAX_ITERATIONS, type Vault } from './crypto'
import { historyCsv, forFile } from './export'
import {
  addAdministration,
  administrationsOf,
  birthYearOptions,
  deletePerson,
  scoreAdministration,
  setCrisisLine,
  showsCrisisLine,
  emptyData,
  savePerson,
  personFromForm,
  needsBackup,
  normalizeData,
  DATA_VERSION,
  mergePending,
  newItems,
  migrateData,
  NewerDataVersion,
  withDataVersion,
  type Administration,
  type Migration,
  validBirthYear,
  type Person,
  MAX_BATTERY_NAME,
  validForRestore,
} from './model'
import { readAplicaRoute } from './routes'

const PHQ9 = phq9 as unknown as Test
const GAD7 = gad7 as unknown as Test
// The app's own rounds: unseal and isVault refuse fewer (YUY-263). About 0.1 s per key here.
const ITER = ITERATIONS

const person: Person = { id: 'p1', alias: 'R.M.', anioNacimiento: 1998, sexo: 'F', nombre: '', notas: '', creada: '2026-10-01T10:00:00Z' }
const all = (test: Test, value: number) => Object.fromEntries(test.items.map((it) => [it.n, value]))
const administration = (id: string, test: Test, value: number, date: string): Administration => ({
  id,
  personaId: person.id,
  pruebaId: test.id,
  fecha: date,
  respuestas: all(test, value),
  adicional: null,
})

describe('crypto', () => {
  it('opens with the right password and returns the same content', async () => {
    const key = await deriveKey('una frase larga', undefined, ITER)
    const vault = await seal(key, { hola: 'mundo', n: [1, 2] })
    expect(isVault(vault)).toBe(true)
    expect(vault.datos).not.toContain('mundo')
    const { content } = await unseal(vault, 'una frase larga')
    expect(content).toEqual({ hola: 'mundo', n: [1, 2] })
  })

  it('rejects a wrong password', async () => {
    const vault = await seal(await deriveKey('correcta123', undefined, ITER), { a: 1 })
    await expect(unseal(vault, 'otra-cosa-123')).rejects.toBeInstanceOf(WrongPassword)
  })

  it('uses a different iv on every save', async () => {
    const key = await deriveKey('correcta123', undefined, ITER)
    const [a, b] = [await seal(key, 1), await seal(key, 1)]
    expect(a.iv).not.toBe(b.iv)
    expect(a.kdf.sal).toBe(b.kdf.sal)
  })

  it('opens a vault larger than one base64 chunk (YUY-295)', async () => {
    const key = await deriveKey('correcta123', undefined, ITER)
    const content = { text: 'ñ'.repeat(100_000) }
    expect((await unseal(await seal(key, content), 'correcta123')).content).toEqual(content)
  })

  it('recognizes only Aplica backup files', () => {
    expect(isVault({ formato: 'otro' })).toBe(false)
    expect(isVault(null)).toBe(false)
  })

  it('accepts backups made when the site was called Yuyay Tapuy', async () => {
    const key = await deriveKey('correcta123', undefined, ITER)
    const vault: Vault = { ...(await seal(key, 1)), formato: LEGACY_FORMAT }
    expect(isVault(vault)).toBe(true)
    expect((await unseal(vault, 'correcta123')).content).toBe(1)
  })
})

describe('crypto: untrusted backups and passwords (YUY-263)', () => {
  const withRounds = (vault: Vault, iteraciones: unknown) => ({ ...vault, kdf: { ...vault.kdf, iteraciones } }) as Vault

  it('accepts only whole PBKDF2 rounds between the app minimum and 10 million', async () => {
    const vault = await seal(await deriveKey('correcta123', undefined, ITER), 1)
    expect(isVault(withRounds(vault, ITERATIONS))).toBe(true)
    expect(isVault(withRounds(vault, MAX_ITERATIONS))).toBe(true)
    for (const bad of [1000, ITERATIONS - 1, MAX_ITERATIONS + 1, ITERATIONS + 0.5, '600000', Infinity, NaN]) {
      expect(isVault(withRounds(vault, bad)), String(bad)).toBe(false)
    }
  })

  it('refuses to open a vault with too few or too many rounds, even if it skipped isVault', async () => {
    const weak = await seal(await deriveKey('correcta123', undefined, 1000), 1)
    await expect(unseal(weak, 'correcta123')).rejects.toBeInstanceOf(RangeError)
    const vault = await seal(await deriveKey('correcta123', undefined, ITER), 1)
    await expect(unseal(withRounds(vault, 1e12), 'correcta123')).rejects.toBeInstanceOf(RangeError)
  })

  it('gives a stronger key to a vault sealed with fewer rounds than the app uses now', async () => {
    const old = await deriveKey('correcta123', undefined, ITER)
    const upgraded = await currentKey(old, 'correcta123', ITER * 2)
    expect(upgraded.iterations).toBe(ITER * 2)
    expect(upgraded.salt).not.toEqual(old.salt)
    expect((await unseal(withRounds(await seal(upgraded, 7), ITER * 2), 'correcta123')).content).toBe(7)
    expect(await currentKey(old, 'correcta123', ITER)).toBe(old)
  })

  it('keeps passwords under 10 characters out of the vault', () => {
    expect(() => checkPassword('123456789')).toThrow(RangeError)
    expect(() => checkPassword('1234567890')).not.toThrow()
  })
})

describe('model', () => {
  it('adds, edits and deletes persons together with their administrations', () => {
    let d = savePerson(emptyData(), person)
    d = savePerson(d, { ...person, alias: 'R.' })
    expect(d.personas).toHaveLength(1)
    expect(d.personas[0].alias).toBe('R.')
    d = addAdministration(d, administration('a1', PHQ9, 1, '2026-10-02T10:00:00Z'))
    d = deletePerson(d, person.id)
    expect(d.personas).toHaveLength(0)
    expect(d.aplicaciones).toHaveLength(0)
  })

  it('keeps fields the person form does not edit, and lets it clear the ones it does (YUY-290)', () => {
    const stored: Person = { ...person, nombre: 'Rosa Quispe', notas: 'x', easyReading: true }
    const fields = { alias: 'R.', anioNacimiento: null, sexo: null, nombre: '', notas: '', areas: [] }
    let d = savePerson(emptyData(), stored)
    d = savePerson(d, personFromForm(stored, fields, 'ignored', '2030-01-01T00:00:00Z'))
    expect(d.personas[0]).toEqual({ ...stored, ...fields })
    expect(d.personas[0].easyReading).toBe(true)
    expect(d.personas[0].id).toBe(stored.id)
    expect(d.personas[0].creada).toBe(stored.creada)
    expect(personFromForm(null, fields, 'n1', '2030-01-01T00:00:00Z')).toEqual({ id: 'n1', creada: '2030-01-01T00:00:00Z', ...fields })
  })

  it("sorts a person's administrations by date", () => {
    let d = savePerson(emptyData(), person)
    d = addAdministration(d, administration('b', PHQ9, 1, '2026-10-20T10:00:00Z'))
    d = addAdministration(d, administration('a', PHQ9, 2, '2026-10-01T10:00:00Z'))
    expect(administrationsOf(d, person.id).map((a) => a.id)).toEqual(['a', 'b'])
  })

  it('scores with the shared engine and does not fail if the test does not match', () => {
    expect(scoreAdministration(PHQ9, administration('a', PHQ9, 1, '2026-10-01T10:00:00Z'))?.subscales[0].score).toBe(9)
    expect(scoreAdministration(undefined, administration('a', PHQ9, 1, '2026-10-01T10:00:00Z'))).toBeNull()
    expect(scoreAdministration(GAD7, administration('a', PHQ9, 1, '2026-10-01T10:00:00Z'))?.subscales[0].score).toBe(7)
    expect(scoreAdministration(PHQ9, { ...administration('a', PHQ9, 1, '2026-10-01T10:00:00Z'), respuestas: {} })).toBeNull()
  })

  it('reminds to back up after 7 days or if there was never a backup', () => {
    const d = savePerson(emptyData(), person)
    const now = new Date('2026-10-29T12:00:00Z')
    expect(needsBackup(emptyData(), now)).toBe(false)
    expect(needsBackup(d, now)).toBe(true)
    expect(needsBackup({ ...d, ultimoRespaldo: '2026-10-25T12:00:00Z' }, now)).toBe(false)
    expect(needsBackup({ ...d, ultimoRespaldo: '2026-10-21T12:00:00Z' }, now)).toBe(true)
  })

  it('tolerates backups with missing fields', () => {
    expect(normalizeData({ personas: [person] })).toEqual({ personas: [{ ...person, areas: [] }], aplicaciones: [], ultimoRespaldo: null })
    expect(normalizeData({ personas: [{ ...person, areas: ['sleep', 'depression'] }] }).personas[0].areas).toEqual(['sleep'])
    expect(normalizeData('x')).toEqual(emptyData())
  })

  it('leaves out administrations a damaged or crafted backup could hold, and cuts long battery names (YUY-263)', () => {
    const good = administration('a1', PHQ9, 1, '2026-10-02T10:00:00Z')
    const bad = [null, 'x', [], { ...good, id: 7 }, { ...good, fecha: undefined }, { ...good, respuestas: 'x' }, { ...good, respuestas: null }, { ...good, adicional: 'x' }]
    const restored = validForRestore(normalizeData({ personas: [person], aplicaciones: [good, ...bad] }))
    expect(restored.aplicaciones).toEqual([good])
    // An unlock never drops what this Aplica saved, even an entry it would not restore.
    expect(normalizeData({ aplicaciones: [good, ...bad] }).aplicaciones).toHaveLength(1 + bad.length)
    const odd = { ...good, readAloud: 'x', itemTimes: { 1: null }, version: { idioma: 'es', tipo: 'x' }, mode: 'moon' }
    expect(validForRestore(normalizeData({ aplicaciones: [odd] })).aplicaciones).toEqual([good])
    const fine = { ...good, readAloud: [1], itemTimes: { 1: { ms: 5, changes: 0 } }, version: { idioma: 'es', tipo: 'oficial' }, mode: 'remote' }
    expect(validForRestore(normalizeData({ aplicaciones: [fine] })).aplicaciones).toEqual([fine])
    const battery = { id: 'b1', name: 'x'.repeat(500), updated: '2026-10-02', tests: [] }
    expect(normalizeData({ batteries: [battery] }).batteries?.[0].name).toBe('x'.repeat(MAX_BATTERY_NAME))
  })
})

describe('data format versions (YUY-18)', () => {
  // A vault saved before versions existed: no `dataVersion`.
  const legacy = { personas: [person], aplicaciones: [administration('a1', PHQ9, 1, '2026-10-02T10:00:00Z')], ultimoRespaldo: null }

  it('saves the current version and reads it back to the same data', async () => {
    const data = normalizeData(legacy)
    expect(withDataVersion(data).dataVersion).toBe(DATA_VERSION)
    const key = await deriveKey('contraseña-larga', undefined, ITER)
    const { content } = await unseal(await seal(key, withDataVersion(data)), 'contraseña-larga')
    expect(normalizeData(content)).toEqual(data)
  })

  it('reads data without a version as version 1, as before', () => {
    expect(normalizeData(legacy)).toEqual(normalizeData({ ...legacy, dataVersion: 1 }))
    expect(normalizeData({ ...legacy, dataVersion: 'x' })).toEqual(normalizeData(legacy))
    expect(normalizeData(legacy)).not.toHaveProperty('dataVersion')
  })

  it('runs every step from the saved version to the current one, in order', () => {
    const steps: Migration[] = [(d) => ({ ...d, trail: ['1→2'] }), (d) => ({ ...d, trail: [...(d.trail as string[]), '2→3'] })]
    expect(migrateData({ a: 1 }, steps)).toEqual({ a: 1, trail: ['1→2', '2→3'] })
    expect(migrateData({ a: 1, dataVersion: 2, trail: ['saved as 2'] }, steps)).toEqual({ a: 1, trail: ['saved as 2', '2→3'] })
    expect(migrateData({ a: 1, dataVersion: 3 }, steps)).toEqual({ a: 1 })
  })

  it('merges what an older tab could not save: only persons, administrations and batteries it lacks', () => {
    const current = { ...normalizeData(legacy), batteries: [{ id: 'b1', name: 'Ánimo', tests: [{ id: 'phq-9', idioma: 'es' }], updated: '2026-10-30T00:00:00Z' }] }
    const other: Person = { ...person, id: 'p2', alias: 'Otra' }
    const pending = {
      ...normalizeData(legacy),
      personas: [{ ...person, alias: 'Cambiado en la pestaña vieja' }, other],
      aplicaciones: [...normalizeData(legacy).aplicaciones, administration('a2', GAD7, 0, '2026-11-02T10:00:00Z')],
    }
    const merged = mergePending(current, pending)
    expect(merged.personas.map((p) => p.alias)).toEqual([person.alias, 'Otra'])
    expect(merged.aplicaciones.map((a) => a.id)).toEqual(['a1', 'a2'])
    expect(merged.batteries).toEqual(current.batteries)
    expect(mergePending(normalizeData(legacy), normalizeData(legacy))).toEqual(normalizeData(legacy))
  })

  it('keeps apart only what was created since the last save, so deletions elsewhere are not undone', () => {
    const saved = normalizeData(legacy)
    const other: Person = { ...person, id: 'p2', alias: 'Otra' }
    const now = { ...saved, personas: [{ ...person, alias: 'Editada' }, other], aplicaciones: [...saved.aplicaciones, administration('a2', GAD7, 0, '2026-11-02T10:00:00Z')] }
    const created = newItems(now, saved)
    expect(created.personas.map((p) => p.id)).toEqual(['p2'])
    expect(created.aplicaciones.map((a) => a.id)).toEqual(['a2'])
    // The newer tab deleted the person and the administration this tab had loaded: they stay deleted.
    const elsewhere = { ...saved, personas: [], aplicaciones: [] }
    expect(mergePending(elsewhere, created).personas.map((p) => p.id)).toEqual(['p2'])
    expect(mergePending(elsewhere, created).aplicaciones.map((a) => a.id)).toEqual(['a2'])
  })

  it('refuses data from a newer version instead of dropping what it does not know', () => {
    expect(() => normalizeData({ ...legacy, dataVersion: DATA_VERSION + 1, futureField: [1] })).toThrow(NewerDataVersion)
    expect(() => migrateData({ dataVersion: 3 }, [(d) => d])).toThrow(NewerDataVersion)
  })
})

describe('Línea 113 notice (YUY-133)', () => {
  it('is on by default, also in vaults saved before the setting existed', () => {
    expect(showsCrisisLine(emptyData())).toBe(true)
  })
  it('can be turned off and on again', () => {
    const off = setCrisisLine(emptyData(), false)
    expect(showsCrisisLine(off)).toBe(false)
    expect(showsCrisisLine(setCrisisLine(off, true))).toBe(true)
  })
})

describe('export', () => {
  it('builds the history CSV with score, band and alert', () => {
    const csv = historyCsv([administration('a', PHQ9, 1, '2026-10-01T10:00:00Z'), administration('b', GAD7, 3, '2026-10-02T10:00:00Z')], [PHQ9, GAD7])
    const rows = csv.replace('﻿', '').trim().split('\r\n')
    expect(rows[0]).toBe('Fecha,Prueba,Versión,Subescala,Puntaje,Máximo,Banda,Alerta')
    expect(rows[1]).toContain(',Puntaje total,9,27,Leve,Sí')
    expect(rows[2]).toContain(',Puntaje total,21,21,Severa,No')
    expect(rows).toHaveLength(3)
  })

  it('keeps a cell that starts like a formula as text, so a spreadsheet never runs it (YUY-263)', () => {
    for (const start of ['=', '+', '-', '@', '\t', '\r']) {
      const named = { ...PHQ9, nombre: `${start}HYPERLINK("https://x.example")` }
      const row = historyCsv([administration('a', named, 1, '2026-10-01T10:00:00Z')], [named]).split('\r\n')[1]
      expect(row, JSON.stringify(start)).toContain(`'${start}HYPERLINK`)
    }
  })

  it('keeps the real name and odd characters out of the file name', () => {
    expect(forFile('José M. Ñ')).toBe('jose-m-n')
    expect(forFile('***')).toBe('persona')
  })
})

describe('routes', () => {
  it('reads the panel routes', () => {
    expect(readAplicaRoute('')).toEqual({ screen: 'panel' })
    expect(readAplicaRoute('#/persona/abc')).toEqual({ screen: 'person', id: 'abc' })
    expect(readAplicaRoute('#/persona/abc/aplicar')).toEqual({ screen: 'apply', id: 'abc' })
    expect(readAplicaRoute('#/aplicacion/x1')).toEqual({ screen: 'report', id: 'x1' })
    expect(readAplicaRoute('#/ajustes')).toEqual({ screen: 'settings' })
  })

  it('does not break on a malformed escape in the address (YUY-263)', () => {
    expect(readAplicaRoute('#/persona/%E0%A4%A')).toEqual({ screen: 'person', id: '%E0%A4%A' })
    expect(readAplicaRoute('#/%')).toEqual({ screen: 'panel' })
  })
})

describe('birth year', () => {
  const now = new Date('2026-10-29T12:00:00Z')

  it('accepts only whole years from 120 years ago to this year', () => {
    expect(validBirthYear(1998, now)).toBe(true)
    expect(validBirthYear(2026, now)).toBe(true)
    expect(validBirthYear(1906, now)).toBe(true)
    expect(validBirthYear(1905, now)).toBe(false)
    expect(validBirthYear(2027, now)).toBe(false)
    expect(validBirthYear(1998.5, now)).toBe(false)
    expect(validBirthYear(Number('asdf'), now)).toBe(false)
    expect(validBirthYear('1998', now)).toBe(false)
  })

  it('offers every valid year, newest first', () => {
    const years = birthYearOptions(now)
    expect(years[0]).toBe(2026)
    expect(years.at(-1)).toBe(1906)
    expect(years.every((y) => validBirthYear(y, now))).toBe(true)
  })

  it('drops an invalid saved year when loading data', () => {
    const data = normalizeData({ personas: [{ ...person, anioNacimiento: 'asdf' }, person] })
    expect(data.personas.map((p) => p.anioNacimiento)).toEqual([null, 1998])
  })
})
