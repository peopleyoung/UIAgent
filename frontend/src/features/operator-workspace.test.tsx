import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { OperatorWorkspaceHeader } from './operator-workspace'
import type { SessionInfo } from './auth'

const session: SessionInfo = {
  username: 'line-user',
  displayName: 'Line Operator',
  role: 'operator',
  sessionId: 'line-session',
  csrfToken: 'line-csrf',
  expiresAt: '2099-01-01T00:00:00Z',
}

describe('operator workspace header', () => {
  it('keeps secondary workflow actions inside the More menu and dispatches selected actions', () => {
    const onOpenDefault = vi.fn()
    const onExportTemplate = vi.fn()
    const onToggleMode = vi.fn()
    render(
      <OperatorWorkspaceHeader
        session={session}
        mode="design"
        status="v3 · Ready"
        flowCount={3}
        hasScheme
        busy={false}
        sampleVariant="ok"
        retryId=""
        runtimeStatus="TCP listening"
        canUndo
        canRedo
        leftOpen
        rightOpen
        onSampleChange={vi.fn()}
        onRetryIdChange={vi.fn()}
        onToggleLeft={vi.fn()}
        onToggleRight={vi.fn()}
        onImportScheme={vi.fn()}
        onOpenDefault={onOpenDefault}
        onUndo={vi.fn()}
        onRedo={vi.fn()}
        onSave={vi.fn()}
        onVersions={vi.fn()}
        onImportTemplate={vi.fn()}
        onExportTemplate={onExportTemplate}
        onExportScheme={vi.fn()}
        onClearStatistics={vi.fn()}
        onRetryCommunication={vi.fn()}
        onLoadRuntimeSettings={vi.fn()}
        onExecuteAll={vi.fn()}
        onToggleMode={onToggleMode}
        onLogout={vi.fn()}
      />,
    )

    expect((screen.getByRole('button', { name: '触发检测' }) as HTMLButtonElement).disabled).toBe(false)
    expect((screen.getByRole('button', { name: '保存版本' }) as HTMLButtonElement).disabled).toBe(false)
    const defaultAction = screen.getByRole('button', { name: '加载默认页面' })
    expect(defaultAction.closest('details')?.open).toBe(false)
    fireEvent.click(screen.getByText('更多'))
    expect(defaultAction.closest('details')?.open).toBe(true)
    fireEvent.click(defaultAction)
    fireEvent.click(screen.getByRole('button', { name: '导出 .imui.json' }))
    fireEvent.click(screen.getByRole('button', { name: '进入产线' }))

    expect(onOpenDefault).toHaveBeenCalledOnce()
    expect(onExportTemplate).toHaveBeenCalledOnce()
    expect(onToggleMode).toHaveBeenCalledOnce()
  })
})
