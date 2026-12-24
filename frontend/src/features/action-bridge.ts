import type { DocumentState } from '../editor/document'
import type { JsonRecord, UiAction } from '../a2ui/catalog'
import { componentId } from '../catalog/vision/schemas'

export type ActionContext = {
  schemeId: string
  role: 'operator' | 'designer' | 'viewer'
  confirm: (message: string) => boolean
  fetcher?: typeof fetch
  getActiveSurfaceId?: () => string
  getVariant?: () => 'ok' | 'ng'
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
    if (!binding) throw new Error('A2UI action has no matching server binding')
    if (context.role === 'viewer' || (name !== 'trigger.run' && context.role !== 'designer')) {
      throw new Error('Current role cannot run this action')
    }
    const fetcher = context.fetcher ?? fetch
    if (name === 'trigger.run') {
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
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': crypto.randomUUID() },
        body: JSON.stringify({ variant }),
      })
      if (!response.ok) throw new Error(`Trigger failed with HTTP ${response.status}`)
      return
    }
    if (name === 'stats.clear' || name === 'engine.stop') {
      if (!context.confirm(name === 'stats.clear' ? '确认清零统计？' : '确认停止引擎？')) return
      const response = await fetcher(`/api/v1/schemes/${encodeURIComponent(context.schemeId)}/${name === 'stats.clear' ? 'stats/clear' : 'engine/stop'}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': crypto.randomUUID() },
        body: JSON.stringify(name === 'stats.clear' ? { expectedStatsEpoch: 0 } : { scope: 'all' }),
      })
      if (!response.ok) throw new Error(`Action failed with HTTP ${response.status}`)
      return
    }
    if (name === 'param.propose' || name === 'param.reset') {
      throw new Error('在线参数修订接入 M3。此动作未直接修改 A2UI DataModel。')
    }
    throw new Error('Action is outside the allowlist')
  }
}

export function actionContext(context: ActionContext, value: JsonRecord) {
  return { ...context, value }
}
