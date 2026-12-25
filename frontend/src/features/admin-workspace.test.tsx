import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { AdminWorkspace } from './admin-workspace'
import type { SessionInfo } from './auth'

const session: SessionInfo = {
  username: 'root',
  displayName: 'Root',
  role: 'admin',
  sessionId: 'session-root',
  csrfToken: 'csrf-root',
  expiresAt: '2099-01-01T00:00:00Z',
}

describe('administrator workspace account actions', () => {
  it('loads accounts and submits display-name and role edits with the server-derived CSRF token', async () => {
    const apiFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/admin/users' && !init) {
        return Response.json({ items: [{ id: 2, username: 'line-user', displayName: 'Line', role: 'operator', enabled: true }] })
      }
      if (url === '/api/v1/agent/gateway/status') return Response.json({ configured: false })
      if (url === '/api/v1/admin/users/2' && init?.method === 'PATCH') return Response.json({ id: 2 })
      return Response.json({}, { status: 404 })
    })

    render(<AdminWorkspace session={session} apiFetch={apiFetch} onLogout={vi.fn(async () => undefined)} />)
    await screen.findByText('line-user')
    fireEvent.click(screen.getByRole('button', { name: '编辑' }))
    fireEvent.change(screen.getByLabelText('角色'), { target: { value: 'admin' } })
    fireEvent.change(screen.getByLabelText('显示名'), { target: { value: 'Shift Lead' } })
    fireEvent.click(screen.getByRole('button', { name: '保存账户' }))

    await waitFor(() => expect(apiFetch.mock.calls.some(([url, init]) => String(url) === '/api/v1/admin/users/2' && init?.method === 'PATCH')).toBe(true))
    const update = apiFetch.mock.calls.find(([url, init]) => String(url) === '/api/v1/admin/users/2' && init?.method === 'PATCH')
    expect(JSON.parse(String(update?.[1]?.body))).toEqual({ displayName: 'Shift Lead', role: 'admin' })
  })

  it('loads non-secret environment gateway settings for connectivity testing without returning a key', async () => {
    const apiFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/admin/users') return Response.json({ items: [] })
      if (url === '/api/v1/agent/gateway/status') {
        return Response.json({
          configured: true,
          source: 'environment',
          baseUrl: 'https://gateway.example/v1',
          model: 'model-example',
          allowedHosts: ['gateway.example', '203.0.113.0/24'],
          apiKeyConfigured: true,
        })
      }
      if (url === '/api/v1/agent/gateway/test' && init?.method === 'POST') {
        return Response.json({ reachable: true, latencyMs: 12 })
      }
      return Response.json({}, { status: 404 })
    })

    render(<AdminWorkspace session={session} apiFetch={apiFetch} onLogout={vi.fn(async () => undefined)} />)
    await screen.findByText('账户目录')
    fireEvent.click(screen.getByRole('button', { name: '大模型配置' }))
    const baseUrl = await screen.findByLabelText('Base URL') as HTMLInputElement
    expect(baseUrl.value).toBe('https://gateway.example/v1')
    expect((screen.getByLabelText('Model') as HTMLInputElement).value).toBe('model-example')
    expect((screen.getByLabelText('允许主机 / CIDR') as HTMLInputElement).value).toBe('gateway.example, 203.0.113.0/24')

    fireEvent.click(screen.getByRole('button', { name: '测试连通性' }))
    await waitFor(() => expect(screen.getByText('网关连通 · 12 ms')).toBeTruthy())
    const request = apiFetch.mock.calls.find(([url]) => String(url) === '/api/v1/agent/gateway/test')
    expect(JSON.parse(String(request?.[1]?.body))).toEqual({
      baseUrl: 'https://gateway.example/v1',
      model: 'model-example',
      apiKey: '',
      allowedHosts: ['gateway.example', '203.0.113.0/24'],
    })
  })

  it('shows the backend environment gateway configuration error with its remediation hint', async () => {
    const apiFetch = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === '/api/v1/admin/users') return Response.json({ items: [] })
      if (String(input) === '/api/v1/agent/gateway/status') return Response.json({
        configured: false,
        configError: { code: 'GATEWAY_SCHEME_DENIED', message: '非回环 HTTP 网关主机需要加入 UIAGENT_LLM_ALLOWED_HOSTS，或将 Base URL 改为 HTTPS。' },
      })
      return Response.json({}, { status: 404 })
    })

    render(<AdminWorkspace session={session} apiFetch={apiFetch} onLogout={vi.fn(async () => undefined)} />)
    fireEvent.click(await screen.findByRole('button', { name: '大模型配置' }))
    expect((await screen.findByRole('alert')).textContent).toContain('GATEWAY_SCHEME_DENIED')
    expect(screen.getByRole('alert').textContent).toContain('UIAGENT_LLM_ALLOWED_HOSTS')
  })

  it('maps the final enabled administrator guard to a clear Chinese message', async () => {
    const apiFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/admin/users' && !init) return Response.json({ items: [{ id: 1, username: 'line-admin', displayName: 'Line Admin', role: 'admin', enabled: true }] })
      if (url === '/api/v1/agent/gateway/status') return Response.json({ configured: false })
      if (url === '/api/v1/admin/users/1' && init?.method === 'PATCH') return Response.json({ error: { code: 'ACCOUNT_INVALID', message: 'cannot disable or demote the last enabled administrator' } }, { status: 409 })
      return Response.json({}, { status: 404 })
    })

    render(<AdminWorkspace session={session} apiFetch={apiFetch} onLogout={vi.fn(async () => undefined)} />)
    await screen.findByText('line-admin')
    fireEvent.click(screen.getByRole('button', { name: '编辑' }))
    fireEvent.change(screen.getByLabelText('角色'), { target: { value: 'operator' } })
    fireEvent.click(screen.getByRole('button', { name: '保存账户' }))
    expect((await screen.findByRole('status')).textContent).toContain('至少需要保留一个启用的管理员账号')
  })
})
