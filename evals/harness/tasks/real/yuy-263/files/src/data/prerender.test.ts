import { describe, expect, it } from 'vitest'
// @ts-expect-error: plain JavaScript build script, without types.
import { httpsOnly, LIBRARY_PAGE, pageFor, sheetsForPages } from '../../scripts/prerender.mjs'
import { LIBRARY_PATH } from '../sites'
import { catalog } from './catalog'

describe('ficha pages for search engines and link previews (YUY-176, YUY-177)', () => {
  it('builds one page per ficha, with the same ids and names as the app', () => {
    const pages = (sheetsForPages() as { id: string; name: string }[]).map((f) => [f.id, f.name]).sort()
    expect(pages).toEqual(catalog.map((f) => [f.id, f.name]).sort())
  })

  it('prerenders the test list at the path the app reads it from (YUY-302)', () => {
    expect(LIBRARY_PAGE).toBe(LIBRARY_PATH)
  })

  it('puts only an escaped https: address in the page (YUY-263)', () => {
    const template = '<title>x</title><meta property="og:url" content="" /><meta property="og:image" content="" />'
    const page = pageFor(template, { title: 't', description: 'd', path: '/prueba/a"b<c', image: { path: '/x.png', alt: 'a' } }) as string
    expect(page).toContain('href="https://yuyay.cjtech.dev/prueba/a&quot;b&lt;c"')
    expect(page).not.toContain('a"b<c')
    expect(() => httpsOnly('javascript:alert(1)')).toThrow()
    expect(() => httpsOnly('http://yuyay.cjtech.dev/')).toThrow()
  })
})
