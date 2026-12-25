import type { DocumentState } from '../editor/document'
import type { JsonRecord, UiAction } from '../a2ui/catalog'
import { componentId } from '../catalog/vision/schemas'
import { createUuid } from '../utils/uuid'

export type ActionContext = {
  schemeId: string
  role: 'operator' | 'admin'
  confirm: (message: string) => boolean
  fetcher?: typeof fetch
  getActiveSurfaceId?: () => string
  getVariant?: () => 'ok' | 'ng'
  csrfToken?: string
  getSchemeRevision?: () => number
  getParameterRevision?: () => number
  refreshRevisions?: () => Promise<{
    schemeRevision: number
    parameterRevision: number
    nodes: Array<{ uuid: string; flowId: string; parameters: Array<{ key: string; writable: boolean }> }>
  } | undefined>
  setParameterRevision?: (revision: number) => void
  getSessionId?: () => string
  getLiveDataModel?: () => JsonRecord | undefined
  onPreviewAccepted?: (runId: string) => void
  onParameterAccepted?: (bindingId: string, value: unknown) => void
  getStatsEpoch?: () => number
}

function bindingExistsInManifest(binding: JsonRecord, nodes: Array<{ uuid: string; flowId: string; parameters: Array<{ key: string; writable: boolean }> }>): boolean {
  if (typeof binding.nodeId !== 'string' || typeof binding.flowId !== 'string' || typeof binding.parameterKey !== 'string') return false
  return nodes.some((node) => node.uuid === binding.nodeId
    && node.flowId === binding.flowId
    && node.parameters.some((parameter) => parameter.key === binding.parameterKey && parameter.writable))
}

export function createActionBridge(getDocument: () => DocumentState, context: ActionContext): UiAction {
  return async ({ surfaceId, componentId: source, name, context: args }) => {
    const doc = getDocument()
    const surface = doc.a2uiDocument.createSurface
    const activeSurfaceId = context.getActiveSurfaceId ? context.getActiveSurfaceId() : surface.surfaceId
    if (surfaceId !== activeSurfaceId || !componentId.safeParse(source).success) {
      throw new Error('A2UI surface or component is not active')
    }
    const component = surface.components.find((item) => item.id === source)
    if (!component) throw new Error('A2UI action source component is missing')
    const bindings = (doc.bindingSpec.actions as JsonRecord[] | undefined) ?? []
    const binding = bindings.find((item) => item.componentId === source && item.actionName === name)
    const componentAction = component[name === 'param.propose' ? 'onPropose' : name === 'param.preview' ? 'previewEnabled' : 'onReset']
    const actionEvent = typeof componentAction === 'object' && componentAction !== null ? (componentAction as JsonRecord).event : undefined
    const declaredName = typeof actionEvent === 'object' && actionEvent !== null ? (actionEvent as JsonRecord).name : undefined
    const allowedUnbound = (name === 'param.propose' && declaredName === name) || (name === 'param.preview' && component.component === 'ParamControlPanel' && component.previewEnabled === true)
    if (!binding && !allowedUnbound) throw new Error('A2UI action has no matching server binding')
    if (context.role !== 'operator') {
      throw new Error('Current role cannot run this action')
    }
    const fetcher = context.fetcher ?? fetch
    const requestHeaders = (json = true) => ({ ...(json ? { 'Content-Type': 'application/json' } : {}), ...(context.csrfToken ? { 'X-CSRF-Token': context.csrfToken } : {}) })
    if (name === 'trigger.run') {
      if (!binding) throw new Error('A2UI action has no matching server binding')
      const triggerId = args.triggerId
      const event = (component.action as JsonRecord | undefined)?.event
      const eventRecord = typeof event === 'object' && event !== null ? event as JsonRecord : undefined
      const eventContext = eventRecord?.context
      const configuredTriggerId = typeof eventContext === 'object' && eventContext !== null ? (eventContext as JsonRecord).triggerId : undefined
      if (typeof triggerId !== 'string' || !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/iu.test(triggerId) || triggerId !== configuredTriggerId) {
        throw new Error('Trigger UUID does not match its component action')
      }
      const needsConfirm = binding.confirm === true || component.confirm === true
      if (needsConfirm && !context.confirm(`确认执行 ${String(component.label ?? '事件触发')}？`)) return
      const scope = binding.scope as JsonRecord | undefined
      if (!Array.isArray(scope?.flowIds) || JSON.stringify([...scope.flowIds].sort()) !== JSON.stringify([...(component.flowIds as string[])].sort())) {
        throw new Error('Trigger scope does not match its binding')
      }
      const variant = args.variant ?? (eventContext as JsonRecord | undefined)?.variant ?? context.getVariant?.() ?? 'ok'
      if (variant !== 'ok' && variant !== 'ng') throw new Error('Unsupported simulation sample variant')
      const response = await fetcher(`/api/v1/schemes/${encodeURIComponent(context.schemeId)}/triggers/${encodeURIComponent(triggerId)}/execute`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': createUuid(), ...(context.csrfToken ? { 'X-CSRF-Token': context.csrfToken } : {}) },
        credentials: 'same-origin',
        body: JSON.stringify({ variant }),
      })
      if (!response.ok) {
        await response.text().catch(() => '')
        throw new Error(`Trigger failed with HTTP ${response.status}`)
      }
      await response.text()
      return
    }
    if (name === 'stats.clear' || name === 'engine.stop') {
      if (!context.confirm(name === 'stats.clear' ? '确认清零统计？' : '确认停止引擎？')) return
      const response = await fetcher(`/api/v1/schemes/${encodeURIComponent(context.schemeId)}/${name === 'stats.clear' ? 'stats/clear' : 'engine/stop'}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': createUuid(), ...(context.csrfToken ? { 'X-CSRF-Token': context.csrfToken } : {}) },
        credentials: 'same-origin',
        body: JSON.stringify(name === 'stats.clear' ? { expectedStatsEpoch: context.getStatsEpoch?.() ?? 0 } : { scope: 'all' }),
      })
      if (!response.ok) {
        await response.text().catch(() => '')
        throw new Error(`Action failed with HTTP ${response.status}`)
      }
      await response.text()
      return
    }
    if (name === 'param.propose' || name === 'param.reset') {
      const paramBindings = (doc.bindingSpec.paramBindings as JsonRecord[] | undefined) ?? []
      const bindingId = typeof args.bindingId === 'string' ? args.bindingId : undefined
      const binding = bindingId ? paramBindings.find((item) => item.id === bindingId && item.componentId === source) : undefined
      const revision = context.getParameterRevision?.() ?? 1
      if (name === 'param.propose') {
        if (!binding || binding.apply === 'idle-only') throw new Error('参数绑定不允许在线修改')
        let expectedSchemeRevision = context.getSchemeRevision?.() ?? doc.schemeRevision
        let expectedParameterRevision = revision
        let response: Response | undefined
        let result: { parameterRevision?: number; accepted?: JsonRecord[] } = {}
        for (let attempt = 0; attempt < 2; attempt += 1) {
          response = await fetcher(`/api/v1/schemes/${encodeURIComponent(context.schemeId)}/parameters`, {
            method: 'PATCH', headers: requestHeaders(), credentials: 'same-origin',
            body: JSON.stringify({ expectedSchemeRevision, expectedParameterRevision, changes: [{ flowId: binding.flowId, nodeId: binding.nodeId, key: binding.parameterKey, value: args.value }] }),
          })
          result = await response.json() as typeof result
          if (response.status !== 409 || attempt > 0) break
          const latest = await context.refreshRevisions?.()
          if (!latest || !bindingExistsInManifest(binding, latest.nodes)) throw new Error('方案已更新，当前参数绑定已失效，请重新加载文档')
          context.setParameterRevision?.(latest.parameterRevision)
          expectedSchemeRevision = latest.schemeRevision
          expectedParameterRevision = latest.parameterRevision
        }
        if (!response?.ok || !result.parameterRevision || !Array.isArray(result.accepted)) throw new Error(`Parameter update failed with HTTP ${response?.status ?? 409}`)
        context.setParameterRevision?.(result.parameterRevision)
        const acceptedEntry = result.accepted.find((item) => item.nodeId === binding.nodeId && item.key === binding.parameterKey)
        const committedValue = acceptedEntry && 'value' in acceptedEntry ? acceptedEntry.value : args.value
        context.onParameterAccepted?.(binding.id as string, committedValue)
        return
      }
      if (!context.confirm('确认重置参数到导入值？')) return
      const actionBinding = bindings.find((item) => item.componentId === source && item.actionName === name)
      const scope = String(args.scope ?? actionBinding?.scope ?? 'scheme')
      const target = (args.target ?? actionBinding?.target ?? {}) as JsonRecord
      let expectedSchemeRevision = context.getSchemeRevision?.() ?? doc.schemeRevision
      let expectedParameterRevision = revision
      let response: Response | undefined
      let result: { parameterRevision?: number; accepted?: JsonRecord[] } = {}
      for (let attempt = 0; attempt < 2; attempt += 1) {
        response = await fetcher(`/api/v1/schemes/${encodeURIComponent(context.schemeId)}/parameters/reset`, {
          method: 'POST', headers: requestHeaders(), credentials: 'same-origin',
          body: JSON.stringify({ bindingId, scope, target, expectedSchemeRevision, expectedParameterRevision }),
        })
        result = await response.json() as typeof result
        if (response.status !== 409 || attempt > 0) break
        const latest = await context.refreshRevisions?.()
        const resetBindings = paramBindings.filter((item) => item.componentId === source && (!bindingId || item.id === bindingId))
        if (!latest || !resetBindings.length || !resetBindings.every((item) => bindingExistsInManifest(item, latest.nodes))) {
          throw new Error('方案已更新，当前参数绑定已失效，请重新加载文档')
        }
        context.setParameterRevision?.(latest.parameterRevision)
        expectedSchemeRevision = latest.schemeRevision
        expectedParameterRevision = latest.parameterRevision
      }
      if (!response?.ok || !result.parameterRevision) throw new Error(`Parameter reset failed with HTTP ${response?.status ?? 409}`)
      context.setParameterRevision?.(result.parameterRevision)
      for (const accepted of result.accepted ?? []) {
        const targetBinding = paramBindings.find((item) => item.nodeId === accepted.nodeId && item.parameterKey === accepted.key)
        if (targetBinding && typeof targetBinding.id === 'string') context.onParameterAccepted?.(targetBinding.id, accepted.value)
      }
      return
    }
    if (name === 'param.preview') {
      if (context.role !== 'operator') throw new Error('当前角色不能运行试算预览')
      const paramBindings = (doc.bindingSpec.paramBindings as JsonRecord[] | undefined) ?? []
      const candidate = paramBindings.find((item) => item.componentId === source && item.previewable === true)
      if (!candidate || typeof candidate.flowId !== 'string' || !context.getSessionId) throw new Error('缺少可预览参数绑定或会话')
      const argDrafts = typeof args.drafts === 'object' && args.drafts !== null && !Array.isArray(args.drafts)
        ? args.drafts as JsonRecord
        : undefined
      const liveDataModel: unknown = context.getLiveDataModel?.() ?? surface.dataModel
      const resolveFrom = (rootModel: unknown, path: string): unknown => path
        .split('/')
        .filter(Boolean)
        .reduce<unknown>((current, part) => typeof current === 'object' && current !== null ? (current as JsonRecord)[part] : undefined, rootModel)
      const parameterOverrides = paramBindings
        .filter((item) => item.componentId === source && item.flowId === candidate.flowId && item.previewable === true)
        .flatMap((item) => {
          const path = typeof item.dataPath === 'string' ? item.dataPath : ''
          const draftValue = argDrafts && typeof item.id === 'string' ? argDrafts[item.id] : undefined
          const liveValue = resolveFrom(liveDataModel, path)
          const staticValue = resolveFrom(surface.dataModel, path)
          const value = draftValue !== undefined ? draftValue : (liveValue !== undefined ? liveValue : staticValue)
          if (typeof value === 'number' && !Number.isFinite(value)) return []
          return typeof item.nodeId === 'string' && typeof item.parameterKey === 'string' && value !== undefined
            ? [{ nodeId: item.nodeId, key: item.parameterKey, value }]
            : []
        })
      const response = await fetcher(`/api/v1/schemes/${encodeURIComponent(context.schemeId)}/flows/${encodeURIComponent(candidate.flowId)}/preview`, {
        method: 'POST', headers: requestHeaders(), credentials: 'same-origin',
        body: JSON.stringify({ parameterOverrides, sessionId: context.getSessionId() }),
      })
      const result = await response.json() as { previewRunId?: string }
      if (!response.ok || !result.previewRunId) throw new Error(`Preview failed with HTTP ${response.status}`)
      context.onPreviewAccepted?.(result.previewRunId)
      return
    }
    throw new Error('Action is outside the allowlist')
  }
}

export function actionContext(context: ActionContext, value: JsonRecord) {
  return { ...context, value }
}
