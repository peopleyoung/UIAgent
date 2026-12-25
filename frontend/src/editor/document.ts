import { componentMinSize, componentSchemas, defaultProps, type GridItemSpec, type VisionComponentName } from '../catalog/vision/schemas'
import { VISION_CATALOG_ID } from '../a2ui/catalog'
import { createUuid } from '../utils/uuid'

export type Component = { id: string; component: string; [key: string]: unknown }
export type GridItem = GridItemSpec
export type A2uiDocument = { version: '1.0'; createSurface: { surfaceId: string; catalogId: string; components: Component[]; dataModel: Record<string, unknown> } }
export type DocumentState = { a2uiDocument: A2uiDocument; bindingSpec: Record<string, unknown>; documentRevision: number; schemeRevision: number }
export type EditorState = { doc: DocumentState; selected: string | undefined; mode: 'design' | 'production'; undo: DocumentState[]; redo: DocumentState[]; dirty: boolean; error: string | undefined }

const uuid = () => createUuid()
const copy = <T,>(value: T): T => structuredClone(value)

export const documentHash = async (value: unknown) => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(value)))))
  .map((byte) => byte.toString(16).padStart(2, '0')).join('')

export function createDemoDocument(): DocumentState {
  const components: Component[] = [{ id: 'root', component: 'GridLayout', columns: 12, rows: 10, gap: 12, items: [] }]
  const items: GridItem[] = []
  const positions: Record<VisionComponentName, [number, number, number, number]> = {
    GridLayout: [0, 0, 1, 1],
    VisionImageView: [0, 1, 4, 3],
    OkNgLamp: [0, 4, 2, 1],
    KpiMetricTile: [4, 0, 2, 1],
    TrendChart: [0, 6, 4, 2],
    InspectionTable: [4, 6, 4, 2],
    CommStatusBadge: [8, 0, 4, 1],
    TriggerButton: [8, 1, 4, 1],
    ParamControlPanel: [8, 6, 4, 2],
  }
  const names: VisionComponentName[] = ['KpiMetricTile', 'CommStatusBadge', 'VisionImageView', 'OkNgLamp', 'TrendChart', 'InspectionTable', 'TriggerButton', 'ParamControlPanel']
  names.forEach((name, index) => {
    const id = `c_${uuid().replaceAll('-', '')}`
    components.push({ id, component: name, ...copy(defaultProps[name]) })
    const [x, y, w, h] = positions[name]
    items.push({ componentId: id, x, y, w, h })
    if (name === 'KpiMetricTile') components.at(-1)!.label = '累计检测'
    if (name === 'TriggerButton') components.at(-1)!.label = '事件触发 · 焊接面'
    if (name === 'VisionImageView') components.at(-1)!.alt = '工位相机等待图像'
    if (index === 0) components.at(-1)!.value = 0
  })
  components[0]!.items = items
  const message: A2uiDocument = { version: '1.0', createSurface: { surfaceId: uuid(), catalogId: VISION_CATALOG_ID, components, dataModel: {} } }
  return { a2uiDocument: message, bindingSpec: { schemaVersion: '1.0', documentId: uuid(), revision: 1, bindings: [], actions: [], paramBindings: [] }, documentRevision: 0, schemeRevision: 1 }
}

export function initialState(doc = createDemoDocument()): EditorState {
  return { doc, selected: undefined, mode: 'design', undo: [], redo: [], dirty: true, error: undefined }
}

function overlaps(a: { x: number; y: number; w: number; h: number }, b: { x: number; y: number; w: number; h: number }): boolean {
  return !(a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y)
}

function nearestFree(
  items: GridItem[],
  width: number,
  height: number,
  columns: number,
  rows: number,
  targetX: number,
  targetY: number,
): Pick<GridItem, 'x' | 'y'> | undefined {
  let best: { x: number; y: number; dist: number } | undefined
  for (let y = 0; y <= rows - height; y++) {
    for (let x = 0; x <= columns - width; x++) {
      const candidate = { x, y, w: width, h: height }
      if (items.some((item) => overlaps(candidate, item))) continue
      const dist = Math.abs(x - targetX) + Math.abs(y - targetY)
      if (!best || dist < best.dist || (dist === best.dist && (y < best.y || (y === best.y && x < best.x)))) {
        best = { x, y, dist }
      }
    }
  }
  return best ? { x: best.x, y: best.y } : undefined
}

function commit(state: EditorState, next: DocumentState, selected = state.selected): EditorState {
  const serialized = JSON.stringify(next)
  if (new TextEncoder().encode(serialized).byteLength > 5 * 1024 * 1024) return { ...state, error: '文档超过 5 MiB，未应用本次编辑' }
  const nextUndo = [...state.undo, copy(state.doc)].slice(-100)
  return { ...state, doc: next, selected, undo: nextUndo, redo: [], dirty: true, error: undefined }
}

export type Command =
  | { type: 'select'; id: string | undefined }
  | { type: 'schemeRevision'; revision: number }
  | { type: 'move'; id: string; dx: number; dy: number }
  | { type: 'resize'; id: string; dw: number; dh: number }
  | { type: 'add'; name: VisionComponentName }
  | { type: 'delete'; id: string }
  | { type: 'property'; id: string; key: string; value: unknown }
  | { type: 'undo' } | { type: 'redo' } | { type: 'mode' } | { type: 'saved'; revision: number }
  | { type: 'replace'; doc: DocumentState }

export function reducer(state: EditorState, command: Command): EditorState {
  if (command.type === 'select') return { ...state, selected: command.id }
  if (command.type === 'schemeRevision') return { ...state, doc: { ...state.doc, schemeRevision: command.revision } }
  if (command.type === 'undo') {
    const prior = state.undo.at(-1)
    return prior ? { ...state, doc: prior, undo: state.undo.slice(0, -1), redo: [...state.redo, copy(state.doc)].slice(-100), dirty: true, error: undefined } : state
  }
  if (command.type === 'redo') {
    const next = state.redo.at(-1)
    return next ? { ...state, doc: next, redo: state.redo.slice(0, -1), undo: [...state.undo, copy(state.doc)].slice(-100), dirty: true, error: undefined } : state
  }
  if (command.type === 'mode') return { ...state, mode: state.mode === 'design' ? 'production' : 'design' }
  if (command.type === 'saved') return { ...state, doc: { ...state.doc, documentRevision: command.revision }, dirty: false }
  if (command.type === 'replace') return { ...initialState(command.doc), dirty: false }

  const next = copy(state.doc)
  const surface = next.a2uiDocument.createSurface
  const root = surface.components.find((component) => component.id === 'root')
  if (!root || root.component !== 'GridLayout' || !Array.isArray(root.items)) return { ...state, error: '画布根组件无效' }
  const columns = typeof root.columns === 'number' && Number.isInteger(root.columns) && root.columns >= 1 ? root.columns : 12
  const rows = typeof root.rows === 'number' && Number.isInteger(root.rows) && root.rows >= 1 ? root.rows : 8
  const items = root.items as GridItem[]

  if (command.type === 'add') {
    if (surface.components.length >= 33) return { ...state, error: '单页最多 32 个可视组件' }
    const size: Record<VisionComponentName, [number, number]> = {
      GridLayout: [1, 1],
      VisionImageView: [4, 3],
      OkNgLamp: [2, 1],
      KpiMetricTile: [2, 1],
      TrendChart: [4, 2],
      InspectionTable: [4, 2],
      CommStatusBadge: [3, 1],
      TriggerButton: [3, 1],
      ParamControlPanel: [4, 2],
    }
    const [w, h] = size[command.name]
    const position = nearestFree(items, w, h, columns, rows, 0, 0)
    if (!position) return { ...state, error: '画布没有足够的空位' }
    const id = `c_${uuid().replaceAll('-', '')}`
    surface.components.push({ id, component: command.name, ...copy(defaultProps[command.name]) })
    items.push({ componentId: id, ...position, w, h })
    return commit(state, next, id)
  }

  if (command.type === 'delete') {
    if (command.id === 'root') return { ...state, error: '不能删除画布根组件' }
    surface.components = surface.components.filter((component) => component.id !== command.id)
    const itemIndex = items.findIndex((entry) => entry.componentId === command.id)
    if (itemIndex >= 0) items.splice(itemIndex, 1)
    // Atomically clean up dangling BindingSpec references; Undo restores the full snapshot.
    const spec = next.bindingSpec
    for (const field of ['bindings', 'actions', 'paramBindings'] as const) {
      if (Array.isArray(spec[field])) {
        spec[field] = (spec[field] as Record<string, unknown>[]).filter((entry) => entry.componentId !== command.id)
      }
    }
    return commit(state, next, undefined)
  }

  const itemIndex = items.findIndex((entry) => entry.componentId === command.id)
  const item = itemIndex >= 0 ? items[itemIndex] : undefined
  const component = surface.components.find((candidate) => candidate.id === command.id)
  if (!item || !component) return { ...state, error: '所选组件不存在' }

  if (command.type === 'move' || command.type === 'resize') {
    const compName = component.component as VisionComponentName
    const [minW, minH] = compName in componentMinSize ? componentMinSize[compName] : [1, 1]
    const width = item.w + (command.type === 'resize' ? command.dw : 0)
    const height = item.h + (command.type === 'resize' ? command.dh : 0)
    const requested = {
      x: item.x + (command.type === 'move' ? command.dx : 0),
      y: item.y + (command.type === 'move' ? command.dy : 0),
    }
    if (
      requested.x < 0
      || requested.y < 0
      || requested.x + width > columns
      || requested.y + height > rows
      || width < minW
      || height < minH
      || width > columns
      || height > rows
    ) {
      return { ...state, error: '组件不能越出画布边界或小于最小尺寸' }
    }
    const others = items.filter((_, index) => index !== itemIndex)
    const candidateRect = { ...requested, w: width, h: height }
    const destination = others.every((other) => !overlaps(candidateRect, other))
      ? requested
      : nearestFree(others, width, height, columns, rows, requested.x, requested.y)
    if (!destination) return { ...state, error: '找不到不重叠的画布位置' }
    Object.assign(item, destination, { w: width, h: height })
    return commit(state, next)
  }

  if (command.type === 'property') {
    const name = component.component as VisionComponentName
    const nextProps = {
      ...Object.fromEntries(Object.entries(component).filter(([key]) => key !== 'id' && key !== 'component' && key !== '@catalogId')),
      [command.key]: command.value,
    }
    if (!(name in componentSchemas) || !componentSchemas[name].safeParse(nextProps).success) {
      return { ...state, error: '属性值未通过组件 Schema 校验' }
    }
    component[command.key] = command.value
    return commit(state, next)
  }

  return state
}

export function updateData(doc: DocumentState, path: string, value: unknown): DocumentState {
  if (!path.startsWith('/')) return doc
  const next = copy(doc)
  const pieces = path.slice(1).split('/').map((part) => part.replaceAll('~1', '/').replaceAll('~0', '~'))
  let target: Record<string, unknown> = next.a2uiDocument.createSurface.dataModel
  for (const part of pieces.slice(0, -1)) {
    const child = target[part]
    if (typeof child !== 'object' || child === null || Array.isArray(child)) target[part] = {}
    target = target[part] as Record<string, unknown>
  }
  const key = pieces.at(-1)
  if (key) target[key] = value
  return next
}

export function updateComponent(doc: DocumentState, id: string, values: Record<string, unknown>): DocumentState {
  const next = copy(doc)
  const component = next.a2uiDocument.createSurface.components.find((candidate) => candidate.id === id)
  if (component) Object.assign(component, values)
  return next
}
