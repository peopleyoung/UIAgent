import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { createDemoDocument } from './editor/document'
import './styles.css'

type Listener = EventListenerOrEventListenerObject

class MockWebSocket {
  static instances: MockWebSocket[] = []
  readonly listeners = new Map<string, Set<Listener>>()
  readonly sent: string[] = []
  closeCalls = 0

  constructor(readonly url: string) {
    MockWebSocket.instances.push(this)
  }

  addEventListener(type: string, listener: Listener) {
    const listeners = this.listeners.get(type) ?? new Set<Listener>()
    listeners.add(listener)
    this.listeners.set(type, listeners)
  }

  removeEventListener(type: string, listener: Listener) {
    this.listeners.get(type)?.delete(listener)
  }

  send(data: string) {
    this.sent.push(data)
  }

  close() {
    this.closeCalls += 1
    this.emit(new Event('close'))
  }

  emit(event: Event) {
    for (const listener of this.listeners.get(event.type) ?? []) {
      if (typeof listener === 'function') listener.call(this, event)
      else listener.handleEvent(event)
    }
  }
}

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.localStorage.clear()
  window.history.replaceState(null, '', '/')
  MockWebSocket.instances = []
})

describe('live A2UI subscription lifecycle', () => {
  it('applies the global dark option palette to selects outside the toolbar', () => {
    const select = document.createElement('select')
    select.className = 'doc-select'
    select.innerHTML = '<option>方案</option>'
    document.body.append(select)

    expect(getComputedStyle(select.options[0]!).backgroundColor).toBe('rgb(14, 23, 32)')
    expect(getComputedStyle(select.options[0]!).color).toBe('rgb(231, 238, 247)')
    select.remove()
  })

  it('keeps one WebSocket and Surface across a 10 Hz stream, design edits, mode switch, and closes on unmount', async () => {
    const manifest = {
      schemeId: 'scheme-test',
      schemeRevision: 1,
      flows: [{ uuid: '00000000-0000-4000-8000-000000000002', name: 'Test flow', role: 'station' }],
      nodes: [],
      triggers: [],
    }
    const defaultDocument = createDemoDocument()
    const totalMetric = defaultDocument.a2uiDocument.createSurface.components.find((component) => component.component === 'KpiMetricTile')!
    totalMetric.label = '累计检测'
    totalMetric.value = { '@path': '/statistics/total' }
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/session') return { ok: true, json: async () => ({ sessionId: 'sess-operator-1', csrfToken: 'csrf-1', expiresAt: '2099-01-01T00:00:00Z', role: 'operator' }) }
      if (url === '/api/v1/admin/users') return { ok: true, json: async () => ({ items: [] }) }
      if (url === '/api/v1/schemes/import') return { ok: true, json: async () => ({ schemeId: manifest.schemeId, manifest }) }
      if (url === `/api/v1/schemes/${manifest.schemeId}/documents/default`) return { ok: true, json: async () => ({ document: { schemeId: manifest.schemeId, ...defaultDocument } }) }
      if (url.endsWith('/flows/all/trigger') && init?.method === 'POST') return { ok: true, json: async () => ({ runId: 'run-all' }), text: async () => '' }
      if (url.startsWith('/api/v1/documents?schemeId=')) return { ok: true, json: async () => ({ items: [], nextCursor: null }) }
      return { ok: false, json: async () => ({}) }
    })
    vi.stubGlobal('fetch', fetcher)
    vi.stubGlobal('WebSocket', MockWebSocket)
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const view = render(<App />)
    await waitFor(() => expect(screen.getByText('操作员')).toBeTruthy())
    const upload = screen.getByLabelText('导入方案文件')
    fireEvent.change(upload, { target: { files: [new File(['{}'], 'sample.improject')] } })
    await waitFor(() => expect(screen.getByText('1 个 Flow')).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: '加载默认页面' }))
    await waitFor(() => expect(screen.getByText('累计检测')).toBeTruthy())

    const table = defaultDocument.a2uiDocument.createSurface.components.find((component) => component.component === 'InspectionTable')!
    fireEvent.pointerDown(document.querySelector(`[data-component-id="${table.id}"]`)!)
    fireEvent.click(screen.getByRole('tab', { name: '属性' }))
    expect(screen.queryByLabelText('组件标题')).toBeNull()

    const socket = MockWebSocket.instances[0]
    expect(socket).toBeDefined()
    act(() => socket!.emit(new Event('open')))
    expect(JSON.parse(socket!.sent[0] ?? '{}')).toMatchObject({ type: 'subscribe', topics: ['engine', 'frames', 'queues', 'statistics', 'communication', 'documents'] })

    // Adding a component + Undo via Ctrl+Z without selection keeps the SAME WebSocket open (decoupled from surfaceId)
    fireEvent.click(screen.getByRole('tab', { name: '视觉组件' }))
    fireEvent.click(screen.getByText('关键指标'))
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true })
    expect(MockWebSocket.instances).toHaveLength(1)
    expect(socket!.closeCalls).toBe(0)

    // Switch to production mode and back keeps the SAME WebSocket open
    fireEvent.click(screen.getByText('进入产线'))
    expect(document.querySelector('[data-component-id] .parameter-panel')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '全局执行' }))
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith('/flows/all/trigger') && init?.method === 'POST')).toBe(true))
    expect(screen.getByRole('button', { name: 'TCP 重试' })).toBeTruthy()
    fireEvent.click(screen.getByText('返回编排'))
    expect(MockWebSocket.instances).toHaveLength(1)

    let updates = 0
    vi.useFakeTimers()
    const timer = window.setInterval(() => {
      updates += 1
      socket!.emit(new MessageEvent('message', {
        data: JSON.stringify({
          type: 'statistics.updated',
          statsEpoch: 1,
          total: updates,
          ok: updates,
          ng: 0,
          rate: 100,
          series: [{ name: '区域数', color: '#40d6c1', points: [{ x: updates, y: 0 }] }],
          rows: [{ id: `run-${updates}`, result: 'OK' }],
        }),
      }))
    }, 100)
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    window.clearInterval(timer)

    expect(updates).toBe(100)
    expect(document.querySelector('.kpi strong')?.textContent).toBe('100')
    fireEvent.click(screen.getByText('进入产线'))
    expect(document.querySelector('.kpi strong')?.textContent).toBe('100')
    fireEvent.click(screen.getByText('返回编排'))
    expect(document.querySelector('.kpi strong')?.textContent).toBe('100')
    fireEvent.click(screen.getByText('关键指标'))
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true })
    expect(document.querySelector('.kpi strong')?.textContent).toBe('100')
    expect(document.querySelectorAll('.vision-grid')).toHaveLength(1)
    expect(screen.queryByRole('alert')).toBeNull()
    expect(consoleError).not.toHaveBeenCalled()
    view.unmount()
    expect(socket!.closeCalls).toBe(1)
  })

  it('resets frames across a repeated same-scheme import and keeps the production sample picker usable', async () => {
    const schemeId = 'scheme-test'
    const triggerId = '00000000-0000-4000-8000-000000000001'
    const manifest = { schemeId, schemeRevision: 1, flows: [{ uuid: '00000000-0000-4000-8000-000000000002', name: 'Test flow', role: 'station' }], nodes: [], triggers: [] }
    const defaultDocument = () => {
      const doc = createDemoDocument()
      const image = doc.a2uiDocument.createSurface.components.find((component) => component.component === 'VisionImageView')!
      const trigger = doc.a2uiDocument.createSurface.components.find((component) => component.component === 'TriggerButton')!
      image.frameSeq = { '@path': '/flows/00000000-0000-4000-8000-000000000002/latest/frameSeq' }
      image.frameId = { '@path': '/flows/00000000-0000-4000-8000-000000000002/latest/frameId' }
      image.imageUrl = { '@path': '/flows/00000000-0000-4000-8000-000000000002/latest/imageUrl' }
      image.width = { '@path': '/flows/00000000-0000-4000-8000-000000000002/latest/width' }
      image.height = { '@path': '/flows/00000000-0000-4000-8000-000000000002/latest/height' }
      image.overlays = { '@path': '/flows/00000000-0000-4000-8000-000000000002/latest/overlays' }
      image.showSource = { '@path': '/flows/00000000-0000-4000-8000-000000000002/latest/source' }
      trigger.flowIds = ['00000000-0000-4000-8000-000000000002']
      trigger.confirm = true
      trigger.action = { event: { name: 'trigger.run', context: { triggerId } } }
      doc.bindingSpec.actions = [{ componentId: trigger.id, actionName: 'trigger.run', confirm: true, scope: { flowIds: ['00000000-0000-4000-8000-000000000002'] } }]
      return { schemeId, ...doc }
    }
    let importCount = 0
    let defaultRequestCount = 0
    const fetcher = vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      void options
      const url = String(input)
      if (url === '/api/v1/session') return { ok: true, json: async () => ({ sessionId: 'sess-operator-2', csrfToken: 'csrf-2', expiresAt: '2099-01-01T00:00:00Z', role: 'operator' }) }
      if (url === '/api/v1/admin/users') return { ok: true, json: async () => ({ items: [] }) }
      if (url === '/api/v1/schemes/import') {
        importCount += 1
        return { ok: true, json: async () => ({ schemeId, manifest }) }
      }
      if (url === `/api/v1/schemes/${schemeId}/documents/default`) {
        defaultRequestCount += 1
        return { ok: true, json: async () => ({ document: defaultDocument() }) }
      }
      if (url.startsWith('/api/v1/documents?schemeId=')) return { ok: true, json: async () => ({ items: [], nextCursor: null }) }
      if (url.startsWith('/api/v1/frames/')) return new Response(new Blob(['frame'], { type: 'image/jpeg' }), { status: 200 })
      if (url.endsWith(`/triggers/${triggerId}/execute`)) return new Response(null, { status: 202 })
      return { ok: false, json: async () => ({}) }
    })
    vi.stubGlobal('fetch', fetcher)
    vi.stubGlobal('WebSocket', MockWebSocket)
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<App />)
    await waitFor(() => expect(screen.getByText('操作员')).toBeTruthy())
    const upload = screen.getByLabelText('导入方案文件')
    const file = new File(['{}'], 'sample.improject')
    fireEvent.change(upload, { target: { files: [file] } })
    await waitFor(() => expect(importCount).toBe(1))
    const loadDefault = screen.getByRole('button', { name: '加载默认页面' }) as HTMLButtonElement
    await waitFor(() => expect(loadDefault.disabled).toBe(false))
    await act(async () => { fireEvent.click(loadDefault); await Promise.resolve() })
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1))
    // Scheme import creates a default document when the target has no saved document.
    await waitFor(() => expect(defaultRequestCount).toBe(2))
    const firstSocket = MockWebSocket.instances[0]!
    act(() => firstSocket.emit(new Event('open')))
    const frameId = '00000000-0000-4000-8000-000000000099'
    const frameMessage = (frameSeq: number, okNg: boolean) => new MessageEvent('message', { data: JSON.stringify({
      type: 'frame.updated', flowId: '00000000-0000-4000-8000-000000000002', frameId, frameSeq, width: 640, height: 480,
      imageUrl: `/api/v1/frames/${frameId}`, overlays: okNg ? [] : [{ id: 'ng', kind: 'rect', stroke: '#22c55e', geometry: { x: 10, y: 10, w: 20, h: 20 } }],
      regionCount: okNg ? 0 : 1, okNg, source: 'synthetic',
    }) })
    act(() => firstSocket.emit(frameMessage(9, true)))
    await waitFor(() => expect(document.querySelector('.vision-image')?.getAttribute('data-frame-seq')).toBe('9'))
    fireEvent.change(upload, { target: { files: [file] } })
    await waitFor(() => expect(importCount).toBe(2))
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2))
    expect(MockWebSocket.instances[0]?.closeCalls).toBe(1)
    await waitFor(() => expect(document.querySelector('.vision-image')?.getAttribute('data-frame-seq')).toBeNull())
    await waitFor(() => expect(defaultRequestCount).toBe(3))

    fireEvent.click(screen.getByRole('button', { name: '加载默认页面' }))
    await waitFor(() => expect(defaultRequestCount).toBe(4))
    await waitFor(() => expect(document.querySelector('.vision-image')?.getAttribute('data-frame-seq')).toBeNull())
    const socket = MockWebSocket.instances[1]!
    act(() => socket.emit(new Event('open')))
    act(() => socket.emit(frameMessage(1, false)))
    await waitFor(() => expect(document.querySelector('.vision-image')?.getAttribute('data-frame-seq')).toBe('1'))
    expect(document.querySelector('rect')).toBeTruthy()

    fireEvent.click(screen.getByText('进入产线'))
    const samplePicker = document.querySelector('.operator-sample-picker')
    expect(samplePicker).toBeTruthy()
    expect(getComputedStyle(samplePicker!).display).not.toBe('none')
    expect(screen.queryByRole('button', { name: '导入方案' })).toBeNull()
    expect(screen.queryByRole('button', { name: '保存版本' })).toBeNull()
    expect(screen.queryByRole('tab', { name: 'UIAgent' })).toBeNull()
    expect(screen.queryByLabelText('API Key')).toBeNull()
    fireEvent.change(screen.getByRole('combobox', { name: '仿真样本' }), { target: { value: 'ng' } })
    fireEvent.click(screen.getByRole('button', { name: '事件触发 · 焊接面' }))
    await waitFor(() => expect(fetcher.mock.calls.some(([url, options]) => String(url).endsWith(`/triggers/${triggerId}/execute`) && options && typeof options === 'object' && 'body' in options && JSON.parse(String(options.body)).variant === 'ng')).toBe(true))
  })

  it('enforces CSRF+credentials on operator writes, isolates foreign preview frames, and drops stale agent document fetches', async () => {
    const schemeId = 'scheme-r2'
    const flowId = '00000000-0000-4000-8000-000000000002'
    const manifest = { schemeId, schemeRevision: 1, flows: [{ uuid: flowId, name: '焊接面', role: 'station' }], nodes: [], triggers: [] }
    let resolveSession!: (value: unknown) => void
    const sessionPromise = new Promise((resolve) => { resolveSession = resolve })
    let resolveDocFetch!: (value: unknown) => void
    const delayedDocPromise = new Promise((resolve) => { resolveDocFetch = resolve })
    const doc1 = createDemoDocument()
    let docSavedOnce = false
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/session') return sessionPromise
      if (url === '/api/v1/schemes') return { ok: true, json: async () => ({ schemes: [{ schemeId }] }) }
      if (url === `/api/v1/schemes/${schemeId}/manifest`) return { ok: true, json: async () => manifest }
      if (url.startsWith('/api/v1/documents?schemeId=')) {
        return { ok: true, json: async () => ({ items: docSavedOnce ? [{ documentId: 'doc-newer', name: '较新文档', revision: 5 }] : [] }) }
      }
      if (url === '/api/v1/documents/doc-newer') return { ok: true, json: async () => ({ schemeId, name: '较新文档', documentRevision: 5, a2uiDocument: doc1.a2uiDocument, bindingSpec: doc1.bindingSpec }) }
      if (url === '/api/v1/schemes/import') return { ok: true, json: async () => ({ schemeId, manifest }) }
      if (url === '/api/v1/documents') {
        docSavedOnce = true
        return { ok: true, json: async () => ({ revision: 1 }) }
      }
      if (url === '/api/v1/agent/chat') {
        return { ok: true, json: async () => ({ generationId: 'gen-1', conversationId: 'doc-stale', documentRevision: 1, generator: 'rules', validation: { valid: true }, explanation: 'stale reply' }) }
      }
      if (url === '/api/v1/documents/doc-stale') return delayedDocPromise
      if (url === '/api/v1/agent/gateway' && init?.method === 'DELETE') return new Response(null, { status: 204 })
      return { ok: false, json: async () => ({}) }
    })
    vi.stubGlobal('fetch', fetcher)
    vi.stubGlobal('WebSocket', MockWebSocket)

    const view = render(<App />)
    // Business recovery waits for an authenticated operator session.
    expect(MockWebSocket.instances).toHaveLength(0)
    resolveSession({ ok: true, json: async () => ({ sessionId: 'sess-op', csrfToken: 'csrf-op', expiresAt: '2099-01-01T00:00:00Z', role: 'operator' }) })
    await waitFor(() => expect(screen.getByText('1 个 Flow')).toBeTruthy())
    expect((screen.getByRole('button', { name: '保存版本' }) as HTMLButtonElement).disabled).toBe(false)
    expect((screen.getByLabelText('导入方案文件') as HTMLInputElement).disabled).toBe(false)
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1))

    // R2-H7: Foreign preview frame (different previewSessionId) must NOT leak to production DataModel
    const ws = MockWebSocket.instances[0]!
    act(() => ws.emit(new MessageEvent('message', {
      data: JSON.stringify({
        type: 'frame.updated',
        preview: true,
        previewSessionId: 'other-session-id',
        flowId,
        frameId: 'foreign-frame',
        frameSeq: 99,
        runId: 'run-foreign',
      }),
    })))
    expect(document.querySelector('.vision-image')?.getAttribute('data-frame-seq')).not.toBe('99')
    expect(screen.queryByLabelText('试算预览')).toBeNull()

    // Unmount and re-render as admin to verify R2-B1 (CSRF+credentials on import/save + DELETE 204) and R2-M5 (stale chat doc fetch)
    view.unmount()
    MockWebSocket.instances = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/session') return { ok: true, json: async () => ({ sessionId: 'sess-admin', csrfToken: 'csrf-admin', expiresAt: '2099-01-01T00:00:00Z', role: 'operator' }) }
      return fetcher(input, init)
    }))
    render(<App />)
    await waitFor(() => expect(screen.getByText('操作员')).toBeTruthy())
    await waitFor(() => expect((screen.getByRole('button', { name: '保存版本' }) as HTMLButtonElement).disabled).toBe(false))

    // R2-B1: saveDocument sends credentials: 'same-origin' and X-CSRF-Token
    fireEvent.click(screen.getByRole('button', { name: '保存版本' }))
    await waitFor(() => expect(screen.getByText('文档 v1')).toBeTruthy())
    const saveCall = fetcher.mock.calls.find(([url, init]) => String(url) === '/api/v1/documents' && init?.method === 'POST')
    expect(saveCall?.[1]?.credentials).toBe('same-origin')
    expect(new Headers(saveCall?.[1]?.headers).get('X-CSRF-Token')).toBe('csrf-admin')

    // R2-M5: Agent chat triggers GET /documents/doc-stale; if documentRevision changes while awaiting, stale doc & reply are discarded
    fireEvent.click(screen.getByRole('tab', { name: 'UIAgent' }))
    fireEvent.change(screen.getByLabelText('UIAgent 自然语言需求'), { target: { value: '生成新布局' } })
    fireEvent.click(screen.getByRole('button', { name: '发送并生成' }))
    await waitFor(() => expect(fetcher.mock.calls.some(([url]) => String(url) === '/api/v1/documents/doc-stale')).toBe(true))
    // Switch to newer saved document (revision 5) while GET /documents/doc-stale is still pending
    fireEvent.change(screen.getByLabelText('选择已保存文档'), { target: { value: 'doc-newer' } })
    await waitFor(() => expect(screen.getByText('文档 v5')).toBeTruthy())
    const staleDoc = {
      schemeId,
      name: 'stale-doc',
      documentRevision: 99,
      a2uiDocument: doc1.a2uiDocument,
      bindingSpec: doc1.bindingSpec,
    }
    resolveDocFetch({ ok: true, json: async () => staleDoc })
    await act(async () => { await Promise.resolve(); await Promise.resolve() })
    expect(screen.getByText('文档 v5')).toBeTruthy()
    expect(screen.queryByText('文档 v99')).toBeNull()
    expect(screen.queryByText('stale reply')).toBeNull()
  })

  it('drains the 204 response body stream via response.text() when clearing gateway config', async () => {
    const deleteResponse = new Response(null, { status: 204 })
    const textSpy = vi.spyOn(deleteResponse, 'text')
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/session') {
        return { ok: true, json: async () => ({ sessionId: 'sess-admin-r3', csrfToken: 'csrf-admin-r3', username: 'admin', displayName: 'Admin', expiresAt: '2099-01-01T00:00:00Z', role: 'admin' }) }
      }
      if (url === '/api/v1/admin/users') return { ok: true, json: async () => ({ items: [] }) }
      if (url === '/api/v1/agent/gateway/status') return { ok: true, json: async () => ({ configured: true, source: 'memory', baseUrlDisplay: 'https://llm.example', model: 'm' }) }
      if (url === '/api/v1/agent/gateway' && init?.method === 'DELETE') return deleteResponse
      return { ok: false, json: async () => ({}) }
    })
    vi.stubGlobal('fetch', fetcher)
    vi.stubGlobal('WebSocket', MockWebSocket)

    render(<App />)
    await waitFor(() => expect(screen.getByRole('button', { name: '大模型配置' })).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: '大模型配置' }))
    await waitFor(() => expect(screen.getByText('大模型网关')).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: '清除并回退规则' }))
    await waitFor(() => expect(screen.getByText(/已清除热配置/)).toBeTruthy())
    expect(textSpy).toHaveBeenCalledTimes(1)
  })

  it('uses imported revisions, syncs welcome and snapshot revisions, and recovers from a parameter 409', async () => {
    const schemeId = 'scheme-revision-test'
    const nodeId = '00000000-0000-4000-8000-000000000081'
    const flowId = '00000000-0000-4000-8000-000000000082'
    const documentId = '00000000-0000-4000-8000-000000000083'
    const importedManifest = {
      schemeId, schemeRevision: 8, parameterRevision: 9, statsEpoch: 2,
      flows: [{ uuid: flowId, name: 'Revision flow', role: 'station' }],
      nodes: [{ uuid: nodeId, flowId, name: 'Revision node', parameters: [{ key: 'threshold', label: 'Threshold', type: 'integer', current: 10, writable: true, previewable: true }] }],
      triggers: [],
    }
    const doc = createDemoDocument()
    doc.bindingSpec.documentId = documentId
    const savedDocument = { ...doc, schemeId, documentId, name: 'Revision document', documentRevision: 4 }
    const refreshedManifest = { ...importedManifest, schemeRevision: 12, parameterRevision: 14 }
    const parameterBodies: Record<string, unknown>[] = []
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/session') return { ok: true, json: async () => ({ sessionId: 'sess-revision', csrfToken: 'csrf-revision', username: 'operator', displayName: 'Operator', expiresAt: '2099-01-01T00:00:00Z', role: 'operator' }) }
      if (url === '/api/v1/schemes') return { ok: true, json: async () => ({ schemes: [] }) }
      if (url === '/api/v1/schemes/import') return { ok: true, json: async () => ({ schemeId, manifest: importedManifest }) }
      if (url === `/api/v1/schemes/${schemeId}/manifest`) return { ok: true, json: async () => refreshedManifest }
      if (url === `/api/v1/documents?schemeId=${schemeId}`) return { ok: true, json: async () => ({ items: [{ documentId, name: 'Revision document', revision: 4 }] }) }
      if (url === `/api/v1/documents/${documentId}` && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>
        expect(body.expectedSchemeRevision).toBe(8)
        return { ok: true, json: async () => ({ revision: 5 }) }
      }
      if (url === `/api/v1/documents/${documentId}`) return { ok: true, json: async () => savedDocument }
      if (url === `/api/v1/schemes/${schemeId}/parameters` && init?.method === 'PATCH') {
        parameterBodies.push(JSON.parse(String(init.body)) as Record<string, unknown>)
        if (parameterBodies.length === 1) return { ok: false, status: 409, json: async () => ({ error: { message: 'conflict' } }) }
        return { ok: true, status: 200, json: async () => ({ parameterRevision: 15, accepted: [{ value: 12 }] }) }
      }
      return { ok: false, status: 404, json: async () => ({}) }
    })
    vi.stubGlobal('fetch', fetcher)
    vi.stubGlobal('WebSocket', MockWebSocket)

    render(<App />)
    await waitFor(() => expect(screen.getByText('操作员')).toBeTruthy())
    fireEvent.change(screen.getByLabelText('导入方案文件'), { target: { files: [new File(['{}'], 'revision.improject')] } })
    await waitFor(() => expect(screen.getByText('Revision flow')).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: '保存版本' }))
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url) === `/api/v1/documents/${documentId}` && init?.method === 'PUT')).toBe(true))

    const socket = MockWebSocket.instances[0]!
    act(() => {
      socket.emit(new Event('open'))
      socket.emit(new MessageEvent('message', { data: JSON.stringify({ type: 'welcome', schemeRevision: 10, parameterRevision: 12, statsEpoch: 3 }) }))
      socket.emit(new MessageEvent('message', { data: JSON.stringify({ type: 'snapshot', schemeRevision: 11, parameterRevision: 13, statsEpoch: 4 }) }))
    })
    fireEvent.click(screen.getByRole('tab', { name: '在线调参' }))
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Revision node Threshold' }), { target: { value: '12' } })
    fireEvent.click(screen.getByRole('button', { name: '下发' }))
    await waitFor(() => expect(parameterBodies).toHaveLength(2))
    expect(parameterBodies[0]).toMatchObject({ expectedSchemeRevision: 11, expectedParameterRevision: 13 })
    expect(parameterBodies[1]).toMatchObject({ expectedSchemeRevision: 12, expectedParameterRevision: 14 })
  })
})
