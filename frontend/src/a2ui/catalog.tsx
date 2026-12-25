import React, { useEffect, useMemo, useRef, useState } from 'react'
import { A2uiSurface, createComponentImplementation, useA2uiSurface, type ReactA2uiComponentProps, type ReactCatalogComponent } from '@a2ui/react'
import { basicCatalog as publishedBasicCatalog } from '@a2ui/web_core/catalogs/basic/v1'
import { Catalog, MessageProcessor, STRICT_VALIDATION, type ComponentApi, type SurfaceModel, type ValidationConfig } from '@a2ui/web_core'
import { z } from 'zod'
import { componentSchemas, hexColor, type VisionComponentName } from '../catalog/vision/schemas'
import { AtomicFrameBuffer, type FrameCandidate } from '../catalog/vision/frame-buffer'

export const VISION_CATALOG_ID = 'https://indusmind.local/a2ui/catalogs/vision/v1/catalog.json'
export const BASIC_CATALOG_ID = 'https://a2ui.org/catalogs/basic/v1/catalog.json'
export type JsonRecord = Record<string, unknown>
export type UiAction = (action: { surfaceId: string; componentId: string; name: string; context: JsonRecord }) => Promise<void>
export type UiActionError = (error: unknown) => void

const text = (value: unknown, fallback = ''): string => typeof value === 'string' ? value : fallback
const numeric = (value: unknown, fallback = 0): number => typeof value === 'number' && Number.isFinite(value) ? value : fallback
const safeHex = (value: unknown, fallback: string): string => typeof value === 'string' && hexColor.safeParse(value).success ? value : fallback

const selectionContext = React.createContext<{
  selected: string | undefined
  onSelect: (id: string) => void
  onMove: (id: string, dx: number, dy: number) => void
  onResize: (id: string, dw: number, dh: number) => void
  onActionError?: UiActionError
  editable: boolean
  designAuthorized: boolean
}>({
  selected: undefined,
  onSelect: () => undefined,
  onMove: () => undefined,
  onResize: () => undefined,
  editable: false,
  designAuthorized: true,
})

const dispatch = async (
  surface: SurfaceModel | undefined,
  componentId: string,
  name: string,
  context: JsonRecord,
  onActionError?: UiActionError,
) => {
  if (!surface) return
  try {
    await surface.dispatchAction({ name, context, timestamp: new Date().toISOString() }, componentId)
  } catch (error) {
    onActionError?.(error)
  }
}

async function fetchFrameBlobUrl(url: string, signal: AbortSignal): Promise<string> {
  const response = await fetch(url, {
    signal,
    credentials: 'same-origin',
    headers: { Accept: 'image/webp,image/jpeg,*/*' },
  })
  if (response.status === 410) {
    throw new Error('FRAME_EVICTED')
  }
  if (!response.ok) {
    throw new Error(`FRAME_HTTP_${response.status}`)
  }
  const blob = await response.blob()
  if (signal.aborted) {
    throw new DOMException('Frame request aborted', 'AbortError')
  }
  if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
    return URL.createObjectURL(blob)
  }
  return url
}

function useAtomicFrame(frameSeq: unknown, frameId: unknown, imageUrl: unknown, overlays: unknown, width: unknown, height: unknown, source: string) {
  const seq = numeric(frameSeq)
  const id = text(frameId)
  const [presented, setPresented] = useState<{ seq: number; id: string; url: string; overlays: unknown[]; width: number; height: number; source: string } | undefined>()
  const [frameNotice, setFrameNotice] = useState('')
  const buffer = useMemo(() => new AtomicFrameBuffer(
    (candidate) => {
      setFrameNotice('')
      setPresented({
        seq: candidate.frameSeq,
        id: candidate.frameId,
        url: candidate.displayUrl ?? candidate.imageUrl,
        overlays: candidate.overlays,
        width: candidate.width,
        height: candidate.height,
        source: candidate.source,
      })
    },
    (error) => {
      const msg = error instanceof Error ? error.message : ''
      setFrameNotice(msg === 'FRAME_EVICTED' ? '帧已回收，等待下一帧' : '图像帧暂不可用')
    },
  ), [])

  useEffect(() => {
    const url = text(imageUrl)
    if (!url.startsWith('/api/v1/frames/')) return
    const candidate: FrameCandidate = {
      frameSeq: seq,
      frameId: id,
      imageUrl: url,
      overlays: Array.isArray(overlays) ? overlays : [],
      width: numeric(width),
      height: numeric(height),
      source: source || 'synthetic',
    }
    buffer.submit(candidate, fetchFrameBlobUrl)
  }, [buffer, seq, id, imageUrl, overlays, width, height, source])

  useEffect(() => () => buffer.dispose(), [buffer])
  return { frame: presented, notice: frameNotice }
}

function VisionView({ props, context }: ReactA2uiComponentProps<JsonRecord>) {
  const id = context.componentModel.id
  const { frameSeq, frameId, imageUrl, width, height, overlays, fit, showSource, showFrameMeta, alt } = props
  const { frame, notice } = useAtomicFrame(frameSeq, frameId, imageUrl, overlays, width, height, text(showSource, 'synthetic'))
  if (!frame) {
    return (
      <section className="vision-image empty">
        <span>{text(alt, '等待图像')}</span>
        <small>{notice || '暂无已提交帧'}</small>
      </section>
    )
  }
  const fitMode = fit === 'cover' || fit === 'pixel' ? fit : 'contain'
  const svgAspect = fitMode === 'cover' ? 'xMidYMid slice' : 'xMidYMid meet'
  const isPixel = fitMode === 'pixel'
  const pixelStyle: React.CSSProperties | undefined = isPixel && frame.width > 0 && frame.height > 0
    ? { width: frame.width, height: frame.height, inset: 'auto' }
    : undefined

  return (
    <section className={`vision-image fit-${fitMode}`} data-frame-id={frame.id} data-frame-seq={frame.seq}>
      <img
        src={frame.url}
        alt={text(alt, '工业视觉检测')}
        draggable={false}
        onDragStart={(event) => event.preventDefault()}
        style={isPixel ? { objectFit: 'none', ...pixelStyle } : { objectFit: fitMode }}
      />
      <svg
        viewBox={`0 0 ${frame.width || 1} ${frame.height || 1}`}
        preserveAspectRatio={svgAspect}
        style={pixelStyle}
        aria-label="检测叠加层"
      >
        {frame.overlays.map((entry, index) => {
          if (typeof entry !== 'object' || entry === null) return null
          const shape = entry as JsonRecord
          const geometry = shape.geometry as JsonRecord | undefined
          if (!geometry) return null
          const stroke = safeHex(shape.stroke, '#35d7c5')
          const fill = shape.fill !== undefined ? safeHex(shape.fill, 'transparent') : 'none'
          const opacity = Math.min(1, Math.max(0, numeric(shape.opacity, 1)))
          const lineWidth = Math.min(16, Math.max(2, numeric(shape.lineWidth, 2)))
          const key = text(shape.id, String(index))
          if (shape.kind === 'rect') {
            return <rect key={key} x={numeric(geometry.x)} y={numeric(geometry.y)} width={numeric(geometry.w)} height={numeric(geometry.h)} fill={fill} stroke={stroke} strokeWidth={lineWidth} vectorEffect="non-scaling-stroke" opacity={opacity} />
          }
          if (shape.kind === 'circle') {
            return <circle key={key} cx={numeric(geometry.cx)} cy={numeric(geometry.cy)} r={numeric(geometry.r)} fill={fill} stroke={stroke} strokeWidth={lineWidth} vectorEffect="non-scaling-stroke" opacity={opacity} />
          }
          if (shape.kind === 'ellipse') {
            return <ellipse key={key} cx={numeric(geometry.cx)} cy={numeric(geometry.cy)} rx={numeric(geometry.rx)} ry={numeric(geometry.ry)} transform={`rotate(${numeric(geometry.angleDeg)} ${numeric(geometry.cx)} ${numeric(geometry.cy)})`} fill={fill} stroke={stroke} strokeWidth={lineWidth} vectorEffect="non-scaling-stroke" opacity={opacity} />
          }
          if (shape.kind === 'point') {
            return <circle key={key} cx={numeric(geometry.x)} cy={numeric(geometry.y)} r={Math.max(4, lineWidth * 1.5)} fill={stroke} opacity={opacity} />
          }
          if (shape.kind === 'polygon' || shape.kind === 'polyline') {
            const points = Array.isArray(geometry.points)
              ? geometry.points.map((point) => `${numeric((point as JsonRecord).x)},${numeric((point as JsonRecord).y)}`).join(' ')
              : ''
            return shape.kind === 'polygon'
              ? <polygon key={key} points={points} fill={shape.fill !== undefined ? fill : 'transparent'} stroke={stroke} strokeWidth={lineWidth} vectorEffect="non-scaling-stroke" opacity={opacity} />
              : <polyline key={key} points={points} fill="none" stroke={stroke} strokeWidth={lineWidth} vectorEffect="non-scaling-stroke" opacity={opacity} />
          }
          if (shape.kind === 'text') {
            return <text key={key} x={numeric(geometry.x)} y={numeric(geometry.y)} fill={stroke} opacity={opacity}>{text(shape.text)}</text>
          }
          return null
        })}
      </svg>
      <span className="source-stamp">{frame.source === 'synthetic' ? '合成样本' : frame.source}</span>
      {showFrameMeta !== false ? (
        <span className="frame-meta">#{frame.seq} · {frame.width}×{frame.height}{notice ? ` · ${notice}` : ''}</span>
      ) : null}
      {id ? <span className="sr-only">{id}</span> : null}
    </section>
  )
}

function GridView({ props, buildChild, context }: ReactA2uiComponentProps<JsonRecord>) {
  const surface = useA2uiSurface()
  const { selected, onSelect, onMove, onResize, editable } = React.useContext(selectionContext)
  const gridRef = useRef<HTMLDivElement | null>(null)
  const columns = Math.max(1, numeric(props.columns, 12))
  const rows = Math.max(1, numeric(props.rows, 8))
  const gap = Math.max(0, numeric(props.gap, 12))
  const resolvedItems = Array.isArray(props.items)
    ? props.items.filter((entry): entry is JsonRecord => typeof entry === 'object' && entry !== null && typeof (entry as JsonRecord).componentId === 'string')
    : []
  const rawItems = Array.isArray(context.componentModel.properties.items)
    ? (context.componentModel.properties.items as JsonRecord[])
    : []

  return (
    <div
      ref={gridRef}
      className="vision-grid"
      style={{
        gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
        gridTemplateRows: `repeat(${rows}, minmax(70px, 1fr))`,
        gap,
      }}
    >
      {resolvedItems.map((item, idx) => {
        const childToken = String(item.componentId)
        const rawItem = rawItems[idx]
        const componentId = typeof rawItem?.componentId === 'string' ? rawItem.componentId : childToken
        const childModel = surface?.componentsModel.get(componentId)
        if (!editable && childModel?.type === 'ParamControlPanel') {
          return null
        }
        const handlePointer = (event: React.PointerEvent<HTMLElement>, resize: boolean) => {
          const targetEl = event.target as HTMLElement | null
          if (!resize && targetEl?.closest('button, input, select, textarea, a')) {
            onSelect(componentId)
            return
          }
          event.stopPropagation()
          onSelect(componentId)
          if (!editable || event.button !== 0) return
          event.preventDefault()
          const captureEl = event.currentTarget
          const pointerId = event.pointerId
          try { captureEl.setPointerCapture?.(pointerId) } catch { /* jsdom fallback */ }
          const rect = gridRef.current?.getBoundingClientRect()
          const cellW = rect && rect.width > 0 ? Math.max(8, (rect.width - gap * (columns - 1)) / columns + gap) : 64
          const cellH = rect && rect.height > 0 ? Math.max(8, (rect.height - gap * (rows - 1)) / rows + gap) : 64
          const startX = event.clientX
          const startY = event.clientY
          let appliedX = 0
          let appliedY = 0
          const update = (move: PointerEvent) => {
            const rawDx = move.clientX - startX
            const rawDy = move.clientY - startY
            const snappedDx = Math.trunc(rawDx / 8) * 8
            const snappedDy = Math.trunc(rawDy / 8) * 8
            const stepX = Math.round(snappedDx / cellW)
            const stepY = Math.round(snappedDy / cellH)
            const dx = stepX - appliedX
            const dy = stepY - appliedY
            if (dx || dy) {
              if (resize) onResize(componentId, dx, dy)
              else onMove(componentId, dx, dy)
              appliedX = stepX
              appliedY = stepY
            }
          }
          const stop = () => {
            window.removeEventListener('pointermove', update)
            window.removeEventListener('pointerup', stop)
            window.removeEventListener('pointercancel', stop)
            try { captureEl.releasePointerCapture?.(pointerId) } catch { /* ignore */ }
          }
          window.addEventListener('pointermove', update)
          window.addEventListener('pointerup', stop)
          window.addEventListener('pointercancel', stop)
        }
        return (
          <div
            key={componentId}
            data-component-id={componentId}
            onPointerDown={(event) => handlePointer(event, false)}
            className={`grid-cell ${selected === componentId ? 'selected' : ''}`}
            style={{
              gridColumn: `${numeric(item.x) + 1} / span ${numeric(item.w, 1)}`,
              gridRow: `${numeric(item.y) + 1} / span ${numeric(item.h, 1)}`,
            }}
          >
            {buildChild(childToken)}
            {editable && selected === componentId ? (
              <button
                type="button"
                className="resize-grip"
                aria-label="拖动调整组件尺寸"
                onPointerDown={(event) => handlePointer(event, true)}
              />
            ) : null}
          </div>
        )
      })}
    </div>
  )
}

function SimpleView({ props, context }: ReactA2uiComponentProps<JsonRecord>) {
  const surface = useA2uiSurface()
  const { editable, designAuthorized, onActionError } = React.useContext(selectionContext)
  const id = context.componentModel.id
  const name = context.componentModel.type
  const value = props.value
  const parameters = Array.isArray(props.parameters) ? props.parameters as JsonRecord[] : []
  const [drafts, setDrafts] = useState<Record<string, unknown>>({})
  const [rawInputs, setRawInputs] = useState<Record<string, string>>({})
  const parameterSnapshot = JSON.stringify(parameters.map((parameter) => [parameter.bindingId, parameter.value]))
  useEffect(() => {
    setDrafts({})
    setRawInputs({})
  }, [name, parameterSnapshot])

  if (name === 'OkNgLamp') {
    const unknown = props.unknown === true
    const ok = value === true
    const okHex = safeHex(props.okColor, '#22c55e')
    const ngHex = safeHex(props.ngColor, '#ef4444')
    const lampSize = props.size === 'sm' || props.size === 'lg' ? props.size : 'md'
    const activeColor = unknown ? undefined : ok ? okHex : ngHex
    return (
      <div
        className={`ok-lamp size-${lampSize} ${unknown ? 'unknown' : ok ? 'ok' : 'ng'}`}
        role="status"
        style={activeColor ? { color: activeColor } : undefined}
      >
        <i style={activeColor ? { backgroundColor: activeColor, boxShadow: `0 0 12px ${activeColor}88` } : undefined} />
        {unknown ? text(props.unknownLabel, '待检') : ok ? text(props.okLabel, 'OK') : text(props.ngLabel, 'NG')}
      </div>
    )
  }

  if (name === 'KpiMetricTile') {
    const hasTrend = typeof props.trend === 'number' && Number.isFinite(props.trend)
    const trendVal = hasTrend ? (props.trend as number) : 0
    const updatedAt = text(props.updatedAt)
    return (
      <article className={`kpi ${text(props.tone)}`}>
        <small>{text(props.label)}</small>
        <strong>{typeof value === 'number' ? value.toFixed(numeric(props.precision)) : text(value, '—')}</strong>
        <span>{text(props.unit)}</span>
        {hasTrend ? (
          <em className={`kpi-trend ${trendVal >= 0 ? 'up' : 'down'}`}>
            {trendVal >= 0 ? '▲' : '▼'} {Math.abs(trendVal).toFixed(1)}
          </em>
        ) : null}
        {updatedAt ? <time className="kpi-time">{updatedAt}</time> : null}
      </article>
    )
  }

  if (name === 'TrendChart') {
    const series = Array.isArray(props.series) ? props.series as JsonRecord[] : []
    const maxPts = Math.max(1, numeric(props.maxPoints, 120))
    const allPoints = series.slice(0, 4).flatMap((item) => (
      Array.isArray(item.points)
        ? item.points.slice(-maxPts).filter((p): p is JsonRecord => typeof p === 'object' && p !== null && Number.isFinite((p as JsonRecord).x) && Number.isFinite((p as JsonRecord).y))
        : []
    ))
    const allX = allPoints.map((p) => numeric(p.x))
    const allY = allPoints.map((p) => numeric(p.y))
    const minX = allX.length ? Math.min(...allX) : 0
    const maxX = allX.length ? Math.max(...allX, minX + 1) : 1
    const autoMinY = allY.length ? Math.min(...allY, 0) : 0
    const autoMaxY = allY.length ? Math.max(...allY, 1) : 1
    const hasExplicitMin = typeof props.yMin === 'number' && Number.isFinite(props.yMin)
    const hasExplicitMax = typeof props.yMax === 'number' && Number.isFinite(props.yMax)
    const minY = hasExplicitMin ? (props.yMin as number) : autoMinY
    const maxY = hasExplicitMax ? (props.yMax as number) : Math.max(autoMaxY, minY + 1)
    const spanY = maxY > minY ? maxY - minY : 1
    const paths = series.slice(0, 4).map((item, index) => {
      const points = Array.isArray(item.points)
        ? item.points.slice(-maxPts).filter((p): p is JsonRecord => typeof p === 'object' && p !== null && Number.isFinite((p as JsonRecord).x) && Number.isFinite((p as JsonRecord).y))
        : []
      if (!points.length) return null
      const coords = points.map((p) => {
        const px = 12 + ((numeric(p.x) - minX) / (maxX - minX || 1)) * 276
        const clampedY = Math.min(maxY, Math.max(minY, numeric(p.y)))
        const py = 104 - ((clampedY - minY) / spanY) * 92
        return `${px.toFixed(1)},${py.toFixed(1)}`
      }).join(' ')
      return <polyline key={text(item.name, String(index))} points={coords} stroke={safeHex(item.color, '#32d3c1')} fill="none" strokeWidth="2" />
    })
    const xLabel = text(props.xLabel)
    const yLabel = text(props.yLabel)
    return (
      <article className="chart">
        <div className="chart-head">
          <h3>{text(props.title)}</h3>
          {yLabel ? <span className="chart-axis">{yLabel}</span> : null}
        </div>
        <svg viewBox="0 0 300 120" role="img" aria-label={text(props.title)}>{paths}</svg>
        {xLabel ? <div className="chart-foot">{xLabel}</div> : null}
      </article>
    )
  }

  if (name === 'InspectionTable') {
    const columns = Array.isArray(props.columns) ? props.columns as JsonRecord[] : []
    const rows = Array.isArray(props.rows) ? props.rows.slice(0, numeric(props.maxRows, 100)) as JsonRecord[] : []
    return (
      <article className="table-wrap">
        <table>
          <thead>
            <tr>
              {columns.map((col) => (
                <th key={text(col.key)} style={typeof col.width === 'number' ? { width: col.width } : undefined}>
                  {text(col.label)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={text(row[text(props.rowKey)], String(index))}>
                {columns.map((col) => <td key={text(col.key)}>{String(row[text(col.key)] ?? '')}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
        {rows.length === 0 ? <p>{text(props.emptyText, '暂无记录')}</p> : null}
      </article>
    )
  }

  if (name === 'CommStatusBadge') {
    const lastEventAt = text(props.lastEventAt)
    return (
      <div className={`comm-badge ${text(props.status)}`}>
        <i />
        <span>
          {text(props.deviceName)} · {text(props.status)}
          {props.showAddress === true && text(props.address) ? ` · ${text(props.address)}` : ''}
          {numeric(props.pendingCount) > 0 ? ` · ${numeric(props.pendingCount)} 待处理` : ''}
          {lastEventAt ? ` · ${lastEventAt}` : ''}
        </span>
      </div>
    )
  }

  if (name === 'TriggerButton') {
    const act = props.action as JsonRecord | undefined
    const event = act?.event as JsonRecord | undefined
    const eventContext = (event?.context ?? {}) as JsonRecord
    return (
      <button
        type="button"
        className={`trigger ${text(props.variant)}`}
        disabled={props.disabled === true}
        onClick={() => void dispatch(surface, id, 'trigger.run', eventContext, onActionError)}
      >
        {text(props.label, '事件触发')}
      </button>
    )
  }

  if (name === 'ParamControlPanel') {
    if (!editable) return null
    const onReset = props.onReset as JsonRecord | undefined
    const resetEvent = onReset?.event as JsonRecord | undefined
    const resetContext = (resetEvent?.context ?? {}) as JsonRecord
    const buildPreviewDrafts = (): JsonRecord => {
      const out: JsonRecord = {}
      for (const parameter of parameters) {
        const bid = text(parameter.bindingId)
        const currentValue = drafts[bid] !== undefined ? drafts[bid] : parameter.value
        if (!bid || currentValue === undefined) continue
        if (typeof currentValue === 'number' && !Number.isFinite(currentValue)) continue
        out[bid] = currentValue
      }
      return out
    }
    return (
      <article className="parameter-panel">
        <div className="param-head">
          <h3>{text(props.title, '参数')}</h3>
          {onReset ? (
            <button
              type="button"
              className="param-reset"
              disabled={!designAuthorized}
              title={designAuthorized ? undefined : '需要 designer 或 admin 角色'}
              onClick={() => void dispatch(surface, id, 'param.reset', resetContext, onActionError)}
            >
              重置参数
            </button>
          ) : null}
        </div>
        {props.previewEnabled === true ? (
          <button
            type="button"
            className="param-preview"
            disabled={!designAuthorized}
            title={designAuthorized ? undefined : '需要 designer 或 admin 角色'}
            onClick={() => void dispatch(surface, id, 'param.preview', { drafts: buildPreviewDrafts() }, onActionError)}
          >
            试算预览
          </button>
        ) : null}
        {parameters.map((parameter) => {
          const bid = text(parameter.bindingId)
          const isNumeric = parameter.type === 'integer' || parameter.type === 'number'
          const rawValue = rawInputs[bid]
          const hasInvalidNumericDraft = isNumeric && rawValue !== undefined && (rawValue.trim() === '' || drafts[bid] === undefined)
          return (
            <label key={bid}>
              {text(parameter.label)}
              {parameter.readOnly === true ? <output>{String(parameter.value ?? '')}</output> : parameter.enum && Array.isArray(parameter.enum) ? (
                <select
                  aria-label={text(parameter.label)}
                  disabled={!designAuthorized}
                  value={String(drafts[bid] ?? parameter.value ?? '')}
                  onChange={(event) => {
                    const options = parameter.enum as unknown[]
                    const option = options.find((item) => String(item) === event.target.value)
                    setDrafts((current) => ({ ...current, [bid]: option }))
                  }}
                >
                  {(parameter.enum as unknown[]).map((option) => <option key={String(option)} value={String(option)}>{String(option)}</option>)}
                </select>
              ) : parameter.type === 'boolean' ? (
                <input
                  aria-label={text(parameter.label)}
                  type="checkbox"
                  disabled={!designAuthorized}
                  checked={Boolean(drafts[bid] ?? parameter.value)}
                  onChange={(event) => setDrafts((current) => ({ ...current, [bid]: event.target.checked }))}
                />
              ) : (
                <input
                  aria-label={text(parameter.label)}
                  type={isNumeric ? 'number' : 'text'}
                  disabled={!designAuthorized}
                  min={typeof parameter.min === 'number' ? parameter.min : undefined}
                  max={typeof parameter.max === 'number' ? parameter.max : undefined}
                  step={typeof parameter.step === 'number' ? parameter.step : undefined}
                  value={rawValue !== undefined ? rawValue : String(drafts[bid] ?? parameter.value ?? '')}
                  onChange={(event) => {
                    const nextText = event.target.value
                    setRawInputs((current) => ({ ...current, [bid]: nextText }))
                    if (!isNumeric) {
                      setDrafts((current) => ({ ...current, [bid]: nextText }))
                      return
                    }
                    if (nextText.trim() === '') {
                      setDrafts((current) => {
                        const next = { ...current }
                        delete next[bid]
                        return next
                      })
                      return
                    }
                    const parsed = parameter.type === 'integer'
                      ? (/^[+-]?\d+$/.test(nextText.trim()) ? Number.parseInt(nextText.trim(), 10) : Number.NaN)
                      : Number(nextText)
                    if (Number.isFinite(parsed)) {
                      setDrafts((current) => ({ ...current, [bid]: parsed }))
                    } else {
                      setDrafts((current) => {
                        const next = { ...current }
                        delete next[bid]
                        return next
                      })
                    }
                  }}
                />
              )}
              {parameter.readOnly === true ? (
                <span>只读</span>
              ) : (
                <button
                  type="button"
                  disabled={!designAuthorized || hasInvalidNumericDraft}
                  title={designAuthorized ? undefined : '需要 designer 或 admin 角色'}
                  onClick={() => {
                    if (hasInvalidNumericDraft) return
                    void dispatch(surface, id, 'param.propose', { bindingId: parameter.bindingId, value: drafts[bid] ?? parameter.value }, onActionError)
                  }}
                >
                  应用参数
                </button>
              )}
            </label>
          )
        })}
      </article>
    )
  }

  return <div>{text(props.label, text(props.title, name))}</div>
}

const visionComponents = (Object.entries(componentSchemas) as unknown as [VisionComponentName, z.ZodTypeAny][]).map(([name, schema]) => {
  const api: ComponentApi = {
    name,
    schema: schema as unknown as z.ZodTypeAny,
    ...(name === 'GridLayout' ? { allowedChildren: Object.keys(componentSchemas) } : { allowedParents: ['GridLayout'] }),
  }
  const View = name === 'GridLayout' ? GridView : name === 'VisionImageView' ? VisionView : SimpleView
  return createComponentImplementation(api, View)
})

export const visionCatalog = new Catalog<ReactCatalogComponent>(VISION_CATALOG_ID, '1.0', visionComponents, [], {
  title: 'UIAgent 工业视觉 Catalog',
  description: 'Nine strict industrial vision components',
})
export const basicCatalog = publishedBasicCatalog.copyWith({ catalogId: BASIC_CATALOG_ID })

export function validateCatalogComponent(component: JsonRecord) {
  const catalogId = component['@catalogId']
  if (catalogId === BASIC_CATALOG_ID) {
    const name = component.component
    if (typeof name !== 'string') return false
    const api = basicCatalog.components.get(name)
    const props = Object.fromEntries(Object.entries(component).filter(([key]) => key !== 'id' && key !== 'component' && key !== '@catalogId'))
    return api?.schema.safeParse(props).success ?? false
  }
  if (catalogId !== undefined && catalogId !== VISION_CATALOG_ID) return false
  if (typeof component.component !== 'string' || !(component.component in componentSchemas)) return false
  const name = component.component as VisionComponentName
  const props = Object.fromEntries(Object.entries(component).filter(([key]) => key !== 'id' && key !== 'component' && key !== '@catalogId'))
  return componentSchemas[name].safeParse(props).success
}

export const createProcessor = (
  onAction: UiAction,
  options?: { onActionError?: UiActionError; validationConfig?: ValidationConfig },
): MessageProcessor<ReactCatalogComponent> => {
  return new MessageProcessor<ReactCatalogComponent>(
    [visionCatalog, basicCatalog as Catalog<ReactCatalogComponent>],
    (payload) => {
      void Promise.resolve(
        onAction({
          surfaceId: payload.surfaceId,
          componentId: payload.sourceComponentId,
          name: payload.name,
          context: payload.context,
        }),
      ).catch((error: unknown) => {
        options?.onActionError?.(error)
      })
    },
    {
      version: 'v1.0',
      validationConfig: options?.validationConfig ?? STRICT_VALIDATION,
      errorHandler: (error) => console.error('A2UI renderer error', error),
    },
  )
}

export function RenderSurface({
  surface,
  selected,
  onSelect,
  onMove,
  onResize,
  onActionError,
  editable,
  designAuthorized = true,
}: {
  surface: SurfaceModel<ReactCatalogComponent>
  selected: string | undefined
  onSelect: (id: string) => void
  onMove: (id: string, dx: number, dy: number) => void
  onResize: (id: string, dw: number, dh: number) => void
  onActionError?: UiActionError
  editable: boolean
  designAuthorized?: boolean
}) {
  return (
    <selectionContext.Provider value={{ selected, onSelect, onMove, onResize, onActionError, editable, designAuthorized }}>
      <A2uiSurface surface={surface} />
    </selectionContext.Provider>
  )
}

export function useProcessor(onAction: UiAction, onActionError?: UiActionError) {
  const actionRef = useRef(onAction)
  const errorRef = useRef(onActionError)
  actionRef.current = onAction
  errorRef.current = onActionError
  return useMemo(
    () => createProcessor((action) => actionRef.current(action), { onActionError: (error) => errorRef.current?.(error) }),
    [],
  )
}

export { A2uiSurface, STRICT_VALIDATION }
