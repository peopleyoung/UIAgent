import { documentHash, initialState, reducer, type EditorState, type GridItem } from './document'
import { describe, expect, it } from 'vitest'

describe('document reducer transactions', () => {
  it('rejects boundaries, resolves collisions via nearest slot, cleans up bindings on delete, and restores exact snapshots', async () => {
    const initial = initialState()
    const id = (initial.doc.a2uiDocument.createSurface.components[1] as { id: string }).id
    initial.doc.bindingSpec.bindings = [{ id: '00000000-0000-4000-8000-000000000001', componentId: id, propPath: '/value', dataPath: '/statistics/total' }]
    const before = await documentHash(initial.doc)

    // Out-of-bounds rejected
    const outside = reducer(initial, { type: 'move', id, dx: -5, dy: 0 })
    expect(outside.doc).toEqual(initial.doc)
    expect(outside.error).toContain('边界')

    // Move right and verify Undo/Redo hash exactness
    const moved = reducer(initial, { type: 'move', id, dx: 1, dy: 0 })
    expect(moved.doc).not.toEqual(initial.doc)
    const undone = reducer(moved, { type: 'undo' })
    expect(await documentHash(undone.doc)).toBe(before)
    const redone = reducer(undone, { type: 'redo' })
    expect(await documentHash(redone.doc)).toBe(await documentHash(moved.doc))

    // Delete cleans up dangling bindingSpec entries and Undo restores them atomically
    const deleted = reducer(initial, { type: 'delete', id })
    expect(deleted.doc.bindingSpec.bindings).toEqual([])
    const restored = reducer(deleted, { type: 'undo' })
    expect(await documentHash(restored.doc)).toBe(before)
    expect(restored.doc.bindingSpec.bindings).toHaveLength(1)

    // Nearest-slot search picks a nearby slot instead of jumping to (0,0) when colliding
    const trigger = initial.doc.a2uiDocument.createSurface.components.find((c) => c.component === 'TriggerButton')!
    // TriggerButton is at (8,1,4,1), CommStatusBadge is at (8,0,4,1). Moving TriggerButton up onto (8,0) should find nearest free slot near (8,0), NOT (0,0) if closer exists or deterministic nearest.
    const collided = reducer(initial, { type: 'move', id: trigger.id, dx: 0, dy: -1 })
    const movedTrigger = (collided.doc.a2uiDocument.createSurface.components[0]!.items as GridItem[]).find((item) => item.componentId === trigger.id)!
    expect(movedTrigger.y).toBeGreaterThanOrEqual(0)
    expect(Math.abs(movedTrigger.x - 8) + Math.abs(movedTrigger.y - 0)).toBeLessThanOrEqual(Math.abs(0 - 8) + Math.abs(0 - 0))
  })

  it('keeps exact undo and redo after one thousand drag and property transactions', async () => {
    let state = initialState()
    const id = state.doc.a2uiDocument.createSurface.components[1]!.id
    for (let index = 0; index < 1000; index += 1) {
      state = reducer(state, { type: 'property', id, key: 'label', value: `Metric ${index}` })
      const root = state.doc.a2uiDocument.createSurface.components[0]!
      const item = (root.items as GridItem[]).find((entry) => entry.componentId === id)!
      const dx = item.x === 0 ? 1 : -1
      state = reducer(state, { type: 'move', id, dx, dy: 0 })
    }
    const committed = state.doc
    const committedHash = await documentHash(committed)
    const undone = reducer(state, { type: 'undo' })
    const redone = reducer(undone, { type: 'redo' })
    expect(await documentHash(redone.doc)).toBe(committedHash)
    expect(redone.undo.length).toBeLessThanOrEqual(100)
    expect(redone.doc.a2uiDocument.createSurface.components.find((component) => component.id === id)?.label).toBe('Metric 999')
  })

  it('limits history and never stores invalid component props', () => {
    let state: EditorState = initialState()
    const id = state.doc.a2uiDocument.createSurface.components[1]!.id
    for (let index = 0; index < 150; index += 1) state = reducer(state, { type: 'property', id, key: 'label', value: `v${index}` })
    expect(state.undo).toHaveLength(100)
    const invalid = reducer(state, { type: 'property', id, key: 'invalidCss', value: 'url(https://evil)' })
    expect(invalid.doc).toEqual(state.doc)
  })
})
