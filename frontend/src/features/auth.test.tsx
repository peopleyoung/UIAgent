import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from '../App'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('session based workspace routing', () => {
  it('shows login after 401 and routes from the role returned by login without loading business data', async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/session') return Response.json({ error: { code: 'UNAUTHENTICATED' } }, { status: 401 })
      if (url === '/api/v1/session/login') {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>
        expect(body).toEqual({ username: 'root', password: 'test-password' })
        return Response.json({ username: 'root', displayName: 'Root', role: 'admin', sessionId: 's-root', csrfToken: 'csrf-root', expiresAt: '2099-01-01T00:00:00Z' })
      }
      if (url === '/api/v1/admin/users') return Response.json({ items: [] })
      if (url === '/api/v1/agent/gateway/status') return Response.json({ configured: false })
      throw new Error(`unexpected request: ${url}`)
    })
    vi.stubGlobal('fetch', fetcher)

    render(<App />)
    await screen.findByRole('form', { name: 'UIAgent 工控登录' })
    expect(screen.queryByRole('combobox', { name: '角色' })).toBeNull()
    fireEvent.change(screen.getByLabelText('账号'), { target: { value: 'root' } })
    fireEvent.change(screen.getByLabelText('密码'), { target: { value: 'test-password' } })
    fireEvent.click(screen.getByRole('button', { name: '登录控制台' }))

    await screen.findByText('账户目录')
    await waitFor(() => expect(fetcher.mock.calls.some(([url]) => String(url) === '/api/v1/schemes')).toBe(false))
  })
})
