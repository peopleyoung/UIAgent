import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from '../App'
import { createDemoDocument } from '../editor/document'
import { createUuid } from './uuid'

const UUID_V4_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

describe('createUuid (non-secure HTTP context compatibility)', () => {
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('uses crypto.randomUUID when available', () => {
    const fixed = '11111111-2222-4333-8444-555555555555'
    const randomUUID = vi.fn(() => fixed)
    vi.stubGlobal('crypto', { randomUUID, getRandomValues: globalThis.crypto.getRandomValues.bind(globalThis.crypto) })

    expect(createUuid()).toBe(fixed)
    expect(randomUUID).toHaveBeenCalledTimes(1)
  })

  it('falls back to crypto.getRandomValues when crypto.randomUUID is undefined', () => {
    const getRandomValues = vi.fn((arr: Uint8Array) => {
      for (let i = 0; i < arr.length; i += 1) arr[i] = (i * 17 + 3) & 0xff
      return arr
    })
    vi.stubGlobal('crypto', { randomUUID: undefined, getRandomValues })

    const value = createUuid()
    expect(value).toMatch(UUID_V4_RE)
    expect(getRandomValues).toHaveBeenCalledTimes(1)
  })

  it('falls back to Math.random when crypto is unavailable', () => {
    vi.stubGlobal('crypto', undefined)
    const value = createUuid()
    expect(value).toMatch(UUID_V4_RE)
  })

  it('renders App and initializes demo document without throwing when crypto.randomUUID is undefined', async () => {
    const origCrypto = globalThis.crypto
    vi.stubGlobal('crypto', {
      randomUUID: undefined,
      getRandomValues: origCrypto.getRandomValues.bind(origCrypto),
    })
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 401, json: async () => ({}) })))

    const demo = createDemoDocument()
    expect(demo.a2uiDocument.createSurface.surfaceId).toMatch(UUID_V4_RE)

    render(<App />)
    expect(await screen.findByText('UIAgent')).toBeTruthy()
  })
})
