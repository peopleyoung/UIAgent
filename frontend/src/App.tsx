import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react'
import { RenderSurface, useProcessor, VISION_CATALOG_ID } from './a2ui/catalog'
import { createDemoDocument, initialState, reducer, type DocumentState, type GridItem } from './editor/document'
import { createActionBridge } from './features/action-bridge'
import { componentSchemas, type VisionComponentName } from './catalog/vision/schemas'
import { createUuid } from './utils/uuid'
import { AdminWorkspace } from './features/admin-workspace'
import { LoginPage, type SessionInfo } from './features/auth'
import { OnlineTuningPanel, type TuningNode, type WritableParameter } from './features/online-tuning'
import { OperatorWorkspaceHeader } from './features/operator-workspace'

type Manifest = {
  schemeId: string
  schemeRevision: number
  parameterRevision?: number
  statsEpoch?: number
  flows: { uuid: string; name: string; role: string }[]
  nodes: TuningNode[]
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
type AgentMessage = { role: 'user' | 'assistant'; content: string }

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
  const [activeTab, setActiveTab] = useState<'properties' | 'assistant' | 'tuning'>('properties')
  const [leftTab, setLeftTab] = useState<'structure' | 'components'>('structure')
  const [leftOpen, setLeftOpen] = useState(true)
  const [rightOpen, setRightOpen] = useState(true)
  const [status, setStatus] = useState('本地设计画布')
  const [processorError, setProcessorError] = useState('')
  const [activeSurfaceId, setActiveSurfaceId] = useState('')
  const [history, setHistory] = useState<VersionItem[]>([])
  const [busy, setBusy] = useState(false)
  const [sampleVariant, setSampleVariant] = useState<'ok' | 'ng'>('ok')
  const [session, setSession] = useState<SessionInfo | undefined>()
  const [agentMessage, setAgentMessage] = useState('')
  const [agentMode, setAgentMode] = useState<'generate' | 'patch'>('generate')
  const [agentHistory, setAgentHistory] = useState<AgentMessage[]>([])
  const [agentMeta, setAgentMeta] = useState<{ generationId?: string; repairRounds?: number; generator?: string; validation?: string; promptBytes?: number; promptTokens?: number; modelRequests?: number }>({})
  const [parameterRevision, setParameterRevision] = useState(1)
  const [statsEpoch, setStatsEpoch] = useState(0)
  const [previewFrame, setPreviewFrame] = useState<{ runId: string; frameId: string; okNg?: boolean; regionCount?: number } | undefined>()
  const [sessionChecked, setSessionChecked] = useState(false)
  const [retryId, setRetryId] = useState('')
  const [runtimeSettingsSummary, setRuntimeSettingsSummary] = useState('')
  const [tuningDrafts, setTuningDrafts] = useState<Record<string, string>>({})
  const [tuningStatus, setTuningStatus] = useState('')

  const stateRef = useRef(state)
  const processorHolder = useRef<ReturnType<typeof useProcessor> | null>(null)
  const activeSurfaceIdRef = useRef('')
  const activeSurfaceEpochRef = useRef(-1)
  const lastDocIdRef = useRef('')
  const agentRequestSequence = useRef(0)
  const frameSequences = useRef(new Map<string, number>())
  stateRef.current = state

  useEffect(() => {
    let cancelled = false
    void fetch('/api/v1/session', { credentials: 'same-origin' }).then(async (response) => {
      if (!response.ok) {
        if (!cancelled) setSessionChecked(true)
        return
      }
      const value = await response.json() as SessionInfo
      if (!cancelled) setSession(value)
      if (!cancelled) setSessionChecked(true)
    }).catch(() => { if (!cancelled) setSessionChecked(true) })
    return () => { cancelled = true }
  }, [])

  const apiFetch = useCallback((input: RequestInfo | URL, init: RequestInit = {}) => {
    const headers = new Headers(init.headers)
    if (session?.csrfToken && (init.method ?? 'GET').toUpperCase() !== 'GET') headers.set('X-CSRF-Token', session.csrfToken)
    return fetch(input, { ...init, headers, credentials: 'same-origin' })
  }, [session?.csrfToken])

  const syncRuntimeRevisions = useCallback((revisions: Partial<Pick<Manifest, 'schemeRevision' | 'parameterRevision' | 'statsEpoch'>>) => {
    if (typeof revisions.schemeRevision === 'number') dispatch({ type: 'schemeRevision', revision: revisions.schemeRevision })
    if (typeof revisions.parameterRevision === 'number') setParameterRevision(revisions.parameterRevision)
    if (typeof revisions.statsEpoch === 'number') setStatsEpoch(revisions.statsEpoch)
    const defined = Object.fromEntries(Object.entries(revisions).filter(([, value]) => typeof value === 'number')) as Partial<Pick<Manifest, 'schemeRevision' | 'parameterRevision' | 'statsEpoch'>>
    if (Object.keys(defined).length) setManifest((current) => current ? { ...current, ...defined } : current)
  }, [])

  const reloadManifest = useCallback(async (targetSchemeId = schemeId): Promise<Manifest | undefined> => {
    if (!targetSchemeId) return undefined
    const response = await apiFetch(`/api/v1/schemes/${encodeURIComponent(targetSchemeId)}/manifest`)
    if (!response.ok) return undefined
    const current = await response.json() as Manifest
    setManifest(current)
    syncRuntimeRevisions(current)
    return current
  }, [apiFetch, schemeId, syncRuntimeRevisions])

  const handleActionError = useCallback((error: unknown) => {
    setStatus(error instanceof Error ? error.message : '操作执行失败')
  }, [])

  const canDesign = session?.role === 'operator'

  const bridge = useCallback(
    createActionBridge(() => stateRef.current.doc, {
      schemeId,
      role: session?.role ?? 'operator',
      confirm: (message) => window.confirm(message),
      getActiveSurfaceId: () => activeSurfaceIdRef.current,
      getVariant: () => sampleVariant,
      csrfToken: session?.csrfToken,
      getSchemeRevision: () => stateRef.current.doc.schemeRevision,
      getParameterRevision: () => parameterRevision,
      refreshRevisions: async () => {
        const current = await reloadManifest()
        return current ? { schemeRevision: current.schemeRevision, parameterRevision: current.parameterRevision ?? 1, nodes: current.nodes } : undefined
      },
      getStatsEpoch: () => statsEpoch,
      setParameterRevision,
      getSessionId: () => session?.sessionId ?? '',
      getLiveDataModel: () => {
        const sid = activeSurfaceIdRef.current
        const raw = sid ? processorHolder.current?.getSurface(sid)?.dataModel.get('/') : undefined
        return isPlainObject(raw) ? raw : undefined
      },
      onPreviewAccepted: (runId) => setPreviewFrame((current) => (current && current.runId === runId && current.frameId ? current : { runId, frameId: '' })),
      onParameterAccepted: (bindingId, value) => {
        const surfaceId = activeSurfaceIdRef.current
        if (surfaceId) processorHolder.current?.processMessages({ version: '1.0', updateDataModel: { surfaceId, path: `/parameters/${bindingId}`, value } })
      },
    }),
    [schemeId, state.mode, sampleVariant, session?.csrfToken, session?.sessionId, session?.role, parameterRevision, statsEpoch, reloadManifest],
  )
  const processor = useProcessor(bridge, handleActionError)
  processorHolder.current = processor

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

    const nextSurfaceId = createUuid()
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
      const response = await fetch(`/api/v1/documents?schemeId=${encodeURIComponent(targetSchemeId)}`, { credentials: 'same-origin' })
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
      if (!session || session.role !== 'operator') return
      try {
        const persisted = readPersistedSelection()
        let sid = persisted.schemeId
        if (!sid) {
          const listRes = await fetch('/api/v1/schemes', { credentials: 'same-origin' })
          if (!listRes?.ok) return
          const listData = await listRes.json() as { schemes?: { schemeId: string }[] }
          sid = listData.schemes?.[0]?.schemeId ?? ''
        }
        if (!sid || cancelled) return
        const manifestRes = await fetch(`/api/v1/schemes/${encodeURIComponent(sid)}/manifest`, { credentials: 'same-origin' })
        if (!manifestRes?.ok || cancelled) return
        const loadedManifest = await manifestRes.json() as Manifest
        if (!loadedManifest?.schemeId || cancelled) return
        setSchemeId(loadedManifest.schemeId)
        setManifest(loadedManifest)
        setParameterRevision(loadedManifest.parameterRevision ?? 1)
        setStatsEpoch(loadedManifest.statsEpoch ?? 0)
        syncRuntimeRevisions(loadedManifest)
        const docs = await refreshSavedDocuments(loadedManifest.schemeId)
        if (cancelled) return
        const targetDocId = (persisted.documentId && docs.some((d) => d.documentId === persisted.documentId))
          ? persisted.documentId
          : docs[0]?.documentId
        if (targetDocId) {
          const docRes = await fetch(`/api/v1/documents/${encodeURIComponent(targetDocId)}`, { credentials: 'same-origin' })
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
  }, [refreshSavedDocuments, setDocument, syncRuntimeRevisions, session?.sessionId, session?.role])

  // H2: Decouple WS lifecycle from surfaceId; perform granular DataModel updates.
  useEffect(() => {
    if (!schemeId || !session?.sessionId || session.role !== 'operator') return
    frameSequences.current.clear()
    const socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/v1/schemes/${encodeURIComponent(schemeId)}`)
    socket.addEventListener('open', () => {
      socket.send(JSON.stringify({
        type: 'subscribe',
        topics: ['engine', 'frames', 'queues', 'statistics', 'communication', 'documents'],
        clientId: createUuid(),
      }))
    })
    socket.addEventListener('message', (event) => {
      try {
        const message = JSON.parse(String(event.data)) as Record<string, unknown>
        syncRuntimeRevisions({
          schemeRevision: typeof message.schemeRevision === 'number' ? message.schemeRevision : undefined,
          parameterRevision: typeof message.parameterRevision === 'number' ? message.parameterRevision : undefined,
          statsEpoch: typeof message.statsEpoch === 'number' ? message.statsEpoch : undefined,
        })
        if (message.preview === true) {
          if (message.previewSessionId === session.sessionId && message.type === 'frame.updated' && typeof message.frameId === 'string' && typeof message.runId === 'string') {
            const model = isPlainObject(message.dataModel) ? message.dataModel : undefined
            setPreviewFrame({
              runId: message.runId,
              frameId: message.frameId,
              okNg: typeof model?.okNg === 'boolean' ? model.okNg : undefined,
              regionCount: typeof model?.regionCount === 'number' ? model.regionCount : undefined,
            })
          }
          return
        }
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
  }, [processor, schemeEpoch, schemeId, session?.sessionId, session?.role, syncRuntimeRevisions])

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
    if (!canDesign) { setStatus('当前角色无权生成默认页面，请登录 operator'); return }
    if (!schemeId) { setStatus('请先导入 .improject 方案'); return }
    setBusy(true)
    try {
      const response = await apiFetch(`/api/v1/schemes/${encodeURIComponent(schemeId)}/documents/default`, { method: 'POST' })
      const result = await response.json() as ApiDocument & { document?: ApiDocument; error?: { message?: string } }
      if (!response.ok || !result.document) throw new Error(result.error?.message ?? '默认文档生成失败')
      setDocument(result.document, manifest?.schemeRevision ?? 1)
      const docId = String(result.document.documentId ?? result.document.bindingSpec.documentId ?? '')
      persistWorkspaceSelection(schemeId, docId)
      await refreshSavedDocuments(schemeId)
      setStatus('规则默认三工位页面已加载')
    } catch (error) { setStatus(error instanceof Error ? error.message : '请求失败') } finally { setBusy(false) }
  }

  const sendAgentMessage = async () => {
    if (!canDesign) { setStatus('当前角色无权执行 UIAgent 对话生成'); return }
    if (!schemeId || !agentMessage.trim()) return
    const message = agentMessage.trim()
    const requestSequence = ++agentRequestSequence.current
    const expectedDocumentRevision = stateRef.current.doc.documentRevision
    setAgentMessage('')
    setBusy(true)
    setAgentHistory((items) => [...items, { role: 'user', content: message }])
    try {
      const response = await apiFetch('/api/v1/agent/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ schemeId, conversationId: state.doc.documentRevision ? state.doc.bindingSpec.documentId : undefined, message, messages: agentHistory.slice(-20), documentRevision: state.doc.documentRevision, mode: agentMode }),
      })
      const result = await response.json() as { generationId?: string; conversationId?: string; documentRevision?: number; messages?: AgentMessage[]; repairRounds?: number; generator?: string; validation?: { valid?: boolean }; generationMeta?: { totalPromptBytes?: number; promptTokens?: number; modelRequests?: number }; explanation?: string; error?: { message?: string } }
      if (!response.ok) throw new Error(result.error?.message ?? 'UIAgent 对话失败')
      if (requestSequence !== agentRequestSequence.current || stateRef.current.doc.documentRevision !== expectedDocumentRevision) return
      let loadedDocument: ApiDocument | undefined
      if (result.conversationId) {
        const documentResponse = await apiFetch(`/api/v1/documents/${encodeURIComponent(result.conversationId)}`)
        if (documentResponse.ok) loadedDocument = await documentResponse.json() as ApiDocument
      }
      if (requestSequence !== agentRequestSequence.current || stateRef.current.doc.documentRevision !== expectedDocumentRevision) return
      if (loadedDocument) setDocument(loadedDocument, manifest?.schemeRevision ?? 1)
      setAgentMeta({ generationId: result.generationId, repairRounds: result.repairRounds, generator: result.generator, validation: result.validation?.valid ? '四道校验通过' : '校验失败', promptBytes: result.generationMeta?.totalPromptBytes, promptTokens: result.generationMeta?.promptTokens, modelRequests: result.generationMeta?.modelRequests })
      setAgentHistory((items) => [...items, { role: 'assistant', content: result.explanation ?? result.messages?.at(-1)?.content ?? '页面已更新' }])
    } catch (error) {
      if (requestSequence !== agentRequestSequence.current) return
      setStatus(error instanceof Error ? error.message : 'UIAgent 对话失败')
      setAgentHistory((items) => [...items, { role: 'assistant', content: error instanceof Error ? error.message : '生成失败，旧文档保持不变' }])
    } finally { if (requestSequence === agentRequestSequence.current) setBusy(false) }
  }

  const retryCommunication = async () => {
    if (!schemeId || !retryId.trim()) return
    const response = await apiFetch(`/api/v1/schemes/${encodeURIComponent(schemeId)}/communication/retry`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ retryId: retryId.trim() }),
    })
    const result = await response.json() as { error?: { message?: string } }
    setStatus(response.ok ? `通信报文已重发 · ${retryId.trim()}` : result.error?.message ?? '通信重发失败')
  }

  const loadRuntimeSettings = async () => {
    if (!schemeId) return
    const response = await apiFetch(`/api/v1/schemes/${encodeURIComponent(schemeId)}/settings`)
    if (!response.ok) { setStatus('运行设置加载失败'); return }
    const result = await response.json() as { schemeRevision?: number; tcpOverride?: { host?: string; port?: number } | null }
    const tcp = result.tcpOverride ? `${result.tcpOverride.host ?? ''}:${result.tcpOverride.port ?? ''}` : '未覆盖'
    setRuntimeSettingsSummary(`v${result.schemeRevision ?? 1} · TCP ${tcp}`)
  }

  const setTuningDraft = (node: TuningNode, parameter: WritableParameter, value: string) => {
    setTuningDrafts((current) => ({ ...current, [`${node.uuid}:${parameter.key}`]: value }))
  }

  const parameterValue = (node: TuningNode, parameter: WritableParameter) => {
    const raw = tuningDrafts[`${node.uuid}:${parameter.key}`] ?? String(parameter.current ?? '')
    if (parameter.type === 'integer') return Number.isInteger(Number(raw)) ? Number(raw) : Number.NaN
    if (parameter.type === 'number') return Number.isFinite(Number(raw)) ? Number(raw) : Number.NaN
    if (parameter.type === 'boolean') return raw === 'true'
    if (Array.isArray(parameter.enum) && typeof parameter.current === 'number') return Number(raw)
    return raw
  }

  const applyTuningParameter = async (node: TuningNode, parameter: WritableParameter) => {
    const value = parameterValue(node, parameter)
    if (typeof value === 'number' && !Number.isFinite(value)) { setTuningStatus('请输入有效数值'); return }
    if (!schemeId || !canDesign) return
    setBusy(true)
    try {
      let currentManifest = manifest
      let currentParameterRevision = parameterRevision
      let response: Response | undefined
      let result: { parameterRevision?: number; accepted?: { value?: unknown }[]; error?: { message?: string } } = {}
      for (let attempt = 0; attempt < 2; attempt += 1) {
        response = await apiFetch(`/api/v1/schemes/${encodeURIComponent(schemeId)}/parameters`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ expectedSchemeRevision: currentManifest?.schemeRevision ?? state.doc.schemeRevision, expectedParameterRevision: currentParameterRevision, changes: [{ flowId: node.flowId, nodeId: node.uuid, key: parameter.key, value }] }),
        })
        result = await response.json() as typeof result
        if (response.status !== 409 || attempt > 0) break
        currentManifest = await reloadManifest()
        const latestNode = currentManifest?.nodes.find((entry) => entry.uuid === node.uuid && entry.flowId === node.flowId)
        if (!latestNode?.parameters.some((entry) => entry.key === parameter.key && entry.writable)) break
        currentParameterRevision = currentManifest?.parameterRevision ?? 1
      }
      if (!response?.ok || !result.parameterRevision) { setTuningStatus(result.error?.message ?? '方案版本已变化，已同步最新版本，请重试'); return }
      setParameterRevision(result.parameterRevision)
      setManifest((current) => current ? { ...current, nodes: current.nodes.map((entry) => entry.uuid === node.uuid ? { ...entry, parameters: entry.parameters.map((item) => item.key === parameter.key ? { ...item, current: result.accepted?.[0]?.value ?? value } : item) } : entry) } : current)
      setTuningDrafts((current) => { const next = { ...current }; delete next[`${node.uuid}:${parameter.key}`]; return next })
      setTuningStatus(`${node.name} · ${parameter.label ?? parameter.key} 已下发，v${result.parameterRevision}`)
    } catch (error) { setTuningStatus(error instanceof Error ? error.message : '参数下发失败') } finally { setBusy(false) }
  }

  const previewTuningNode = async (node: TuningNode) => {
    if (!schemeId || !session?.sessionId) return
    setBusy(true)
    setTuningStatus(`${node.name} 独立试算中…`)
    try {
      const parameterOverrides = node.parameters.filter((parameter) => parameter.previewable && parameter.writable).map((parameter) => ({ nodeId: node.uuid, key: parameter.key, value: parameterValue(node, parameter) }))
      const response = await apiFetch(`/api/v1/schemes/${encodeURIComponent(schemeId)}/flows/${encodeURIComponent(node.flowId)}/preview`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ parameterOverrides, sessionId: session.sessionId }),
      })
      const result = await response.json() as { previewRunId?: string; error?: { message?: string } }
      if (!response.ok || !result.previewRunId) { setTuningStatus(result.error?.message ?? '独立试算失败'); return }
      setPreviewFrame({ runId: result.previewRunId, frameId: '' })
      setTuningStatus(`${node.name} 独立试算已受理 · ${result.previewRunId.slice(0, 12)}`)
    } catch (error) { setTuningStatus(error instanceof Error ? error.message : '独立试算失败') } finally { setBusy(false) }
  }

  const executeAllFlows = async () => {
    if (!schemeId || !manifest || !canDesign) return
    setBusy(true)
    try {
      const response = await apiFetch(`/api/v1/schemes/${encodeURIComponent(schemeId)}/flows/all/trigger`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': createUuid() },
        body: JSON.stringify({ scope: 'all', variant: sampleVariant }),
      })
      const result = await response.json() as { runId?: string; error?: { message?: string } }
      setStatus(response.ok ? `全局执行已受理 · ${result.runId?.slice(0, 12) ?? ''}` : result.error?.message ?? '全局执行失败')
    } finally { setBusy(false) }
  }

  const loginFromPage = async (username: string, password: string): Promise<string | undefined> => {
    const response = await fetch('/api/v1/session/login', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username, password }) })
    const result = await response.json() as SessionInfo & { error?: { message?: string } }
    if (!response.ok) return result.error?.message ?? '账号或密码错误'
    setSession(result)
    setSessionChecked(true)
    setStatus(`已登录 · ${result.role}`)
    return undefined
  }

  const logout = async () => {
    if (session?.csrfToken) await apiFetch('/api/v1/session/logout', { method: 'POST' })
    setSession(undefined)
    setSessionChecked(true)
    setSchemeId('')
    setManifest(undefined)
    setAgentHistory([])
  }

  const clearStatistics = async () => {
    if (!schemeId || !window.confirm('确认清零统计？')) return
    const response = await apiFetch(`/api/v1/schemes/${encodeURIComponent(schemeId)}/stats/clear`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': createUuid() }, body: JSON.stringify({ expectedStatsEpoch: statsEpoch }) })
    if (response.ok) { const result = await response.json() as { newEpoch?: number }; if (typeof result.newEpoch === 'number') setStatsEpoch(result.newEpoch); setStatus('统计已清零') } else setStatus('统计清零失败')
  }

  const exportScheme = async () => {
    if (!schemeId) return
    const response = await apiFetch(`/api/v1/schemes/${encodeURIComponent(schemeId)}/export?format=improject`)
    if (!response.ok) { setStatus('方案导出失败'); return }
    const link = document.createElement('a')
    link.href = URL.createObjectURL(await response.blob())
    link.download = `${schemeId}.improject`
    link.click()
    URL.revokeObjectURL(link.href)
    setStatus('已导出 .improject')
  }

  const openSavedDocument = async (documentId: string) => {
    if (!documentId || !schemeId) return
    setBusy(true)
    try {
      const response = await apiFetch(`/api/v1/documents/${encodeURIComponent(documentId)}`)
      const loaded = await response.json() as ApiDocument & { error?: { message?: string } }
      if (!response.ok || !loaded.a2uiDocument) throw new Error(loaded.error?.message ?? '文档加载失败')
      setDocument(loaded, manifest?.schemeRevision ?? 1)
      persistWorkspaceSelection(schemeId, documentId)
      setStatus(`已加载文档 v${loaded.documentRevision ?? loaded.revision ?? 1}`)
    } catch (error) { setStatus(error instanceof Error ? error.message : '文档加载失败') } finally { setBusy(false) }
  }

  const importScheme = async (file: File) => {
    if (!canDesign) { setStatus('当前角色无权导入方案，请登录 operator'); return }
    const form = new FormData(); form.set('file', file)
    const response = await apiFetch('/api/v1/schemes/import', { method: 'POST', body: form })
    const result = await response.json() as { schemeId?: string; manifest?: Manifest; error?: { message?: string } }
    if (!response.ok || !result.schemeId || !result.manifest) throw new Error(result.error?.message ?? '方案导入失败')
    setSchemeEpoch((current) => current + 1)
    setSchemeId(result.schemeId)
    setManifest(result.manifest)
    setParameterRevision(result.manifest.parameterRevision ?? 1)
    setStatsEpoch(result.manifest.statsEpoch ?? 0)
    syncRuntimeRevisions(result.manifest)
    dispatch({ type: 'replace', doc: { ...createDemoDocument(), schemeRevision: result.manifest.schemeRevision } })
    setSavedDocuments([])
    persistWorkspaceSelection(result.schemeId)
    const documents = await refreshSavedDocuments(result.schemeId)
    let loadedExistingDocument = false
    const existingDocumentId = documents[0]?.documentId
    if (existingDocumentId) {
      const existingResponse = await apiFetch(`/api/v1/documents/${encodeURIComponent(existingDocumentId)}`)
      if (existingResponse.ok) {
        const existingDocument = await existingResponse.json() as ApiDocument
        if (existingDocument.a2uiDocument && existingDocument.bindingSpec) {
          setDocument(existingDocument, result.manifest.schemeRevision)
          persistWorkspaceSelection(result.schemeId, existingDocumentId)
          loadedExistingDocument = true
        }
      }
    }
    if (!loadedExistingDocument) {
      const defaultResponse = await apiFetch(`/api/v1/schemes/${encodeURIComponent(result.schemeId)}/documents/default`, { method: 'POST' })
      const defaultResult = await defaultResponse.json() as { document?: ApiDocument; error?: { message?: string } }
      if (!defaultResponse.ok || !defaultResult.document) throw new Error(defaultResult.error?.message ?? '默认文档生成失败')
      setDocument(defaultResult.document, result.manifest.schemeRevision)
      const documentId = String(defaultResult.document.documentId ?? defaultResult.document.bindingSpec.documentId ?? '')
      persistWorkspaceSelection(result.schemeId, documentId)
      await refreshSavedDocuments(result.schemeId)
    }
    setStatus(`${file.name} · ${result.manifest.flows.length} 个 Flow`)
  }

  const saveDocument = async () => {
    if (!canDesign) { setStatus('当前角色无权保存设计文档，请登录 operator'); return }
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
        ? await apiFetch(endpoint, { method: 'PUT', headers: { 'Content-Type': 'application/json', 'If-Match': String(state.doc.documentRevision) }, body: JSON.stringify(payload) })
        : await apiFetch('/api/v1/documents', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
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
    const result = await apiFetch(`/api/v1/documents/${encodeURIComponent(String(state.doc.bindingSpec.documentId))}/versions`).then((r) => r.json()) as { items?: VersionItem[] }
    setHistory(result.items ?? [])
  }

  const rollback = async (revision: number) => {
    if (!canDesign) { setStatus('当前角色无权回滚版本，请登录 operator'); return }
    const docId = String(state.doc.bindingSpec.documentId)
    const response = await apiFetch(`/api/v1/documents/${encodeURIComponent(docId)}/rollback`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ targetRevision: revision, expectedRevision: state.doc.documentRevision }),
    })
    const result = await response.json() as { revision?: number; error?: { message?: string } }
    if (response.ok && result.revision) {
      const loaded = await apiFetch(`/api/v1/documents/${encodeURIComponent(docId)}`).then((r) => r.json()) as ApiDocument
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
    const response = await apiFetch(`/api/v1/templates/${encodeURIComponent(String(state.doc.bindingSpec.documentId))}/export`)
    if (!response.ok) { setStatus('模板导出失败'); return }
    const blob = await response.blob()
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `${state.doc.bindingSpec.documentId}.imui.json`
    link.click()
    URL.revokeObjectURL(link.href)
  }

  const importTemplate = async (file: File) => {
    if (!canDesign) { setStatus('当前角色无权导入模板，请登录 operator'); return }
    const form = new FormData(); form.set('file', file)
    const response = await apiFetch('/api/v1/templates/import', { method: 'POST', body: form })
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

  if (!sessionChecked) return <main className="auth-screen loading-screen"><div className="auth-loader">连接 UIAgent 控制台…</div></main>
  if (!session) return <LoginPage onLogin={loginFromPage} />
  if (session.role === 'admin') return <AdminWorkspace session={session} apiFetch={apiFetch} onLogout={logout} />

  return (
    <main className={`workspace ${state.mode}`}>
      <OperatorWorkspaceHeader
        session={session}
        mode={state.mode}
        status={status}
        flowCount={manifest?.flows.length ?? 0}
        hasScheme={Boolean(schemeId && manifest)}
        busy={busy}
        sampleVariant={sampleVariant}
        retryId={retryId}
        runtimeStatus={runtimeSettingsSummary}
        canUndo={state.undo.length > 0}
        canRedo={state.redo.length > 0}
        leftOpen={leftOpen}
        rightOpen={rightOpen}
        onSampleChange={setSampleVariant}
        onRetryIdChange={setRetryId}
        onToggleLeft={() => setLeftOpen((value) => !value)}
        onToggleRight={() => setRightOpen((value) => !value)}
        onImportScheme={(file) => { void importScheme(file).catch((error: unknown) => setStatus(error instanceof Error ? error.message : '方案导入失败')) }}
        onOpenDefault={() => { void openDefault() }}
        onUndo={() => dispatch({ type: 'undo' })}
        onRedo={() => dispatch({ type: 'redo' })}
        onSave={() => { void saveDocument() }}
        onVersions={() => { void showVersions() }}
        onImportTemplate={(file) => { void importTemplate(file).catch((error: unknown) => setStatus(error instanceof Error ? error.message : '模板导入失败')) }}
        onExportTemplate={() => { void exportTemplate() }}
        onExportScheme={() => { void exportScheme() }}
        onClearStatistics={() => { void clearStatistics() }}
        onRetryCommunication={() => { void retryCommunication() }}
        onLoadRuntimeSettings={() => { void loadRuntimeSettings() }}
        onExecuteAll={() => { void executeAllFlows() }}
        onToggleMode={() => dispatch({ type: 'mode' })}
        onLogout={() => { void logout() }}
      />
      <div className="shell">
        <nav className="icon-rail operator-icon-rail" aria-label="操作员导航">
          <div className="rail-logo">UI</div>
          <button className={state.mode === 'design' ? 'rail-icon active' : 'rail-icon'} onClick={() => { if (state.mode !== 'design') dispatch({ type: 'mode' }) }} aria-label="方案编排" title="方案编排">◇<span>编排</span></button>
          <button className={state.mode === 'production' ? 'rail-icon active' : 'rail-icon'} onClick={() => { if (state.mode !== 'production') dispatch({ type: 'mode' }) }} aria-label="产线监控" title="产线监控">▶<span>产线</span></button>
          <div className="rail-spacer" />
          <button className="rail-icon" onClick={() => void logout()} aria-label="退出登录" title="退出登录">↪<span>退出</span></button>
        </nav>
        {state.mode === 'design' && leftOpen ? (
          <aside className="left-rail">
            <div className="rail-heading"><span>方案浏览器</span><span className="live-dot" /></div>
            <div className="left-tabs" role="tablist" aria-label="方案浏览器内容">
              <button type="button" role="tab" aria-selected={leftTab === 'structure'} className={leftTab === 'structure' ? 'active' : ''} onClick={() => setLeftTab('structure')}>结构</button>
              <button type="button" role="tab" aria-selected={leftTab === 'components'} className={leftTab === 'components' ? 'active' : ''} onClick={() => setLeftTab('components')}>视觉组件</button>
            </div>
            {leftTab === 'structure' ? manifest ? (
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
                <div className="tree-section"><h3>节点与参数</h3>{manifest.nodes.map((node) => <details key={node.uuid}><summary>{node.name}<small>{node.parameters.filter((p) => p.writable).length} 可写</small></summary><div className="node-meta">{node.parameters.filter((p) => p.writable).map((p) => <span key={p.key}>{p.key}</span>)}</div></details>)}</div>
                <div className="tree-section"><h3>触发器</h3>{manifest.triggers.map((trigger) => <div className="trigger-row" key={trigger.uuid}><span className="trigger-icon">↗</span><span>{trigger.name}<small>{trigger.uuid.slice(0, 8)}</small></span></div>)}</div>
              </>
            ) : (
              <div className="empty-rail"><span>⌁</span><strong>等待方案导入</strong><p>导入 .improject 后可浏览 Flow、Node、端口与触发器。</p></div>
            ) : (
              <div className="component-library" role="tabpanel" aria-label="视觉组件库"><h3>添加组件 · 9 类</h3>{(Object.keys(componentSchemas) as VisionComponentName[]).map((name) => <button key={name} onClick={() => dispatch({ type: 'add', name })}><span>＋</span>{labelFor(name)}</button>)}</div>
            )}
          </aside>
        ) : null}
        <section className="canvas-area">
          <div className="canvas-head">
            <div><span className="canvas-kicker">{state.mode === 'design' ? 'DESIGN SURFACE' : 'PRODUCTION HMI'}</span><h1>{state.mode === 'design' ? '视觉监控工作台' : '产线实时监控'}</h1></div>
            <div className="canvas-meta"><span className={manifest ? 'connected' : ''}><i />{manifest ? '引擎已连接' : '演示数据'}</span><span><i className="synthetic-dot" />合成来源常驻标记</span><span>文档 v{state.doc.documentRevision || '未保存'}</span>{state.dirty ? <b className="dirty">未保存修改</b> : <b className="saved">已保存</b>}</div>
          </div>
          {state.mode === 'design' && session && !canDesign ? <div className="edit-error" role="status">当前角色 {session.role} 仅可查看与产线触发，请登录 operator 后执行方案导入、文档保存、对话生成与参数调整。</div> : null}
          {state.mode === 'design' && previewFrame ? <section className="preview-result" aria-label="试算预览"><div><strong>独立试算预览</strong><code>{previewFrame.runId.slice(0, 12)}</code>{previewFrame.okNg !== undefined ? <span>{previewFrame.okNg ? 'OK' : 'NG'}</span> : null}{previewFrame.regionCount !== undefined ? <span>区域 {previewFrame.regionCount}</span> : null}<button type="button" onClick={() => setPreviewFrame(undefined)}>关闭</button></div>{previewFrame.frameId ? <img src={`/api/v1/frames/${encodeURIComponent(previewFrame.frameId)}`} alt="隔离预览帧" /> : <small>预览执行中，生产画面与统计保持不变</small>}</section> : null}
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
                designAuthorized={canDesign}
              />
            ) : null}
            {state.mode === 'design' && !manifest ? <div className="demo-banner"><span>演示画布</span>导入方案后可连接真实引擎，或加载规则生成的三工位页面。</div> : null}
          </div>
          {state.mode === 'design' && state.error ? <div className="edit-error" role="status">{state.error}</div> : null}
        </section>
        {state.mode === 'design' && rightOpen ? (
          <aside className="right-rail">
            <div className="right-tabs" role="tablist" aria-label="操作员工具"><button role="tab" aria-selected={activeTab === 'assistant'} className={activeTab === 'assistant' ? 'active' : ''} onClick={() => setActiveTab('assistant')}>UIAgent</button><button role="tab" aria-selected={activeTab === 'properties'} className={activeTab === 'properties' ? 'active' : ''} onClick={() => setActiveTab('properties')}>属性</button><button role="tab" aria-selected={activeTab === 'tuning'} className={activeTab === 'tuning' ? 'active' : ''} onClick={() => setActiveTab('tuning')}>在线调参</button></div>
            {activeTab === 'properties' ? (
              <div className="property-panel">
                {selected && componentName ? (
                  <>
                    <div className="selected-head"><span className="selected-icon">◇</span><div><small>选中组件</small><strong>{labelFor(componentName)}</strong></div><code>{selected.id.slice(0, 11)}</code></div>
                    <div className="property-group">
                      <h3>组件属性</h3>
                      {(['label', 'title', 'alt'] as const).some((key) => Object.hasOwn(selected, key)) ? <label>组件标题<input value={String(selected.label ?? selected.title ?? selected.alt ?? '')} onChange={(event) => applyProperty(selected.label !== undefined ? 'label' : selected.title !== undefined ? 'title' : 'alt', event.target.value)} /></label> : null}
                      {Object.entries(componentProperties).filter(([key, value]) => /color/i.test(key) && typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value)).map(([key, value]) => <label key={key}>{key}<input type="color" aria-label={`颜色 ${key}`} value={String(value)} onChange={(event) => applyProperty(key, event.target.value)} /></label>)}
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
            ) : activeTab === 'assistant' ? (
              <div className="agent-panel">
                <div className="agent-placeholder"><div className="agent-orb">✳</div><h3>UIAgent 多轮对话</h3><p>描述页面需求，生成完整页面或对当前文档做受限增量修改。</p></div>
                <div className="agent-mode-row"><label><input type="radio" name="agent-mode" checked={agentMode === 'generate'} onChange={() => setAgentMode('generate')} />生成页面</label><label><input type="radio" name="agent-mode" checked={agentMode === 'patch'} onChange={() => setAgentMode('patch')} />增量微调</label></div>
                <div className="agent-chips" aria-label="快捷需求"><button type="button" onClick={() => setAgentMessage('添加总检测数、合格数、不合格数和合格率 KPI')}>KPI 总览</button><button type="button" onClick={() => setAgentMessage('增加每个工位的实时图像和 OK/NG 状态区域')}>工位视觉</button><button type="button" onClick={() => { setAgentMode('patch'); setAgentMessage('优化当前页面的列宽和信息层级') }}>优化布局</button></div>
                <div className="agent-history" aria-live="polite">{agentHistory.map((item, index) => <div className={`agent-message ${item.role}`} key={`${item.role}-${index}`}><b>{item.role === 'user' ? '你' : 'UIAgent'}</b><span>{item.content}</span></div>)}</div>
                <textarea aria-label="UIAgent 自然语言需求" value={agentMessage} onChange={(event) => setAgentMessage(event.target.value)} placeholder="例如：把三个工位图像放到顶部，并增加合格率指标" rows={4} />
                <button type="button" className="primary wide" disabled={!schemeId || busy || !agentMessage.trim() || !canDesign} title={canDesign ? undefined : '需要 operator 角色'} onClick={() => void sendAgentMessage()}>发送并生成</button>
                {agentMeta.generationId ? <div className="agent-meta"><span>generationId <code>{agentMeta.generationId.slice(0, 12)}</code></span><span>修复轮次 {agentMeta.repairRounds ?? 0}</span><span>{agentMeta.generator === 'rules' ? '本机规则回退' : '内网模型'}</span><span>{agentMeta.validation}</span>{agentMeta.promptBytes !== undefined ? <span>提示词 {Math.ceil(agentMeta.promptBytes / 1024)} KiB</span> : null}{agentMeta.promptTokens !== undefined ? <span>输入 {agentMeta.promptTokens} tokens</span> : null}{agentMeta.modelRequests !== undefined ? <span>请求 {agentMeta.modelRequests} 轮</span> : null}</div> : null}

              </div>
            ) : (
              <OnlineTuningPanel nodes={manifest?.nodes ?? []} drafts={tuningDrafts} busy={busy} status={tuningStatus} onDraft={setTuningDraft} onApply={(node, parameter) => void applyTuningParameter(node, parameter)} onPreview={(node) => void previewTuningNode(node)} />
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
                {version.revision === state.doc.documentRevision ? <b>当前版本</b> : <button type="button" disabled={busy || !canDesign} title={canDesign ? undefined : '需要 operator 角色'} onClick={() => void rollback(version.revision)}>回滚到此版本</button>}
              </div>
            ))}
          </section>
        </div>
      ) : null}
    </main>
  )
}
