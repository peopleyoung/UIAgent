import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { OnlineTuningPanel, type TuningNode } from './online-tuning'

describe('online tuning controls', () => {
  it('routes parameter edits, writes and independent preview to the current flow', () => {
    const node: TuningNode = {
      uuid: 'node-1',
      flowId: 'flow-1',
      name: '区域筛选',
      parameters: [{ key: 'min_area', label: '最小面积', type: 'integer', current: 10, writable: true, previewable: true, minimum: 0, maximum: 100 }],
    }
    const onDraft = vi.fn()
    const onApply = vi.fn()
    const onPreview = vi.fn()
    const panel = render(<OnlineTuningPanel nodes={[node]} drafts={{}} busy={false} status="" onDraft={onDraft} onApply={onApply} onPreview={onPreview} />)

    fireEvent.change(screen.getByRole('spinbutton', { name: '区域筛选 最小面积' }), { target: { value: '20' } })
    expect(onDraft).toHaveBeenCalledWith(node, node.parameters[0], '20')
    panel.rerender(<OnlineTuningPanel nodes={[node]} drafts={{ 'node-1:min_area': '20' }} busy={false} status="" onDraft={onDraft} onApply={onApply} onPreview={onPreview} />)
    fireEvent.click(screen.getByRole('button', { name: '下发' }))
    fireEvent.click(screen.getByRole('button', { name: '独立试算' }))
    expect(onApply).toHaveBeenCalledWith(node, node.parameters[0])
    expect(onPreview).toHaveBeenCalledWith(node)
  })
})
