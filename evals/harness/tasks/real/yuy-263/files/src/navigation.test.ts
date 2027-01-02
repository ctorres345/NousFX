import { describe, expect, it } from 'vitest'
import { decodeSegment, httpsUrl } from './urls'
import { link, readRoute } from './navigation'

describe('Biblioteca routes', () => {
  it('opens the solved case and its blank worksheet (YUY-191)', () => {
    expect(readRoute(link.caseStudy('phq-9'))).toEqual({ screen: 'caseStudy', id: 'phq-9' })
    expect(readRoute(link.worksheet('phq-9'))).toEqual({ screen: 'worksheet', id: 'phq-9' })
    expect(readRoute('/prueba/phq-9')).toEqual({ screen: 'sheet', id: 'phq-9' })
  })
})

describe('landing page (YUY-302)', () => {
  it('shows the two doors at the root and the test list at /biblioteca', () => {
    expect(readRoute('/')).toEqual({ screen: 'home' })
    expect(readRoute(link.home())).toEqual({ screen: 'home' })
    expect(readRoute(link.library())).toEqual({ screen: 'library' })
    expect(readRoute(link.library('area=mood'))).toEqual({ screen: 'library' })
    expect(link.library('area=mood')).toBe('/biblioteca?area=mood')
  })
})

describe('addresses from outside (YUY-263)', () => {
  it('does not break on a malformed escape', () => {
    expect(readRoute('/prueba/%E0%A4%A')).toEqual({ screen: 'sheet', id: '%E0%A4%A' })
    expect(decodeSegment('phq%2D9')).toBe('phq-9')
  })

  it('links only to https: addresses', () => {
    expect(httpsUrl('https://doi.org/10.1/x')).toBe('https://doi.org/10.1/x')
    for (const bad of ['javascript:alert(1)', 'http://example.org', 'data:text/html,x', 'not a url', '', undefined]) expect(httpsUrl(bad), String(bad)).toBeNull()
  })
})
