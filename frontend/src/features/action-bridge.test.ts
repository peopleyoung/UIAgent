import { describe, expect, it, vi } from 'vitest'
import { createDemoDocument } from '../editor/document'
import { createActionBridge } from './action-bridge'

describe('ActionBridge', () => {
  it('uses the current sample selection while preserving explicit action sample overrides', async () => {
    const doc = createDemoDocument()
    const trigger = doc.a2uiDocument.createSurface.components.find((component) => component.component === 'TriggerButton')!
    const eventContext = (trigger.action as { event: { context: { triggerId: string; variant?: string } } }).event.context
    doc.bindingSpec.actions = [{ componentId: trigger.id, actionName: 'trigger.run', scope: { flowIds: trigger.flowIds } }]
    let variant: 'ok' | 'ng' = 'ng'
    const fetcher = vi.fn<typeof fetch>(async () => new Response(null, { status: 202 }))
    const bridge = createActionBridge(() => doc, { schemeId: 'scheme-id', role: 'operator', confirm: () => true, fetcher, getVariant: () => variant })
    const action = { surfaceId: doc.a2uiDocument.createSurface.surfaceId, componentId: trigger.id, name: 'trigger.run', context: { triggerId: eventContext.triggerId } }

    await bridge(action)
    variant = 'ok'
    await bridge(action)
    await bridge({ ...action, context: { ...action.context, variant: 'ng' } })
    eventContext.variant = 'ng'
    await bridge(action)
    await bridge({ ...action, context: { ...action.context, variant: 'ok' } })
    expect(fetcher.mock.calls.map(([, options]) => JSON.parse(String(options?.body)))).toEqual([
      { variant: 'ng' }, { variant: 'ok' }, { variant: 'ng' }, { variant: 'ng' }, { variant: 'ok' },
    ])
  })

  it.each([
    [undefined, true, false, 1, 0],
    [undefined, true, true, 1, 1],
    [false, true, false, 1, 0],
    [false, true, true, 1, 1],
    [true, false, false, 1, 0],
  ])('honors component confirm %s, binding confirm %s and user choice %s', async (componentConfirm, bindingConfirm, accepted, prompts, requests) => {
    const doc = createDemoDocument()
    const trigger = doc.a2uiDocument.createSurface.components.find((component) => component.component === 'TriggerButton')!
    trigger.confirm = componentConfirm
    const context = (trigger.action as { event: { context: { triggerId: string } } }).event.context
    doc.bindingSpec.actions = [{ componentId: trigger.id, actionName: 'trigger.run', confirm: bindingConfirm, scope: { flowIds: trigger.flowIds } }]
    const confirm = vi.fn(() => accepted)
    const fetcher = vi.fn<typeof fetch>(async () => new Response(null, { status: 202 }))
    const bridge = createActionBridge(() => doc, { schemeId: 'scheme-id', role: 'operator', confirm, fetcher })
    await bridge({ surfaceId: doc.a2uiDocument.createSurface.surfaceId, componentId: trigger.id, name: 'trigger.run', context })
    expect(confirm).toHaveBeenCalledTimes(prompts)
    expect(fetcher).toHaveBeenCalledTimes(requests)
  })

  it('dispatches only a bound trigger UUID and leaves the A2UI model unchanged', async () => {
    const doc = createDemoDocument()
    const trigger = doc.a2uiDocument.createSurface.components.find((component) => component.component === 'TriggerButton')!
    const triggerId = (((trigger.action as { event: { context: { triggerId: string } } }).event).context).triggerId
    doc.bindingSpec.actions = [
      { componentId: trigger.id, actionName: 'trigger.run', scope: { flowIds: trigger.flowIds } },
      { componentId: trigger.id, actionName: 'engine.stop', scope: { flowIds: trigger.flowIds } },
    ]
    const fetcher = vi.fn<typeof fetch>(async () => new Response(null, { status: 202 }))
    const confirm = vi.fn(() => true)
    const activeId = '00000000-0000-4000-8000-000000000123'
    const bridge = createActionBridge(() => doc, {
      schemeId: 'scheme-id',
      role: 'designer',
      confirm,
      fetcher,
      getActiveSurfaceId: () => activeId,
    })
    const before = JSON.stringify(doc.a2uiDocument.createSurface.dataModel)

    await bridge({ surfaceId: activeId, componentId: trigger.id, name: 'trigger.run', context: { triggerId } })
    await bridge({ surfaceId: activeId, componentId: trigger.id, name: 'engine.stop', context: {} })

    expect(fetcher).toHaveBeenCalledTimes(2)
    expect(fetcher.mock.calls[0]?.[0]).toBe(`/api/v1/schemes/scheme-id/triggers/${triggerId}/execute`)
    expect(fetcher.mock.calls[1]?.[0]).toBe('/api/v1/schemes/scheme-id/engine/stop')
    expect(confirm).toHaveBeenCalledTimes(2)
    expect(JSON.stringify(doc.a2uiDocument.createSurface.dataModel)).toBe(before)
  })

  it('rejects stale surfaces, unbound components, mismatched UUIDs and viewer actions', async () => {
    const doc = createDemoDocument()
    const trigger = doc.a2uiDocument.createSurface.components.find((component) => component.component === 'TriggerButton')!
    doc.bindingSpec.actions = [{ componentId: trigger.id, actionName: 'trigger.run', scope: { flowIds: trigger.flowIds } }]
    const bridge = createActionBridge(() => doc, { schemeId: 'scheme-id', role: 'operator', confirm: () => true, fetcher: vi.fn<typeof fetch>(async () => new Response(null, { status: 204 })) })
    const action = { surfaceId: doc.a2uiDocument.createSurface.surfaceId, componentId: trigger.id, name: 'trigger.run', context: { triggerId: '00000000-0000-4000-8000-000000000000' } }

    await expect(bridge({ ...action, surfaceId: 'stale-surface' })).rejects.toThrow('not active')
    await expect(bridge({ ...action, componentId: 'not-present' })).rejects.toThrow('not active')
    await expect(bridge(action)).rejects.toThrow('does not match')
    const viewerBridge = createActionBridge(() => doc, { schemeId: 'scheme-id', role: 'viewer', confirm: () => true })
    await expect(viewerBridge(action)).rejects.toThrow('Current role cannot run this action')
  })
})
