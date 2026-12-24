import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react'
import { RenderSurface, useProcessor, VISION_CATALOG_ID } from './a2ui/catalog'
import { initialState, reducer, type DocumentState, type GridItem } from './editor/document'
import { createActionBridge } from './features/action-bridge'
import { componentSchemas, type VisionComponentName } from './catalog/vision/schemas'

type Manifest = {
  schemeId: string
  schemeRevision: number
  flows: { uuid: string; name: string; role: string }[]
  nodes: { uuid: string; name: string; flowId: string; parameters: { key: string; writable: boolean }[] }[]
  triggers: { uuid: string; name: string; targetFlowIds: string[] }[]
}
type ApiDocument = {
  schemeId: string
  name: string
  a2uiDocument: DocumentState['a2uiDocument']
  bindingSpec: Record<string, unknown>
  documentId?: string
  documentRevision?: number
  revision?: number
  expectedSchemeRevision?: number
  generator?: string
  templateVersion?: string
  catalogVersion?: string
}
type SavedDocumentSummary = { documentId: string; name: string; revision: number }
type VersionItem = { revision: number; createdAt?: string; operator?: string; summary?: string }

const STORAGE_KEY = 'uiagent.workspace.v1'

const labelFor = (name: VisionComponentName) => ({
  GridLayout: '网格布局',
  VisionImageView: '视觉图像',
  OkNgLamp: 'OK / NG 指示灯',
  KpiMetricTile: '关键指标',
  TrendChart: '趋势图',
  InspectionTable: '检测记录表',
  CommStatusBadge: '通信状态',
  TriggerButton: '工位触发',
  ParamControlPanel: '参数面板',
})[name]

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function mergeDataModels(base: Record<string, unknown>, live: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = structuredClone(base)
  for (const [key, value] of Object.entries(live)) {
    const existing = out[key]
    if (isPlainObject(existing) && isPlainObject(value)) {
      out[key] = mergeDataModels(existing, value)
    } else {
      out[key] = structuredClone(value)
    }
  }
  return out
}

function persistWorkspaceSelection(schemeId: string, documentId?: string) {
  try {
    if (typeof window === 'undefined') return
    if (schemeId) {
      window.localStorage?.setItem(STORAGE_KEY, JSON.stringify({ schemeId, documentId: documentId || '' }))
    }
    const url = new URL(window.location.href)
    if (schemeId) url.searchParams.set('schemeId', schemeId)
    else url.searchParams.delete('schemeId')
    if (documentId) url.searchParams.set('documentId', documentId)
    else url.searchParams.delete('documentId')
    window.history?.replaceState(null, '', url.pathname + url.search + url.hash)
  } catch {
    // Ignore storage/history restrictions in headless or sandboxed contexts.
  }
}

function readPersistedSelection(): { schemeId: string; documentId: string } {
  try {
    if (typeof window === 'undefined') return { schemeId: '', documentId: '' }
    const url = new URL(window.location.href)
    const qScheme = url.searchParams.get('schemeId') ?? ''
    const qDoc = url.searchParams.get('documentId') ?? ''
    if (qScheme) return { schemeId: qScheme, documentId: qDoc }
    const raw = window.localStorage?.getItem(STORAGE_KEY)
    if (!raw) return { schemeId: '', documentId: '' }
    const parsed = JSON.parse(raw) as { schemeId?: string; documentId?: string }
    return { schemeId: parsed.schemeId ?? '', documentId: parsed.documentId ?? '' }
  } catch {
    return { schemeId: '', documentId: '' }
  }
}

export default function App() {
  const [state, dispatch] = useReducer(reducer, undefined, () => initialState())
  const [schemeId, setSchemeId] = useState('')
  const [schemeEpoch, setSchemeEpoch] = useState(0)
  const [manifest, setManifest] = useState<Manifest | undefined>()
  const [savedDocuments, setSavedDocuments] = useState<SavedDocumentSummary[]>([])
  const [activeTab, setActiveTab] = useState<'properties' | 'assistant'>('properties')
  const [leftOpen, setLeftOpen] = useState(true)
  const [rightOpen, setRightOpen] = useState(true)
  const [status, setStatus] = useState('本地设计画布')
  const [processorError, setProcessorError] = useState('')
  const [activeSurfaceId, setActiveSurfaceId] = useState('')
  const [history, setHistory] = useState<VersionItem[]>([])
  const [busy, setBusy] = useState(false)
  const [sampleVariant, setSampleVariant] = useState<'ok' | 'ng'>('ok')

  const stateRef = useRef(state)
  const activeSurfaceIdRef = useRef('')
  const activeSurfaceEpochRef = useRef(-1)
  const lastDocIdRef = useRef('')
  const frameSequences = useRef(new Map<string, number>())
  stateRef.current = state

  const handleActionError = useCallback((error: unknown) => {
    setStatus(error instanceof Error ? error.message : '操作执行失败')
  }, [])

  const bridge = useCallback(
    createActionBridge(() => stateRef.current.doc, {
      schemeId,
      role: state.mode === 'design' ? 'designer' : 'operator',
      confirm: (message) => window.confirm(message),
      getActiveSurfaceId: () => activeSurfaceIdRef.current,
      getVariant: () => sampleVariant,
    }),
    [schemeId, state.mode, sampleVariant],
  )
  const processor = useProcessor(bridge, handleActionError)

  const surface = state.doc.a2uiDocument.createSurface
  const root = surface.components.find((component) => component.id === 'root')
  const gridColumns = typeof root?.columns === 'number' && Number.isInteger(root.columns) ? root.columns : 12
  const gridRows = typeof root?.rows === 'number' && Number.isInteger(root.rows) ? root.rows : 8
  const gridItems = Array.isArray(root?.items) ? (root.items as GridItem[]) : []
  const selected = surface.components.find((component) => component.id === state.selected)
  const selectedItem = state.selected ? gridItems.find((entry) => entry.componentId === state.selected) : undefined
  const componentName = selected?.component as VisionComponentName | undefined

  // Atomic surface switch: create & validate under a fresh surfaceId preserving runtime dataModel before deleting old surface.
  useEffect(() => {
    const prevId = activeSurfaceIdRef.current
    const prevSurface = prevId ? processor.getSurface(prevId) : undefined
    const currentDocId = String(state.doc.bindingSpec.documentId ?? '')
    const sameDoc = Boolean(prevSurface && activeSurfaceEpochRef.current === schemeEpoch && currentDocId && lastDocIdRef.current === currentDocId)
    const liveData = sameDoc ? prevSurface?.dataModel.get('/') : undefined
    const mergedDataModel = isPlainObject(liveData)
      ? mergeDataModels(state.doc.a2uiDocument.createSurface.dataModel, liveData)
      : structuredClone(state.doc.a2uiDocument.createSurface.dataModel)

    const nextSurfaceId = crypto.randomUUID()
    const nextMessage = {
      version: '1.0' as const,
      createSurface: {
        ...state.doc.a2uiDocument.createSurface,
        surfaceId: nextSurfaceId,
        dataModel: mergedDataModel,
      },
    }
    try {
      processor.processMessages(nextMessage)
      const created = processor.getSurface(nextSurfaceId)
      if (!created) throw new Error('A2UI 未创建 surface')
      activeSurfaceIdRef.current = nextSurfaceId
      activeSurfaceEpochRef.current = schemeEpoch
      lastDocIdRef.current = currentDocId
      setActiveSurfaceId(nextSurfaceId)
      setProcessorError('')
      if (prevId && prevId !== nextSurfaceId && processor.getSurface(prevId)) {
        processor.processMessages({ version: '1.0', deleteSurface: { surfaceId: prevId } })
      }
    } catch (error) {
      if (processor.getSurface(nextSurfaceId)) {
        try { processor.processMessages({ version: '1.0', deleteSurface: { surfaceId: nextSurfaceId } }) } catch { /* ignore */ }
      }
      setProcessorError(error instanceof Error ? error.message : 'A2UI surface 校验失败')
    }
  }, [processor, schemeEpoch, state.doc.a2uiDocument, state.doc.bindingSpec.documentId])

  useEffect(() => () => processor.dispose(), [processor])

  const setDocument = useCallback((payload: ApiDocument, fallbackSchemeRevision = 1) => {
    dispatch({
      type: 'replace',
      doc: {
        a2uiDocument: payload.a2uiDocument,
        bindingSpec: payload.bindingSpec,
        documentRevision: payload.documentRevision ?? payload.revision ?? 0,
        schemeRevision: payload.expectedSchemeRevision ?? fallbackSchemeRevision,
      },
    })
  }, [])

  const refreshSavedDocuments = useCallback(async (targetSchemeId: string) => {
    try {
      const response = await fetch(`/api/v1/documents?schemeId=${encodeURIComponent(targetSchemeId)}`)
      if (!response.ok) return [] as SavedDocumentSummary[]
      const data = await response.json() as { items?: SavedDocumentSummary[] }
      const list = Array.isArray(data.items) ? data.items : []
      setSavedDocuments(list)
      return list
    } catch {
      return [] as SavedDocumentSummary[]
    }
  }, [])

  // Deploy-L1: Auto-recover active scheme & saved document across page reloads.
  useEffect(() => {
    let cancelled = false
    const recover = async () => {
      try {
        const persisted = readPersistedSelection()
        let sid = persisted.schemeId
        if (!sid) {
          const listRes = await fetch('/api/v1/schemes')
          if (!listRes?.ok) return
          const listData = await listRes.json() as { schemes?: { schemeId: string }[] }
          sid = listData.schemes?.[0]?.schemeId ?? ''
        }
        if (!sid || cancelled) return
        const manifestRes = await fetch(`/api/v1/schemes/${encodeURIComponent(sid)}/manifest`)
        if (!manifestRes?.ok || cancelled) return
        const loadedManifest = await manifestRes.json() as Manifest
        if (!loadedManifest?.schemeId || cancelled) return
        setSchemeId(loadedManifest.schemeId)
        setManifest(loadedManifest)
        const docs = await refreshSavedDocuments(loadedManifest.schemeId)
        if (cancelled) return
        const targetDocId = (persisted.documentId && docs.some((d) => d.documentId === persisted.documentId))
          ? persisted.documentId
          : docs[0]?.documentId
        if (targetDocId) {
          const docRes = await fetch(`/api/v1/documents/${encodeURIComponent(targetDocId)}`)
          if (docRes?.ok && !cancelled) {
            const loadedDoc = await docRes.json() as ApiDocument
            if (loadedDoc?.a2uiDocument && loadedDoc?.bindingSpec) {
              setDocument(loadedDoc, loadedManifest.schemeRevision)
              persistWorkspaceSelection(loadedManifest.schemeId, targetDocId)
              setStatus(`已恢复文档 v${loadedDoc.documentRevision ?? loadedDoc.revision ?? 1}`)
              return
            }
          }
        }
        persistWorkspaceSelection(loadedManifest.schemeId)
        setStatus(`已恢复方案 · ${loadedManifest.flows.length} 个 Flow`)
      } catch {
        // Offline or unit test environment without initial backend state.
      }
    }
    void recover()
    return () => { cancelled = true }
  }, [refreshSavedDocuments, setDocument])

  // H2: Decouple WS lifecycle from surfaceId; perform granular DataModel updates.
  useEffect(() => {
    if (!schemeId) return
    frameSequences.current.clear()
    const socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/v1/schemes/${encodeURIComponent(schemeId)}`)
    socket.addEventListener('open', () => {
      socket.send(JSON.stringify({
        type: 'subscribe',
        topics: ['engine', 'frames', 'queues', 'statistics', 'communication', 'documents'],
        clientId: crypto.randomUUID(),
      }))
    })
    socket.addEventListener('message', (event) => {
      try {
        const message = JSON.parse(String(event.data)) as Record<string, unknown>
        const sid = activeSurfaceIdRef.current
        if (!sid || activeSurfaceEpochRef.current !== schemeEpoch || !processor.getSurface(sid)) return

        if (message.type === 'frame.updated' && typeof message.flowId === 'string') {
          const flowId = message.flowId
          const path = `/flows/${flowId}/latest`
          const model = isPlainObject(message.dataModel) ? message.dataModel : undefined
          if (model) {
            const framePayload: Record<string, unknown> = {
              ...model,
              flowId,
              unknown: model.unknown === true ? true : false,
            }
            processor.processMessages({ version: '1.0', updateDataModel: { surfaceId: sid, path, value: framePayload } })
          } else if (typeof message.frameId === 'string') {
            const frameSeq = typeof message.frameSeq === 'number' ? message.frameSeq : (frameSequences.current.get(flowId) ?? 0) + 1
            frameSequences.current.set(flowId, frameSeq)
            const framePayload = {
              flowId,
              frameSeq,
              frameId: message.frameId,
              imageUrl: `/api/v1/frames/${message.frameId}`,
              width: typeof message.width === 'number' ? message.width : 1024,
              height: typeof message.height === 'number' ? message.height : 768,
              overlays: Array.isArray(message.overlays) ? message.overlays : [],
              regionCount: typeof message.regionCount === 'number' ? message.regionCount : 0,
              okNg: typeof message.okNg === 'boolean' ? message.okNg : true,
              unknown: false,
              updatedAt: typeof message.updatedAt === 'string' ? message.updatedAt : new Date().toISOString(),
              runId: typeof message.runId === 'string' ? message.runId : '',
              source: typeof message.source === 'string' ? message.source : 'synthetic',
            }
            processor.processMessages({ version: '1.0', updateDataModel: { surfaceId: sid, path, value: framePayload } })
          }
        } else if (message.type === 'statistics.updated') {
          for (const field of ['total', 'ok', 'ng', 'rate', 'series', 'rows', 'statsEpoch'] as const) {
            if (message[field] !== undefined) {
              processor.processMessages({ version: '1.0', updateDataModel: { surfaceId: sid, path: `/statistics/${field}`, value: message[field] } })
            }
          }
        } else if (message.type === 'queue.updated' && typeof message.queueUuid === 'string') {
          const queuePayload: Record<string, unknown> = {
            depth: typeof message.depth === 'number' ? message.depth : 0,
            capacity: typeof message.capacity === 'number' ? message.capacity : 256,
            oldestWaitMs: typeof message.oldestWaitMs === 'number' ? message.oldestWaitMs : 0,
          }
          processor.processMessages({ version: '1.0', updateDataModel: { surfaceId: sid, path: `/queues/${message.queueUuid}`, value: queuePayload } })
        } else if (message.type === 'communication.event') {
          if (typeof message.status === 'string') {
            processor.processMessages({ version: '1.0', updateDataModel: { surfaceId: sid, path: '/communication/status', value: message.status } })
          }
          if (typeof message.pending === 'number' && Number.isFinite(message.pending)) {
            processor.processMessages({ version: '1.0', updateDataModel: { surfaceId: sid, path: '/communication/pending', value: message.pending } })
          }
          if (typeof message.lastEventAt === 'string') {
            processor.processMessages({ version: '1.0', updateDataModel: { surfaceId: sid, path: '/communication/lastEventAt', value: message.lastEventAt } })
          }
          if (Array.isArray(message.logs)) {
            processor.processMessages({ version: '1.0', updateDataModel: { surfaceId: sid, path: '/communication/logs', value: message.logs } })
          }
        }
      } catch (error) {
        setStatus(`实时数据错误：${error instanceof Error ? error.message : '解析失败'}`)
      }
    })
    socket.addEventListener('close', () => setStatus((current) => current.startsWith('实时') ? '实时连接已关闭' : current))
    return () => socket.close(1000, 'scheme changed or unmounted')
  }, [processor, schemeEpoch, schemeId])

  // H5: Guard keyboard shortcuts with busy; decouple Ctrl+Z/Y from state.selected.
  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if (busy || state.mode !== 'design') return
      const target = event.target as HTMLElement | null
      if (target instanceof HTMLInputElement || target instanceof HTMLSelectElement || target instanceof HTMLTextAreaElement || target?.isContentEditable) return
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
        event.preventDefault()
        dispatch({ type: event.shiftKey ? 'redo' : 'undo' })
        return
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'y') {
        event.preventDefault()
        dispatch({ type: 'redo' })
        return
      }
      if (!state.selected) return
      const keyMoves: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }
      if (keyMoves[event.key]) {
        event.preventDefault()
        const [dx, dy] = keyMoves[event.key]!
        dispatch({ type: 'move', id: state.selected, dx, dy })
      }
      if ((event.key === 'Delete' || event.key === 'Backspace') && target === document.body) {
        event.preventDefault()
        dispatch({ type: 'delete', id: state.selected })
      }
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [busy, state.mode, state.selected])

  const openDefault = async () => {
    if (!schemeId) { setStatus('请先导入 .improject 方案'); return }
    setBusy(true)
    try {
      const response = await fetch(`/api/v1/schemes/${encodeURIComponent(schemeId)}/documents/default`, { method: 'POST' })
      const result = await response.json() as ApiDocument & { document?: ApiDocument; error?: { message?: string } }
      if (!response.ok || !result.document) throw new Error(result.error?.message ?? '默认文档生成失败')
      setDocument(result.document, manifest?.schemeRevision ?? 1)
      const docId = String(result.document.documentId ?? result.document.bindingSpec.documentId ?? '')
      persistWorkspaceSelection(schemeId, docId)
      await refreshSavedDocuments(schemeId)
      setStatus('规则默认三工位页面已加载')
    } catch (error) { setStatus(error instanceof Error ? error.message : '请求失败') } finally { setBusy(false) }
  }

  const openSavedDocument = async (documentId: string) => {
    if (!documentId || !schemeId) return
    setBusy(true)
    try {
      const response = await fetch(`/api/v1/documents/${encodeURIComponent(documentId)}`)
      const loaded = await response.json() as ApiDocument & { error?: { message?: string } }
      if (!response.ok || !loaded.a2uiDocument) throw new Error(loaded.error?.message ?? '文档加载失败')
      setDocument(loaded, manifest?.schemeRevision ?? 1)
      persistWorkspaceSelection(schemeId, documentId)
      setStatus(`已加载文档 v${loaded.documentRevision ?? loaded.revision ?? 1}`)
    } catch (error) { setStatus(error instanceof Error ? error.message : '文档加载失败') } finally { setBusy(false) }
  }

  const importScheme = async (file: File) => {
    const form = new FormData(); form.set('file', file)
    const response = await fetch('/api/v1/schemes/import', { method: 'POST', body: form })
    const result = await response.json() as { schemeId?: string; manifest?: Manifest; error?: { message?: string } }
    if (!response.ok || !result.schemeId || !result.manifest) throw new Error(result.error?.message ?? '方案导入失败')
    setSchemeEpoch((current) => current + 1)
    setSchemeId(result.schemeId)
    setManifest(result.manifest)
    persistWorkspaceSelection(result.schemeId)
    await refreshSavedDocuments(result.schemeId)
    setStatus(`${file.name} · ${result.manifest.flows.length} 个 Flow`)
  }

  const saveDocument = async () => {
    if (!schemeId) { setStatus('导入方案后才能保存设计文档'); return }
    setBusy(true)
    try {
      const docId = String(state.doc.bindingSpec.documentId)
      const payload = {
        schemeId,
        name: 'UIAgent 视觉监控工作台',
        a2uiDocument: state.doc.a2uiDocument,
        bindingSpec: state.doc.bindingSpec,
        expectedSchemeRevision: state.doc.schemeRevision,
      }
      const endpoint = `/api/v1/documents/${encodeURIComponent(docId)}`
      const response = state.doc.documentRevision
        ? await fetch(endpoint, { method: 'PUT', headers: { 'Content-Type': 'application/json', 'If-Match': String(state.doc.documentRevision) }, body: JSON.stringify(payload) })
        : await fetch('/api/v1/documents', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
      const result = await response.json() as { revision?: number; error?: { message?: string } }
      if (!response.ok || !result.revision) throw new Error(result.error?.message ?? '保存失败')
      dispatch({ type: 'saved', revision: result.revision })
      persistWorkspaceSelection(schemeId, docId)
      await refreshSavedDocuments(schemeId)
      setStatus(`已保存 revision ${result.revision}`)
    } catch (error) { setStatus(error instanceof Error ? error.message : '保存失败') } finally { setBusy(false) }
  }

  const showVersions = async () => {
    if (!state.doc.documentRevision) { setStatus('请先保存文档'); return }
    const result = await fetch(`/api/v1/documents/${encodeURIComponent(String(state.doc.bindingSpec.documentId))}/versions`).then((r) => r.json()) as { items?: VersionItem[] }
    setHistory(result.items ?? [])
  }

  const rollback = async (revision: number) => {
    const docId = String(state.doc.bindingSpec.documentId)
    const result = await fetch(`/api/v1/documents/${encodeURIComponent(docId)}/rollback`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ targetRevision: revision, expectedRevision: state.doc.documentRevision }),
    }).then((r) => r.json()) as { revision?: number; error?: { message?: string } }
    if (result.revision) {
      const loaded = await fetch(`/api/v1/documents/${encodeURIComponent(docId)}`).then((r) => r.json()) as ApiDocument
      setDocument({ ...loaded, documentRevision: result.revision }, manifest?.schemeRevision ?? 1)
      persistWorkspaceSelection(schemeId, docId)
      await refreshSavedDocuments(schemeId)
      setStatus(`已回滚，创建 revision ${result.revision}`)
    } else {
      setStatus(result.error?.message ?? '版本回滚失败')
    }
    setHistory([])
  }

  const exportTemplate = async () => {
    if (!state.doc.documentRevision) { setStatus('请先保存文档'); return }
    const response = await fetch(`/api/v1/templates/${encodeURIComponent(String(state.doc.bindingSpec.documentId))}/export`)
    if (!response.ok) { setStatus('模板导出失败'); return }
    const blob = await response.blob()
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `${state.doc.bindingSpec.documentId}.imui.json`
    link.click()
    URL.revokeObjectURL(link.href)
  }

  const importTemplate = async (file: File) => {
    const form = new FormData(); form.set('file', file)
    const response = await fetch('/api/v1/templates/import', { method: 'POST', body: form })
    const result = await response.json() as { document?: ApiDocument; error?: { message?: string } }
    if (!response.ok || !result.document) throw new Error(result.error?.message ?? '模板导入失败')
    setDocument(result.document, manifest?.schemeRevision ?? 1)
    const docId = String(result.document.documentId ?? result.document.bindingSpec.documentId ?? '')
    if (schemeId) {
      persistWorkspaceSelection(schemeId, docId)
      await refreshSavedDocuments(schemeId)
    }
    setStatus('模板导入已完整校验')
  }

  const applyProperty = (key: string, value: unknown) => {
    if (state.selected && selected) dispatch({ type: 'property', id: state.selected, key, value })
  }

  const surfaceModel = activeSurfaceId ? processor.getSurface(activeSurfaceId) : undefined
  const componentProperties = useMemo(
    () => selected ? Object.fromEntries(Object.entries(selected).filter(([key]) => key !== 'id' && key !== 'component' && key !== '@catalogId')) : {},
    [selected],
  )
  const currentDocId = String(state.doc.bindingSpec.documentId ?? '')

  return (
    <main className={`workspace ${state.mode}`}>
      <header className="topbar">
        <a className="brand" href="#home"><span className="brand-mark">UI</span><span><strong>UIAgent</strong><small>工业视觉编排工作台</small></span></a>
        <div className="top-status"><i className={manifest ? 'online' : ''} /><span>{manifest ? `${manifest.flows.length} 个 Flow 已载入` : '引擎未连接'}</span><span className="status-divider" />{status}</div>
        <div className="toolbar">
          <label className="sample-picker">仿真样本
            <select aria-label="仿真样本" value={sampleVariant} onChange={(event) => setSampleVariant(event.target.value === 'ng' ? 'ng' : 'ok')}>
              <option value="ok">OK 正常样本</option>
              <option value="ng">NG 缺陷样本</option>
            </select>
          </label>
          {state.mode === 'design' ? (
            <>
              <button type="button" className="drawer-toggle" onClick={() => setLeftOpen((v) => !v)} aria-label="切换方案浏览器">{leftOpen ? '收起左栏' : '方案栏'}</button>
              <button type="button" className="drawer-toggle" onClick={() => setRightOpen((v) => !v)} aria-label="切换属性面板">{rightOpen ? '收起右栏' : '属性栏'}</button>
            </>
          ) : null}
          <label className="toolbar-button">导入方案<input type="file" accept=".improject,application/json" onChange={(event) => { const file = event.target.files?.[0]; if (file) void importScheme(file).catch((error: unknown) => setStatus(error instanceof Error ? error.message : '方案导入失败')) }} /></label>
          <button onClick={() => void openDefault()} disabled={busy || !schemeId}>加载默认页面</button>
          <button onClick={() => dispatch({ type: 'undo' })} disabled={!state.undo.length || busy} title="撤销 Ctrl+Z">撤销</button>
          <button onClick={() => dispatch({ type: 'redo' })} disabled={!state.redo.length || busy} title="重做 Ctrl+Shift+Z">重做</button>
          <button className="primary" onClick={() => void saveDocument()} disabled={busy || !schemeId}>保存设计</button>
          <button onClick={() => void showVersions()} disabled={busy}>版本</button>
          <button onClick={() => void exportTemplate()} disabled={busy}>导出</button>
          <label className="toolbar-button">导入模板<input type="file" accept=".imui.json,application/json" onChange={(event) => { const file = event.target.files?.[0]; if (file) void importTemplate(file).catch((error: unknown) => setStatus(error instanceof Error ? error.message : '导入失败')) }} /></label>
          <button className="mode-switch" onClick={() => dispatch({ type: 'mode' })}>{state.mode === 'design' ? '进入产线模式' : '返回设计模式'}</button>
        </div>
      </header>
      <div className="shell">
        {state.mode === 'design' && leftOpen ? (
          <aside className="left-rail">
            <div className="rail-heading"><span>方案浏览器</span><span className="live-dot" /></div>
            {manifest ? (
              <>
                <div className="project-chip"><span className="project-icon">◈</span><div><strong>已导入视觉方案</strong><small>{schemeId.slice(0, 18)}…</small></div></div>
                {savedDocuments.length > 0 ? (
                  <div className="tree-section">
                    <h3>已保存文档</h3>
                    <select
                      className="doc-select"
                      aria-label="选择已保存文档"
                      value={savedDocuments.some((d) => d.documentId === currentDocId) ? currentDocId : ''}
                      onChange={(event) => void openSavedDocument(event.target.value)}
                    >
                      {!savedDocuments.some((d) => d.documentId === currentDocId) ? <option value="">当前未保存草稿</option> : null}
                      {savedDocuments.map((doc) => (
                        <option key={doc.documentId} value={doc.documentId}>
                          {doc.name} (v{doc.revision})
                        </option>
                      ))}
                    </select>
                  </div>
                ) : null}
                <div className="tree-section"><h3>工作流程</h3>{manifest.flows.map((flow) => <button key={flow.uuid} className="flow-row" onClick={() => setStatus(`${flow.name} · ${flow.uuid}`)}><span>⌘</span><span>{flow.name}</span><small>{flow.role === 'station' ? '工位' : '汇总'}</small></button>)}</div>
                <div className="tree-section"><h3>节点与参数</h3>{manifest.nodes.slice(0, 12).map((node) => <details key={node.uuid}><summary>{node.name}<small>{node.parameters.filter((p) => p.writable).length} 可写</small></summary><div className="node-meta">{node.parameters.filter((p) => p.writable).slice(0, 3).map((p) => <span key={p.key}>{p.key}</span>)}</div></details>)}</div>
                <div className="tree-section"><h3>触发器</h3>{manifest.triggers.slice(0, 6).map((trigger) => <div className="trigger-row" key={trigger.uuid}><span className="trigger-icon">↗</span><span>{trigger.name}<small>{trigger.uuid.slice(0, 8)}</small></span></div>)}</div>
              </>
            ) : (
              <div className="empty-rail"><span>⌁</span><strong>等待方案导入</strong><p>导入 .improject 后可浏览 Flow、Node、端口与触发器。</p></div>
            )}
            <div className="component-library"><h3>添加组件</h3>{(Object.keys(componentSchemas) as VisionComponentName[]).filter((name) => name !== 'GridLayout').map((name) => <button key={name} onClick={() => dispatch({ type: 'add', name })}><span>＋</span>{labelFor(name)}</button>)}</div>
          </aside>
        ) : null}
        <section className="canvas-area">
          <div className="canvas-head">
            <div><span className="canvas-kicker">{state.mode === 'design' ? 'DESIGN SURFACE' : 'PRODUCTION HMI'}</span><h1>{state.mode === 'design' ? '视觉监控工作台' : '产线实时监控'}</h1></div>
            <div className="canvas-meta"><span className={manifest ? 'connected' : ''}><i />{manifest ? '引擎已连接' : '演示数据'}</span><span><i className="synthetic-dot" />合成来源常驻标记</span><span>文档 v{state.doc.documentRevision || '未保存'}</span>{state.dirty ? <b className="dirty">未保存修改</b> : <b className="saved">已保存</b>}</div>
          </div>
          {processorError ? <div className="render-error" role="alert">A2UI：{processorError}</div> : null}
          <div className={`render-canvas ${state.mode === 'production' ? 'pure' : ''}`}>
            {surfaceModel ? (
              <RenderSurface
                key={`${activeSurfaceId}:${schemeEpoch}`}
                surface={surfaceModel}
                selected={state.mode === 'design' ? state.selected : undefined}
                onSelect={(id) => dispatch({ type: 'select', id })}
                onMove={(id, dx, dy) => dispatch({ type: 'move', id, dx, dy })}
                onResize={(id, dw, dh) => dispatch({ type: 'resize', id, dw, dh })}
                onActionError={handleActionError}
                editable={state.mode === 'design'}
              />
            ) : null}
            {state.mode === 'design' && !manifest ? <div className="demo-banner"><span>演示画布</span>导入方案后可连接真实引擎，或加载规则生成的三工位页面。</div> : null}
          </div>
          {state.mode === 'design' && state.error ? <div className="edit-error" role="status">{state.error}</div> : null}
        </section>
        {state.mode === 'design' && rightOpen ? (
          <aside className="right-rail">
            <div className="right-tabs"><button className={activeTab === 'properties' ? 'active' : ''} onClick={() => setActiveTab('properties')}>属性面板</button><button className={activeTab === 'assistant' ? 'active' : ''} onClick={() => setActiveTab('assistant')}>UIAgent 对话</button></div>
            {activeTab === 'properties' ? (
              <div className="property-panel">
                {selected && componentName ? (
                  <>
                    <div className="selected-head"><span className="selected-icon">◇</span><div><small>选中组件</small><strong>{labelFor(componentName)}</strong></div><code>{selected.id.slice(0, 11)}</code></div>
                    <div className="property-group">
                      <h3>组件属性</h3>
                      <label>组件标题<input value={String(selected.label ?? selected.title ?? selected.alt ?? '')} onChange={(event) => applyProperty(selected.label !== undefined ? 'label' : selected.title !== undefined ? 'title' : 'alt', event.target.value)} /></label>
                      {componentName === 'OkNgLamp' ? (
                        <>
                          <label>OK 状态颜色<input type="color" value={String(selected.okColor ?? '#22c55e')} onChange={(event) => applyProperty('okColor', event.target.value)} /></label>
                          <label>NG 状态颜色<input type="color" value={String(selected.ngColor ?? '#ef4444')} onChange={(event) => applyProperty('ngColor', event.target.value)} /></label>
                        </>
                      ) : null}
                      {selectedItem ? (
                        <div className="property-grid">
                          <label>列位置<input type="number" min="0" max={gridColumns - 1} value={selectedItem.x} onChange={(event) => dispatch({ type: 'move', id: selected.id, dx: Number(event.target.value) - selectedItem.x, dy: 0 })} /></label>
                          <label>行位置<input type="number" min="0" max={gridRows - 1} value={selectedItem.y} onChange={(event) => dispatch({ type: 'move', id: selected.id, dx: 0, dy: Number(event.target.value) - selectedItem.y })} /></label>
                          <label>列宽<input type="number" min="1" max={gridColumns} value={selectedItem.w} onChange={(event) => dispatch({ type: 'resize', id: selected.id, dw: Number(event.target.value) - selectedItem.w, dh: 0 })} /></label>
                          <label>行高<input type="number" min="1" max={gridRows} value={selectedItem.h} onChange={(event) => dispatch({ type: 'resize', id: selected.id, dw: 0, dh: Number(event.target.value) - selectedItem.h })} /></label>
                        </div>
                      ) : null}
                      <label>BindingSpec<input value={String((state.doc.bindingSpec.bindings as Record<string, unknown>[] | undefined)?.find((binding) => binding.componentId === selected.id)?.dataPath ?? '静态属性')} readOnly /></label>
                      <label>Schema 校验<input value={componentSchemas[componentName].safeParse(componentProperties).success ? '通过' : '拒绝非法值'} readOnly /></label>
                    </div>
                    <div className="property-group"><h3>画布操作</h3><p>方向键每次微调一格。组件交叠时自动寻找最近空位。</p><button className="danger-button" onClick={() => dispatch({ type: 'delete', id: selected.id })}>删除此组件</button></div>
                  </>
                ) : (
                  <div className="no-selection"><span>◉</span><strong>选择一个画布组件</strong><p>标题、绑定、状态颜色与网格布局都能在这里调整。</p></div>
                )}
              </div>
            ) : (
              <div className="agent-placeholder"><div className="agent-orb">✳</div><h3>UIAgent 对话生成</h3><p>自然语言生成和修补将在 M3 接入内网模型网关。当前可使用本地规则生成器重建三工位监控页面。</p><button className="primary wide" disabled={!schemeId || busy} onClick={() => void openDefault()}>运行本地规则生成器</button><small>不访问外部模型或第三方 CDN</small></div>
            )}
            <div className="right-footer"><span>Catalog</span><code>{VISION_CATALOG_ID.split('/').at(-2)}/v1</code><span>A2UI</span><code>1.0</code></div>
          </aside>
        ) : null}
      </div>
      <footer className="footer"><span>UIAgent local console</span><span>React 19 · A2UI v1.0 · 9 类视觉组件</span><span>设计模式保留引擎与实时数据状态</span></footer>
      {history.length ? (
        <div className="modal-backdrop" role="presentation" onClick={() => setHistory([])}>
          <section className="history-modal" role="dialog" aria-modal="true" aria-label="文档版本历史" onClick={(event) => event.stopPropagation()}>
            <header><div><small>IMMUTABLE SNAPSHOTS</small><h2>文档版本历史</h2></div><button onClick={() => setHistory([])}>×</button></header>
            {history.map((version) => (
              <div className="version-row" key={version.revision}>
                <span>
                  Revision {version.revision}
                  {version.summary ? ` · ${version.summary}` : ''}
                  {version.operator ? ` (${version.operator})` : ''}
                </span>
                {version.revision === state.doc.documentRevision ? <b>当前版本</b> : <button onClick={() => void rollback(version.revision)}>回滚到此版本</button>}
              </div>
            ))}
          </section>
        </div>
      ) : null}
    </main>
  )
}
