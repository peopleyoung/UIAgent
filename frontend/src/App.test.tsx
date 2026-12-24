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
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/v1/schemes') return { ok: true, json: async () => ({ schemes: [] }) }
      if (url === '/api/v1/schemes/import') return { ok: true, json: async () => ({ schemeId: manifest.schemeId, manifest }) }
      if (url === `/api/v1/schemes/${manifest.schemeId}/documents/default`) return { ok: true, json: async () => ({ document: { schemeId: manifest.schemeId, ...defaultDocument } }) }
      if (url.startsWith('/api/v1/documents?schemeId=')) return { ok: true, json: async () => ({ items: [], nextCursor: null }) }
      return { ok: false, json: async () => ({}) }
    }))
    vi.stubGlobal('WebSocket', MockWebSocket)
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const view = render(<App />)
    const upload = screen.getByLabelText('导入方案')
    fireEvent.change(upload, { target: { files: [new File(['{}'], 'sample.improject')] } })
    await waitFor(() => expect(screen.getByText('1 个 Flow 已载入')).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: '加载默认页面' }))
    await waitFor(() => expect(screen.getByText('累计检测')).toBeTruthy())

    const socket = MockWebSocket.instances[0]
    expect(socket).toBeDefined()
    act(() => socket!.emit(new Event('open')))
    expect(JSON.parse(socket!.sent[0] ?? '{}')).toMatchObject({ type: 'subscribe', topics: ['engine', 'frames', 'queues', 'statistics', 'communication', 'documents'] })

    // Adding a component + Undo via Ctrl+Z without selection keeps the SAME WebSocket open (decoupled from surfaceId)
    fireEvent.click(screen.getByText('关键指标'))
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true })
    expect(MockWebSocket.instances).toHaveLength(1)
    expect(socket!.closeCalls).toBe(0)

    // Switch to production mode and back keeps the SAME WebSocket open
    fireEvent.click(screen.getByText('进入产线模式'))
    expect(document.querySelector('[data-component-id] .parameter-panel')).toBeNull()
    fireEvent.click(screen.getByText('返回设计模式'))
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
    fireEvent.click(screen.getByText('进入产线模式'))
    expect(document.querySelector('.kpi strong')?.textContent).toBe('100')
    fireEvent.click(screen.getByText('返回设计模式'))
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
      if (url === '/api/v1/schemes') return { ok: true, json: async () => ({ schemes: [] }) }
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
    const upload = screen.getByLabelText('导入方案')
    const file = new File(['{}'], 'sample.improject')
    fireEvent.change(upload, { target: { files: [file] } })
    await waitFor(() => expect(importCount).toBe(1))
    const loadDefault = screen.getByRole('button', { name: '加载默认页面' }) as HTMLButtonElement
    await waitFor(() => expect(loadDefault.disabled).toBe(false))
    await act(async () => { fireEvent.click(loadDefault); await Promise.resolve() })
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1))
    await waitFor(() => expect(defaultRequestCount).toBe(1))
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

    fireEvent.click(screen.getByRole('button', { name: '加载默认页面' }))
    await waitFor(() => expect(defaultRequestCount).toBe(2))
    await waitFor(() => expect(document.querySelector('.vision-image')?.getAttribute('data-frame-seq')).toBeNull())
    const socket = MockWebSocket.instances[1]!
    act(() => socket.emit(new Event('open')))
    act(() => socket.emit(frameMessage(1, false)))
    await waitFor(() => expect(document.querySelector('.vision-image')?.getAttribute('data-frame-seq')).toBe('1'))
    expect(document.querySelector('rect')).toBeTruthy()

    fireEvent.click(screen.getByText('进入产线模式'))
    const samplePicker = document.querySelector('.sample-picker')
    expect(samplePicker).toBeTruthy()
    expect(getComputedStyle(samplePicker!).display).not.toBe('none')
    fireEvent.change(screen.getByRole('combobox', { name: '仿真样本' }), { target: { value: 'ng' } })
    fireEvent.click(screen.getByRole('button', { name: '事件触发 · 焊接面' }))
    await waitFor(() => expect(fetcher.mock.calls.some(([url, options]) => String(url).endsWith(`/triggers/${triggerId}/execute`) && options && typeof options === 'object' && 'body' in options && JSON.parse(String(options.body)).variant === 'ng')).toBe(true))
  })
})
