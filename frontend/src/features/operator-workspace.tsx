import type { SessionInfo } from './auth'

type OperatorWorkspaceHeaderProps = {
  session: SessionInfo
  mode: 'design' | 'production'
  status: string
  flowCount: number
  hasScheme: boolean
  busy: boolean
  sampleVariant: 'ok' | 'ng'
  retryId: string
  runtimeStatus: string
  canUndo: boolean
  canRedo: boolean
  leftOpen: boolean
  rightOpen: boolean
  onSampleChange: (value: 'ok' | 'ng') => void
  onRetryIdChange: (value: string) => void
  onToggleLeft: () => void
  onToggleRight: () => void
  onImportScheme: (file: File) => void
  onOpenDefault: () => void
  onUndo: () => void
  onRedo: () => void
  onSave: () => void
  onVersions: () => void
  onImportTemplate: (file: File) => void
  onExportTemplate: () => void
  onExportScheme: () => void
  onClearStatistics: () => void
  onRetryCommunication: () => void
  onLoadRuntimeSettings: () => void
  onExecuteAll: () => void
  onToggleMode: () => void
  onLogout: () => void
}

export function OperatorWorkspaceHeader(props: OperatorWorkspaceHeaderProps) {
  const {
    session, mode, status, flowCount, hasScheme, busy, sampleVariant, retryId, runtimeStatus,
    canUndo, canRedo, leftOpen, rightOpen, onSampleChange, onRetryIdChange, onToggleLeft,
    onToggleRight, onImportScheme, onOpenDefault, onUndo, onRedo, onSave, onVersions,
    onImportTemplate, onExportTemplate, onExportScheme, onClearStatistics,
    onRetryCommunication, onLoadRuntimeSettings, onExecuteAll, onToggleMode, onLogout,
  } = props

  return (
    <header className="operator-topbar">
      <a className="operator-brand" href="#home" aria-label="UIAgent 操作员工作台">
        <span className="brand-mark">UI</span>
        <span><strong>UIAgent</strong><small>{mode === 'design' ? '编排工作台' : '产线实时监控'}</small></span>
      </a>
      <div className="operator-scheme-status" role="status">
        <i className={hasScheme ? 'online' : ''} />
        <strong>{hasScheme ? `${flowCount} 个 Flow` : '未载入方案'}</strong>
        <span title={status}>{status}</span>
      </div>
      <label className="operator-sample-picker">样本
        <select aria-label="仿真样本" value={sampleVariant} onChange={(event) => onSampleChange(event.target.value === 'ng' ? 'ng' : 'ok')}>
          <option value="ok">OK 正常</option>
          <option value="ng">NG 缺陷</option>
        </select>
      </label>
      {mode === 'design' ? (
        <>
          <button type="button" className="operator-import-button" disabled={busy} onClick={() => document.getElementById('operator-scheme-file')?.click()}>导入方案</button>
          <input id="operator-scheme-file" className="file-input-hidden" aria-label="导入方案文件" type="file" accept=".improject,application/json" disabled={busy} onChange={(event) => { const file = event.target.files?.[0]; if (file) onImportScheme(file); event.currentTarget.value = '' }} />
          <button type="button" className="operator-primary" disabled={busy || !hasScheme} onClick={onExecuteAll}>触发检测</button>
          <button type="button" className="operator-primary" disabled={busy || !hasScheme} onClick={onSave}>保存版本</button>
          <details className="operator-more">
            <summary>更多</summary>
            <div className="operator-more-menu">
              <button type="button" disabled={busy || !hasScheme} onClick={onOpenDefault}>加载默认页面</button>
              <button type="button" disabled={busy || !hasScheme} onClick={onVersions}>模板与历史 / 版本回滚</button>
              <button type="button" disabled={busy} onClick={() => document.getElementById('operator-template-file')?.click()}>导入 .imui.json</button>
              <input id="operator-template-file" className="file-input-hidden" type="file" accept=".imui.json,application/json" disabled={busy} onChange={(event) => { const file = event.target.files?.[0]; if (file) onImportTemplate(file); event.currentTarget.value = '' }} />
              <button type="button" disabled={busy} onClick={onExportTemplate}>导出 .imui.json</button>
              <button type="button" disabled={busy || !hasScheme} onClick={onExportScheme}>导出 .improject</button>
              <div className="operator-more-separator" />
              <button type="button" disabled={!canUndo || busy} onClick={onUndo}>撤销</button>
              <button type="button" disabled={!canRedo || busy} onClick={onRedo}>重做</button>
              <label>重试报文 ID<input aria-label="重试报文 ID" value={retryId} onChange={(event) => onRetryIdChange(event.target.value)} placeholder="报文 ID" /></label>
              <button type="button" disabled={!hasScheme || !retryId.trim() || busy} onClick={onRetryCommunication}>通信重发</button>
              <button type="button" disabled={!hasScheme || busy} onClick={onLoadRuntimeSettings}>查看运行设置</button>
              <button type="button" disabled={!hasScheme || busy} onClick={onClearStatistics}>清零统计</button>
            </div>
          </details>
          <button type="button" className="operator-rail-toggle" onClick={onToggleLeft} aria-label={leftOpen ? '收起方案结构面板' : '展开方案结构面板'}>结构</button>
          <button type="button" className="operator-rail-toggle" onClick={onToggleRight} aria-label={rightOpen ? '收起右侧工具面板' : '展开右侧工具面板'}>工具</button>
        </>
      ) : (
        <div className="operator-production-tools" aria-label="产线全局操作">
          <button type="button" className="operator-primary" disabled={busy || !hasScheme} onClick={onExecuteAll}>全局执行</button>
          <button type="button" disabled={busy || !hasScheme} onClick={onClearStatistics}>清零统计</button>
          <label>报文<input aria-label="产线重试报文 ID" value={retryId} onChange={(event) => onRetryIdChange(event.target.value)} placeholder="报文 ID" /></label>
          <button type="button" disabled={busy || !hasScheme || !retryId.trim()} onClick={onRetryCommunication}>TCP 重试</button>
          <span className="operator-tcp-status" role="status">TCP · {runtimeStatus || '状态待查询'}</span>
          <button type="button" disabled={busy || !hasScheme} onClick={onLoadRuntimeSettings}>刷新状态</button>
        </div>
      )}
      <button type="button" className="operator-mode-button" onClick={onToggleMode}>{mode === 'design' ? '进入产线' : '返回编排'}</button>
      <div className="operator-identity"><span className="identity-dot" />{session.displayName || session.username}<small>操作员</small></div>
      <button type="button" className="operator-logout" onClick={onLogout} aria-label="退出登录" title="退出登录">↪</button>
    </header>
  )
}
