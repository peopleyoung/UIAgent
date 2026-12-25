import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { createProcessor, RenderSurface, VISION_CATALOG_ID, BASIC_CATALOG_ID, validateCatalogComponent, STRICT_VALIDATION } from './catalog'
import { extractRefFields } from '@a2ui/web_core'
import { AtomicFrameBuffer, type FrameCandidate } from '../catalog/vision/frame-buffer'
import { componentSchemas } from '../catalog/vision/schemas'
import { afterEach, describe, expect, it, vi } from 'vitest'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('A2UI v1.0 dual Catalog and surface lifecycle', () => {
  it('registers both Catalogs with nested GridLayout child refs and STRICT_VALIDATION', () => {
    const processor = createProcessor(async () => undefined, { validationConfig: STRICT_VALIDATION })
    expect(extractRefFields(componentSchemas.GridLayout as unknown as import('zod').ZodTypeAny).get('items')).toEqual({
      kind: 'nested',
      keys: new Set(['componentId']),
    })
    expect(processor.catalogs.map((catalog) => catalog.id)).toEqual([VISION_CATALOG_ID, BASIC_CATALOG_ID])
    expect(validateCatalogComponent({ id: 'button', component: 'Text', text: 'ready', '@catalogId': BASIC_CATALOG_ID })).toBe(true)
    expect(validateCatalogComponent({ id: 'button', component: 'Text', text: 'ready' })).toBe(false)
    expect(validateCatalogComponent({ id: 'button', component: 'Text', text: 'ready', '@catalogId': 'https://evil.test/catalog.json' })).toBe(false)
    processor.dispose()
  })

  it('processes standard createSurface, updateComponents, updateDataModel and deleteSurface with zero orphans under STRICT_VALIDATION', () => {
    const dispatched: string[] = []
    const errors: unknown[] = []
    const processor = createProcessor(async (action) => {
      dispatched.push(`${action.surfaceId}:${action.componentId}:${action.name}`)
      if (action.name === 'param.propose') throw new Error('M3 only')
    }, { onActionError: (err) => errors.push(err), validationConfig: STRICT_VALIDATION })
    const surfaceId = '00000000-0000-4000-8000-000000000001'
    processor.processMessages({
      version: '1.0',
      createSurface: {
        surfaceId,
        catalogId: VISION_CATALOG_ID,
        components: [
          {
            id: 'root',
            component: 'GridLayout',
            columns: 12,
            rows: 8,
            gap: 12,
            items: [
              { componentId: 'metric', x: 0, y: 0, w: 3, h: 1 },
              { componentId: 'lamp', x: 3, y: 0, w: 2, h: 1 },
              { componentId: 'chart', x: 5, y: 0, w: 4, h: 2 },
              { componentId: 'comm', x: 0, y: 1, w: 4, h: 1 },
              { componentId: 'panel', x: 0, y: 2, w: 4, h: 2 },
            ],
          },
          { id: 'metric', component: 'KpiMetricTile', label: '总数', value: { '@path': '/stats/total' }, unit: '件', precision: 0, tone: 'neutral', trend: 2.5, updatedAt: '12:00:00' },
          { id: 'lamp', component: 'OkNgLamp', value: true, okColor: '#11aa55', ngColor: '#cc2233', size: 'lg' },
          { id: 'chart', component: 'TrendChart', title: '趋势', series: [{ name: 's1', color: '#40d6c1', points: [{ x: 1, y: 2 }, { x: 2, y: 4 }] }], xLabel: '批次', yLabel: '区域数', yMin: 0, yMax: 10 },
          { id: 'comm', component: 'CommStatusBadge', status: 'connected', deviceName: 'TCP', lastEventAt: '12:00:01' },
          { id: 'panel', component: 'ParamControlPanel', title: '参数', parameters: [{ bindingId: '00000000-0000-4000-8000-000000000002', flowId: '00000000-0000-4000-8000-000000000003', nodeId: '00000000-0000-4000-8000-000000000004', key: 'threshold', label: '阈值', type: 'integer', value: 128, readOnly: false }], onPropose: { event: { name: 'param.propose' } }, onReset: { event: { name: 'param.reset' } } },
        ],
        dataModel: { stats: { total: 42 } },
      },
    })
    const surface = processor.getSurface(surfaceId)
    expect(surface).toBeDefined()
    const view = render(<RenderSurface surface={surface!} selected="metric" onSelect={() => undefined} onMove={() => undefined} onResize={() => undefined} editable />)
    expect(screen.getByText('总数')).toBeTruthy()
    expect(screen.getByText('42')).toBeTruthy()
    expect(screen.getByText('12:00:00')).toBeTruthy()
    expect(screen.getByText('批次')).toBeTruthy()
    expect(screen.getByText('区域数')).toBeTruthy()
    expect(screen.getByText(/12:00:01/)).toBeTruthy()
    expect(document.querySelector('.ok-lamp.size-lg')?.getAttribute('style')).toContain('rgb(17, 170, 85)')
    expect(document.querySelector('[data-component-id="panel"]')).toBeTruthy()

    // Action dispatch runs through MessageProcessor without unhandled rejection
    fireEvent.click(screen.getByText('应用参数'))
    expect(dispatched).toContain(`${surfaceId}:panel:param.propose`)

    act(() => {
      processor.processMessages({ version: '1.0', updateComponents: { surfaceId, components: [{ id: 'metric', component: 'KpiMetricTile', label: '合计', value: { '@path': '/stats/total' }, unit: '件', precision: 0, tone: 'good' }] } })
      processor.processMessages({ version: '1.0', updateDataModel: { surfaceId, path: '/stats/total', value: 88 } })
    })
    expect(screen.getByText('合计')).toBeTruthy()
    expect(screen.getByText('88')).toBeTruthy()

    // Production mode hides ParamControlPanel grid-cell shell completely
    view.rerender(<RenderSurface surface={surface!} selected={undefined} onSelect={() => undefined} onMove={() => undefined} onResize={() => undefined} editable={false} />)
    expect(document.querySelector('[data-component-id="panel"]')).toBeNull()

    act(() => processor.processMessages({ version: '1.0', deleteSurface: { surfaceId } }))
    expect(processor.getSurface(surfaceId)).toBeUndefined()
    view.unmount()
    processor.dispose()
  })

  it('renders VisionImageView via Blob URL with SVG preserveAspectRatio, opacity and frame meta', async () => {
    const createObjectURL = vi.fn(() => 'blob:mock-frame-1')
    const revokeObjectURL = vi.fn()
    vi.stubGlobal('URL', { ...URL, createObjectURL, revokeObjectURL })
    const frameFetch = vi.fn().mockResolvedValue(new Response(new Blob(['img'], { type: 'image/jpeg' }), { status: 200 }))
    vi.stubGlobal('fetch', frameFetch)

    const processor = createProcessor(async () => undefined, { validationConfig: STRICT_VALIDATION })
    const surfaceId = '00000000-0000-4000-8000-000000000010'
    processor.processMessages({
      version: '1.0',
      createSurface: {
        surfaceId,
        catalogId: VISION_CATALOG_ID,
        components: [
          { id: 'root', component: 'GridLayout', columns: 12, rows: 8, gap: 12, items: [{ componentId: 'cam', x: 0, y: 0, w: 4, h: 3 }] },
          {
            id: 'cam',
            component: 'VisionImageView',
            frameSeq: 3,
            frameId: '00000000-0000-4000-8000-000000000099',
            imageUrl: '/api/v1/frames/00000000-0000-4000-8000-000000000099',
            width: 640,
            height: 480,
            fit: 'cover',
            showSource: 'synthetic',
            showFrameMeta: true,
            overlays: [{ id: 'r1', kind: 'rect', stroke: '#22c55e', opacity: 0.6, lineWidth: 2, geometry: { x: 10, y: 20, w: 30, h: 40 } }],
          },
        ],
        dataModel: {},
      },
    })
    const surface = processor.getSurface(surfaceId)!
    const view = render(<RenderSurface surface={surface} selected={undefined} onSelect={() => undefined} onMove={() => undefined} onResize={() => undefined} editable />)
    await waitFor(() => expect(document.querySelector('img')?.getAttribute('src')).toBe('blob:mock-frame-1'))
    expect(frameFetch).toHaveBeenCalledWith(
      '/api/v1/frames/00000000-0000-4000-8000-000000000099',
      expect.objectContaining({ credentials: 'same-origin' }),
    )
    expect(document.querySelector('img')?.getAttribute('draggable')).toBe('false')
    expect(document.querySelector('svg[aria-label="检测叠加层"]')?.getAttribute('preserveAspectRatio')).toBe('xMidYMid slice')
    expect(document.querySelector('rect')?.getAttribute('opacity')).toBe('0.6')
    expect(document.querySelector('rect')?.getAttribute('vector-effect')).toBe('non-scaling-stroke')
    expect(document.querySelector('rect')?.getAttribute('stroke-width')).toBe('2')
    expect(screen.getByText('#3 · 640×480')).toBeTruthy()
    view.unmount()
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock-frame-1')
    processor.dispose()
  })

  it('prevents NaN drafts on cleared numeric input, forwards drafts on preview, and respects designAuthorized', () => {
    const actions: { name: string; context: Record<string, unknown> }[] = []
    const processor = createProcessor(async (action) => {
      actions.push({ name: action.name, context: action.context })
    }, { validationConfig: STRICT_VALIDATION })
    const surfaceId = '00000000-0000-4000-8000-000000000011'
    const bindingId = '00000000-0000-4000-8000-000000000022'
    processor.processMessages({
      version: '1.0',
      createSurface: {
        surfaceId,
        catalogId: VISION_CATALOG_ID,
        components: [
          { id: 'root', component: 'GridLayout', columns: 12, rows: 8, gap: 12, items: [{ componentId: 'panel', x: 0, y: 0, w: 4, h: 2 }] },
          {
            id: 'panel',
            component: 'ParamControlPanel',
            title: '参数',
            previewEnabled: true,
            parameters: [{ bindingId, flowId: '00000000-0000-4000-8000-000000000023', nodeId: '00000000-0000-4000-8000-000000000024', key: 'threshold', label: '阈值', type: 'integer', value: 128, readOnly: false }],
            onPropose: { event: { name: 'param.propose' } },
            onReset: { event: { name: 'param.reset' } },
          },
        ],
        dataModel: {},
      },
    })
    const surface = processor.getSurface(surfaceId)!
    const view = render(<RenderSurface surface={surface} selected={undefined} onSelect={() => undefined} onMove={() => undefined} onResize={() => undefined} editable designAuthorized />)

    const input = screen.getByLabelText('阈值') as HTMLInputElement
    const applyBtn = screen.getByRole('button', { name: '应用参数' }) as HTMLButtonElement
    // Clearing numeric input displays empty string and disables apply button without producing NaN
    fireEvent.change(input, { target: { value: '' } })
    expect(input.value).toBe('')
    expect(applyBtn.disabled).toBe(true)

    // Typing a valid integer re-enables apply and forwards edited value on preview click
    fireEvent.change(input, { target: { value: '165' } })
    expect(applyBtn.disabled).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: '试算预览' }))
    expect(actions.at(-1)).toEqual({ name: 'param.preview', context: { drafts: { [bindingId]: 165 } } })

    // designAuthorized=false disables all parameter write buttons
    view.rerender(<RenderSurface surface={surface} selected={undefined} onSelect={() => undefined} onMove={() => undefined} onResize={() => undefined} editable designAuthorized={false} />)
    expect((screen.getByRole('button', { name: '应用参数' }) as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByRole('button', { name: '试算预览' }) as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByRole('button', { name: '重置参数' }) as HTMLButtonElement).disabled).toBe(true)
    view.unmount()
    processor.dispose()
  })
})

describe('VisionImageView atomic frame sequencing', () => {
  it('aborts older decoding and commits matching image plus latest overlays atomically', async () => {
    const committed: FrameCandidate[] = []
    const buffer = new AtomicFrameBuffer((frame) => committed.push(frame))
    const requests = new Map<string, { resolve: () => void; signal: AbortSignal }>()
    const decode = (url: string, signal: AbortSignal) => new Promise<void>((resolve) => { requests.set(url, { resolve, signal }) })
    const candidate = (frameSeq: number, frameId: string, overlays: unknown[]): FrameCandidate => ({ frameSeq, frameId, imageUrl: `/api/v1/frames/${frameId}`, overlays, width: 640, height: 480, source: 'synthetic' })
    buffer.submit(candidate(1, 'frame-one', [{ id: 'old' }]), decode)
    buffer.submit(candidate(2, 'frame-two', [{ id: 'first-overlay' }]), decode)
    expect(requests.get('/api/v1/frames/frame-one')?.signal.aborted).toBe(true)
    requests.get('/api/v1/frames/frame-one')?.resolve()
    requests.get('/api/v1/frames/frame-two')?.resolve()
    await Promise.resolve(); await Promise.resolve()
    expect(committed).toHaveLength(1)
    expect(committed[0]?.frameId).toBe('frame-two')
    buffer.submit(candidate(2, 'different-id-same-seq', []), decode)
    expect(requests.has('/api/v1/frames/different-id-same-seq')).toBe(false)
    buffer.submit(candidate(2, 'frame-two', [{ id: 'matching-overlay' }]), decode)
    expect(committed[1]?.overlays).toEqual([{ id: 'matching-overlay' }])
    buffer.dispose()
  })
})
