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
    const triggerResp = new Response(null, { status: 202 })
    const stopResp = new Response(null, { status: 204 })
    const triggerTextSpy = vi.spyOn(triggerResp, 'text')
    const stopTextSpy = vi.spyOn(stopResp, 'text')
    const fetcher = vi.fn<typeof fetch>(async (input) => (String(input).endsWith('/engine/stop') ? stopResp : triggerResp))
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
    expect(triggerTextSpy).toHaveBeenCalledTimes(1)
    expect(stopTextSpy).toHaveBeenCalledTimes(1)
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

  it('submits a declared parameter proposal from a value control without an action-list entry', async () => {
    const doc = createDemoDocument()
    const panel = doc.a2uiDocument.createSurface.components.find((component) => component.component === 'ParamControlPanel')!
    const binding = {
      id: '00000000-0000-4000-8000-000000000002',
      componentId: panel.id,
      flowId: '00000000-0000-4000-8000-000000000003',
      nodeId: '00000000-0000-4000-8000-000000000004',
      parameterKey: 'threshold',
      valueType: 'integer',
      role: 'designer',
      apply: 'next-run',
      previewable: true,
    }
    doc.bindingSpec.paramBindings = [binding]
    panel.onPropose = { event: { name: 'param.propose' } }
    const fetcher = vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ parameterRevision: 2, accepted: [] }), { status: 200 }))
    const bridge = createActionBridge(() => doc, {
      schemeId: 'scheme-id', role: 'designer', confirm: () => true, fetcher,
      getSchemeRevision: () => 1, getParameterRevision: () => 1,
      setParameterRevision: vi.fn(), csrfToken: 'csrf-token',
    })
    await bridge({ surfaceId: doc.a2uiDocument.createSurface.surfaceId, componentId: panel.id, name: 'param.propose', context: { bindingId: binding.id, value: 145 } })
    expect(fetcher).toHaveBeenCalledWith('/api/v1/schemes/scheme-id/parameters', expect.objectContaining({
      method: 'PATCH', credentials: 'same-origin',
      body: JSON.stringify({ expectedSchemeRevision: 1, expectedParameterRevision: 1, changes: [{ flowId: binding.flowId, nodeId: binding.nodeId, key: binding.parameterKey, value: 145 }] }),
    }))
  })

  it('writes back server-normalized parameter value, confirms param.reset, and reads live drafts in param.preview', async () => {
    const doc = createDemoDocument()
    const panel = doc.a2uiDocument.createSurface.components.find((component) => component.component === 'ParamControlPanel')!
    const binding = {
      id: '00000000-0000-4000-8000-000000000012',
      componentId: panel.id,
      flowId: '00000000-0000-4000-8000-000000000013',
      nodeId: '00000000-0000-4000-8000-000000000014',
      parameterKey: 'threshold',
      dataPath: '/parameters/00000000-0000-4000-8000-000000000012',
      valueType: 'integer',
      role: 'designer',
      apply: 'next-run',
      previewable: true,
    }
    doc.bindingSpec.paramBindings = [binding]
    doc.bindingSpec.actions = [{ componentId: panel.id, actionName: 'param.reset', scope: { role: 'designer' } }]
    doc.a2uiDocument.createSurface.dataModel = { parameters: { [binding.id]: 100 } }
    panel.previewEnabled = true
    panel.onPropose = { event: { name: 'param.propose' } }
    panel.onReset = { event: { name: 'param.reset', context: { scope: 'scheme' } } }

    const acceptedCalls: [string, unknown][] = []
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      if (String(url).endsWith('/parameters')) {
        return new Response(JSON.stringify({ parameterRevision: 2, accepted: [{ nodeId: binding.nodeId, key: binding.parameterKey, value: 146 }] }), { status: 200 })
      }
      if (String(url).endsWith('/parameters/reset')) {
        return new Response(JSON.stringify({ parameterRevision: 3, accepted: [{ nodeId: binding.nodeId, key: binding.parameterKey, value: 100 }] }), { status: 200 })
      }
      return new Response(JSON.stringify({ previewRunId: 'prev-run-1' }), { status: 202 })
    })
    const confirm = vi.fn(() => false)
    const bridge = createActionBridge(() => doc, {
      schemeId: 'scheme-id',
      role: 'designer',
      confirm,
      fetcher,
      getSchemeRevision: () => 1,
      getParameterRevision: () => 1,
      setParameterRevision: vi.fn(),
      getSessionId: () => 'sess-1',
      getLiveDataModel: () => ({ parameters: { [binding.id]: 135 } }),
      onParameterAccepted: (id, value) => acceptedCalls.push([id, value]),
      onPreviewAccepted: vi.fn(),
      csrfToken: 'csrf-token',
    })

    // R2-H8: param.propose writes back server-normalized value (146) rather than raw args.value (145)
    await bridge({ surfaceId: doc.a2uiDocument.createSurface.surfaceId, componentId: panel.id, name: 'param.propose', context: { bindingId: binding.id, value: 145 } })
    expect(acceptedCalls).toEqual([[binding.id, 146]])

    // R2-H8: param.reset aborts when user declines confirmation
    await bridge({ surfaceId: doc.a2uiDocument.createSurface.surfaceId, componentId: panel.id, name: 'param.reset', context: { scope: 'scheme' } })
    expect(confirm).toHaveBeenCalledTimes(1)
    expect(fetcher).toHaveBeenCalledTimes(1)

    // R2-B2: param.preview prefers drafts -> live dataModel -> static dataModel
    await bridge({ surfaceId: doc.a2uiDocument.createSurface.surfaceId, componentId: panel.id, name: 'param.preview', context: { drafts: { [binding.id]: 188 } } })
    expect(JSON.parse(String(fetcher.mock.calls[1]?.[1]?.body))).toEqual({
      parameterOverrides: [{ nodeId: binding.nodeId, key: binding.parameterKey, value: 188 }],
      sessionId: 'sess-1',
    })

    await bridge({ surfaceId: doc.a2uiDocument.createSurface.surfaceId, componentId: panel.id, name: 'param.preview', context: {} })
    expect(JSON.parse(String(fetcher.mock.calls[2]?.[1]?.body))).toEqual({
      parameterOverrides: [{ nodeId: binding.nodeId, key: binding.parameterKey, value: 135 }],
      sessionId: 'sess-1',
    })
  })
})
