// A2UI 0.19's child-ref resolver inspects Zod 3 `_def` metadata. The zod/v3
// compatibility entry keeps the locked Zod 4 dependency while preserving real nested child rendering.
import { z } from 'zod/v3'

const COMPONENT_ID_PATTERN = /^[\p{XID_Start}_][\p{XID_Continue}]*$/u
export const componentId = z.string().regex(COMPONENT_ID_PATTERN)
const markA2uiComponentRef = <T extends z.ZodTypeAny>(schema: T): T => {
  const metadata = schema._def as unknown as { a2uiChildRef: string }
  metadata.a2uiChildRef = 'component-id'
  return schema
}
export const dataPath = z.string().regex(/^(?:\/(?:[^~/]|~[01])*)*$/)
export const binding = z.object({ '@path': dataPath }).strict()
const dynamicString = z.union([z.string(), binding])
const dynamicNumber = z.union([z.number().finite(), binding])
const dynamicNonNegInt = z.union([z.number().int().nonnegative(), binding])
const dynamicBoolean = z.union([z.boolean(), binding])
const scalarValue = z.union([z.string(), z.number().finite(), z.boolean(), z.null()])
const dynamicValue = z.union([scalarValue, binding])
export const hexColor = z.string().regex(/^#[0-9a-f]{6}$/iu)
const action = (name: string) => z.object({ event: z.object({ name: z.literal(name), context: z.record(z.string(), z.unknown()).optional() }).strict() }).strict()
const gridItem = z.object({
  componentId: markA2uiComponentRef(z.string().regex(COMPONENT_ID_PATTERN)),
  x: z.number().int().nonnegative(),
  y: z.number().int().nonnegative(),
  w: z.number().int().min(1).max(24),
  h: z.number().int().min(1).max(64),
}).strict()
const point = z.object({ x: z.number().finite(), y: z.number().finite() }).strict()
const overlayBase = {
  id: z.string().min(1).max(128),
  regionId: z.string().min(1).optional(),
  stroke: hexColor,
  fill: hexColor.optional(),
  opacity: z.number().finite().min(0).max(1),
  lineWidth: z.number().finite().min(1).max(16),
}
const overlayGeometry = z.discriminatedUnion('kind', [
  z.object({ ...overlayBase, kind: z.literal('rect'), geometry: z.object({ x: z.number().finite(), y: z.number().finite(), w: z.number().finite().positive(), h: z.number().finite().positive() }).strict() }).strict(),
  z.object({ ...overlayBase, kind: z.literal('point'), geometry: point }).strict(),
  z.object({ ...overlayBase, kind: z.literal('circle'), geometry: z.object({ cx: z.number().finite(), cy: z.number().finite(), r: z.number().finite().positive() }).strict() }).strict(),
  z.object({ ...overlayBase, kind: z.literal('ellipse'), geometry: z.object({ cx: z.number().finite(), cy: z.number().finite(), rx: z.number().finite().positive(), ry: z.number().finite().positive(), angleDeg: z.number().finite() }).strict() }).strict(),
  z.object({ ...overlayBase, kind: z.literal('text'), geometry: point, text: z.string().max(8192) }).strict(),
  z.object({ ...overlayBase, kind: z.literal('polygon'), geometry: z.object({ points: z.array(point).min(3).max(4096) }).strict() }).strict(),
  z.object({ ...overlayBase, kind: z.literal('polyline'), geometry: z.object({ points: z.array(point).min(2).max(4096) }).strict() }).strict(),
])
export const overlaySchema = overlayGeometry

export const componentSchemas = {
  GridLayout: z.object({
    columns: z.number().int().min(1).max(24).default(12),
    rows: z.number().int().min(1).max(64).default(8),
    gap: z.union([z.number().finite().min(0).max(64), binding]).default(12),
    items: z.array(gridItem).max(32).default([]),
  }).strict(),
  VisionImageView: z.object({
    frameSeq: dynamicNonNegInt.default(0),
    frameId: dynamicString,
    imageUrl: dynamicString,
    width: dynamicNonNegInt,
    height: dynamicNonNegInt,
    overlays: z.union([z.array(overlayGeometry).max(512), binding]).default([]),
    fit: z.enum(['contain', 'cover', 'pixel']).default('contain'),
    showSource: dynamicString.default(''),
    showFrameMeta: dynamicBoolean.default(true),
    alt: dynamicString.default(''),
  }).strict(),
  OkNgLamp: z.object({
    value: dynamicBoolean,
    okLabel: dynamicString.default('OK'),
    ngLabel: dynamicString.default('NG'),
    unknownLabel: dynamicString.default('待检'),
    unknown: dynamicBoolean.default(false),
    okColor: z.union([hexColor, binding]).default('#22c55e'),
    ngColor: z.union([hexColor, binding]).default('#ef4444'),
    size: z.enum(['sm', 'md', 'lg']).default('md'),
  }).strict(),
  KpiMetricTile: z.object({
    label: dynamicString,
    value: z.union([z.string(), z.number().finite(), binding]),
    unit: dynamicString.default(''),
    precision: z.number().int().min(0).max(6).default(0),
    tone: z.enum(['neutral', 'good', 'warning', 'bad']).default('neutral'),
    trend: dynamicNumber.optional(),
    updatedAt: dynamicString.optional(),
  }).strict(),
  TrendChart: z.object({
    title: dynamicString,
    series: z.union([z.array(z.object({ name: z.string(), color: hexColor, points: z.array(point).max(600) }).strict()).max(4), binding]),
    xLabel: dynamicString.default(''),
    yLabel: dynamicString.default(''),
    yMin: dynamicNumber.optional(),
    yMax: dynamicNumber.optional(),
    maxPoints: z.number().int().min(1).max(600).default(120),
  }).strict(),
  InspectionTable: z.object({
    columns: z.array(z.object({ key: z.string().min(1), label: z.string(), type: z.enum(['text', 'number', 'status']), width: z.number().finite().min(1).optional() }).strict()).min(1).max(12),
    rows: z.union([z.array(z.record(z.string(), scalarValue)).max(500), binding]),
    maxRows: z.number().int().min(1).max(500).default(100),
    emptyText: dynamicString.default('暂无记录'),
    rowKey: z.string().min(1),
  }).strict(),
  CommStatusBadge: z.object({
    status: z.union([z.enum(['connected', 'disconnected', 'listening', 'error']), binding]),
    deviceName: dynamicString,
    address: dynamicString.default(''),
    lastEventAt: dynamicString.optional(),
    pendingCount: dynamicNonNegInt.default(0),
    showAddress: dynamicBoolean.default(false),
  }).strict(),
  TriggerButton: z.object({
    label: dynamicString,
    action: action('trigger.run'),
    flowIds: z.array(z.string().uuid()).min(1),
    disabled: dynamicBoolean.default(false),
    confirm: dynamicBoolean.default(true),
    variant: z.enum(['primary', 'secondary', 'danger']).default('primary'),
  }).strict(),
  ParamControlPanel: z.object({
    title: dynamicString.default('参数'),
    parameters: z.array(z.object({
      bindingId: z.string().uuid(),
      flowId: z.string().uuid(),
      nodeId: z.string().uuid(),
      key: z.string(),
      label: z.string(),
      type: z.enum(['integer', 'number', 'boolean', 'string']),
      value: dynamicValue,
      min: z.number().finite().optional(),
      max: z.number().finite().optional(),
      step: z.number().finite().positive().optional(),
      enum: z.array(scalarValue).min(1).optional(),
      unit: z.string().optional(),
      readOnly: z.boolean(),
    }).strict()).max(64),
    onPropose: action('param.propose'),
    onReset: action('param.reset').optional(),
    previewEnabled: dynamicBoolean.default(true),
  }).strict(),
}

export type VisionComponentName = keyof typeof componentSchemas
export type GridItemSpec = z.infer<typeof gridItem>

export function validateGrid(items: GridItemSpec[], columns: number, rows: number): boolean {
  if (!Number.isInteger(columns) || !Number.isInteger(rows) || columns < 1 || rows < 1 || items.length > 32) return false
  const ids = new Set<string>()
  return items.every((item, index) => {
    if (!gridItem.safeParse(item).success || ids.has(item.componentId) || item.x + item.w > columns || item.y + item.h > rows) return false
    ids.add(item.componentId)
    return items.slice(0, index).every((other) => (
      item.x + item.w <= other.x || other.x + other.w <= item.x || item.y + item.h <= other.y || other.y + other.h <= item.y
    ))
  })
}

export const componentMinSize: Record<VisionComponentName, [number, number]> = {
  GridLayout: [1, 1],
  VisionImageView: [2, 2],
  OkNgLamp: [1, 1],
  KpiMetricTile: [1, 1],
  TrendChart: [2, 1],
  InspectionTable: [2, 1],
  CommStatusBadge: [2, 1],
  TriggerButton: [2, 1],
  ParamControlPanel: [2, 1],
}

export const defaultProps: Record<VisionComponentName, Record<string, unknown>> = {
  GridLayout: { columns: 12, rows: 10, gap: 12, items: [] },
  VisionImageView: { frameSeq: 0, frameId: '', imageUrl: '', width: 1024, height: 768, overlays: [], fit: 'contain', showSource: '', showFrameMeta: true, alt: '' },
  OkNgLamp: { value: false, okLabel: 'OK', ngLabel: 'NG', unknownLabel: '待检', unknown: false, okColor: '#22c55e', ngColor: '#ef4444', size: 'md' },
  KpiMetricTile: { label: '指标', value: 0, unit: '', precision: 0, tone: 'neutral' },
  TrendChart: { title: '趋势', series: [], xLabel: '', yLabel: '', maxPoints: 120 },
  InspectionTable: { columns: [{ key: 'id', label: '批次', type: 'text' }], rows: [], maxRows: 100, emptyText: '暂无记录', rowKey: 'id' },
  CommStatusBadge: { status: 'disconnected', deviceName: 'TCP', address: '', pendingCount: 0, showAddress: false },
  TriggerButton: { label: '事件触发', action: { event: { name: 'trigger.run', context: { triggerId: '00000000-0000-4000-8000-000000000001' } } }, flowIds: ['00000000-0000-4000-8000-000000000001'], disabled: false, confirm: true, variant: 'primary' },
  ParamControlPanel: { title: '参数', parameters: [], onPropose: { event: { name: 'param.propose' } }, previewEnabled: true },
}
