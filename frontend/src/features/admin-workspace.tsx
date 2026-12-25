import { useEffect, useState } from 'react'
import type { SessionInfo } from './auth'

type Account = {
  id: number
  username: string
  displayName: string
  role: 'admin' | 'operator'
  enabled: boolean
  lastLoginAt?: string | null
  isBootstrap?: boolean
}
type Gateway = { configured: boolean; source?: string; baseUrl?: string; baseUrlDisplay?: string; model?: string; allowedHosts?: string[]; apiKeyConfigured?: boolean; revision?: number; configError?: { code: string; message: string } | null }
type AdminProps = { session: SessionInfo; apiFetch: (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>; onLogout: () => Promise<void> }

const formatDate = (value?: string | null) => value ? new Date(value).toLocaleString() : '从未登录'

export function AdminWorkspace({ session, apiFetch, onLogout }: AdminProps) {
  const [page, setPage] = useState<'accounts' | 'gateway'>('accounts')
  const [accounts, setAccounts] = useState<Account[]>([])
  const [gateway, setGateway] = useState<Gateway>({ configured: false })
  const [form, setForm] = useState({ username: '', displayName: '', role: 'operator' as Account['role'], password: '' })
  const [editing, setEditing] = useState<Account | null>(null)
  const [editForm, setEditForm] = useState({ displayName: '', role: 'operator' as Account['role'] })
  const [gatewayForm, setGatewayForm] = useState({ baseUrl: '', model: '', apiKey: '', allowedHosts: '' })
  const [dialog, setDialog] = useState(false)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')

  const loadAccounts = async () => {
    const response = await apiFetch('/api/v1/admin/users')
    if (!response.ok) return setNotice('账户列表加载失败')
    const data = await response.json() as { items?: Account[] }
    setAccounts(Array.isArray(data.items) ? data.items : [])
  }
  const loadGateway = async () => {
    const response = await apiFetch('/api/v1/agent/gateway/status')
    if (response.ok) {
      const data = await response.json() as Gateway
      setGateway(data)
      setGatewayForm((value) => ({
        ...value,
        baseUrl: data.baseUrl ?? '',
        model: data.model ?? '',
        allowedHosts: data.allowedHosts?.join(', ') ?? '',
      }))
    }
  }
  useEffect(() => { void loadAccounts(); void loadGateway() }, [])

  const createAccount = async () => {
    setBusy(true)
    try {
      const response = await apiFetch('/api/v1/admin/users', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(form) })
      const data = await response.json() as Account & { error?: { message?: string } }
      if (!response.ok) { setNotice(data.error?.message ?? '账户创建失败'); return }
      setDialog(false); setForm({ username: '', displayName: '', role: 'operator', password: '' }); setNotice(`已创建 ${data.username}`); await loadAccounts()
    } finally { setBusy(false) }
  }
  const updateAccount = async (account: Account, patch: Record<string, unknown>) => {
    setBusy(true)
    try {
      const response = await apiFetch(`/api/v1/admin/users/${account.id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch) })
      const data = await response.json().catch(() => ({})) as { error?: { code?: string; message?: string } }
      const errorMessage = data.error?.code === 'ACCOUNT_INVALID' && /last enabled administrator/i.test(data.error.message ?? '')
        ? '至少需要保留一个启用的管理员账号'
        : data.error?.message ?? '账户更新失败'
      setNotice(response.ok ? `已更新 ${account.username}` : errorMessage)
      if (response.ok) {
        if (account.username === session.username && (patch.password !== undefined || (patch.role !== undefined && patch.role !== 'admin'))) {
          await onLogout()
          return
        }
        await loadAccounts()
      }
    } finally { setBusy(false) }
  }
  const resetPassword = (account: Account) => {
    const password = window.prompt(`为 ${account.username} 设置新密码`)
    if (password) void updateAccount(account, { password })
  }
  const removeAccount = (account: Account) => {
    if (!window.confirm(`确认删除 ${account.username}？`)) return
    void (async () => {
      setBusy(true)
      try {
        const response = await apiFetch(`/api/v1/admin/users/${account.id}`, { method: 'DELETE' })
        setNotice(response.ok ? `已删除 ${account.username}` : '账户删除失败')
        if (response.ok) await loadAccounts()
      } finally { setBusy(false) }
    })()
  }
  const saveGateway = async () => {
    setBusy(true)
    try {
      const response = await apiFetch('/api/v1/agent/gateway', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...gatewayForm, allowedHosts: gatewayForm.allowedHosts.split(',').map((item) => item.trim()).filter(Boolean) }) })
      const data = await response.json() as Gateway & { error?: { message?: string } }
      setNotice(response.ok ? '大模型配置已保存并热生效，API Key 不会回显' : data.error?.message ?? '网关配置失败')
      if (response.ok) { setGateway(data); setGatewayForm((value) => ({ ...value, apiKey: '' })) }
    } finally { setBusy(false) }
  }
  const testGateway = async () => {
    setBusy(true)
    try {
      const response = await apiFetch('/api/v1/agent/gateway/test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...gatewayForm, allowedHosts: gatewayForm.allowedHosts.split(',').map((item) => item.trim()).filter(Boolean) }) })
      const data = await response.json() as { reachable?: boolean; latencyMs?: number; errorCode?: string; error?: { message?: string } }
      setNotice(response.ok && data.reachable ? `网关连通 · ${data.latencyMs ?? 0} ms` : data.error?.message ?? `网关不可达 · ${data.errorCode ?? response.status}`)
    } finally { setBusy(false) }
  }
  const clearGateway = async () => {
    setBusy(true)
    try {
      const response = await apiFetch('/api/v1/agent/gateway', { method: 'DELETE' })
      if (response.status === 204) await response.text()
      setNotice(response.ok ? '已清除热配置，回退本地规则' : '网关清除失败')
      if (response.ok) {
        setGateway({ configured: false })
        setGatewayForm({ baseUrl: '', model: '', apiKey: '', allowedHosts: '' })
      }
    } finally { setBusy(false) }
  }

  return (
    <main className="console admin-console">
      <nav className="icon-rail" aria-label="管理员导航">
        <div className="rail-logo">UI</div>
        <button className={page === 'accounts' ? 'rail-icon active' : 'rail-icon'} onClick={() => setPage('accounts')} aria-label="账户管理" title="账户管理">♙<span>账户</span></button>
        <button className={page === 'gateway' ? 'rail-icon active' : 'rail-icon'} onClick={() => setPage('gateway')} aria-label="大模型配置" title="大模型配置">◈<span>模型</span></button>
        <div className="rail-spacer" />
        <button className="rail-icon" onClick={() => void onLogout()} aria-label="退出登录" title="退出登录">↪<span>退出</span></button>
      </nav>
      <section className="console-main">
        <header className="console-topbar"><div><span className="eyebrow">ADMIN CONTROL</span><h1>{page === 'accounts' ? '账户与权限' : '大模型网关'}</h1></div><div className="identity-badge"><span className="identity-dot admin" />{session.displayName || session.username}<small>管理员 · {session.username}</small></div></header>
        {notice ? <div className="toast" role="status">{notice}</div> : null}
        {page === 'gateway' && gateway.configError ? <div className="edit-error gateway-config-error" role="alert"><strong>环境网关配置未启用 · {gateway.configError.code}</strong><span>{gateway.configError.message}</span></div> : null}
        {page === 'accounts' ? (
          <section className="admin-page"><div className="page-intro"><div><h2>账户目录</h2><p>仅管理员可管理账号。密码使用加盐 scrypt 保存；角色由数据库账户决定。</p></div><button className="accent-button" onClick={() => setDialog(true)}>＋ 新建账户</button></div>
            <div className="account-table-wrap"><table className="account-table"><caption className="sr-only">UIAgent 账户列表</caption><thead><tr><th>用户名</th><th>显示名</th><th>角色</th><th>启用状态</th><th>最近登录</th><th>操作</th></tr></thead><tbody>{accounts.map((account) => <tr key={account.id}><td><strong>{account.username}</strong>{account.isBootstrap ? <em>引导管理员</em> : null}</td><td>{account.displayName}</td><td><span className={`role-badge ${account.role}`}>{account.role === 'admin' ? '管理员' : '操作员'}</span></td><td><button className={`status-toggle ${account.enabled ? 'enabled' : ''}`} disabled={busy || account.username === session.username} onClick={() => void updateAccount(account, { enabled: !account.enabled })} aria-label={`${account.username} ${account.enabled ? '停用' : '启用'}`}>{account.enabled ? '● 启用' : '○ 停用'}</button></td><td>{formatDate(account.lastLoginAt)}</td><td><div className="row-actions"><button onClick={() => { setEditing(account); setEditForm({ displayName: account.displayName, role: account.role }) }}>编辑</button><button onClick={() => resetPassword(account)}>重置密码</button><button className="danger-button" disabled={account.username === session.username} onClick={() => removeAccount(account)}>删除</button></div></td></tr>)}</tbody></table>{!accounts.length ? <div className="empty-state">暂无账户</div> : null}</div>
            <p className="permission-note">权限边界：管理员管理账户与网关配置；操作员使用视觉方案、文档、UIAgent、在线调参和产线执行。停用、改密或改角色会立即撤销该账户的会话。</p>
          </section>
        ) : (
          <section className="gateway-page"><div className="page-intro"><div><h2>内网大模型配置</h2><p>配置仅用于 UIAgent 生成链路。允许主机 / CIDR 与 SSRF 白名单同时生效。</p></div><span className={`gateway-state ${gateway.configured ? 'ready' : ''}`}>{gateway.configured ? `已配置 · ${gateway.source ?? 'memory'}` : '使用本地规则回退'}</span></div><div className="gateway-form"><label>Base URL<input value={gatewayForm.baseUrl} onChange={(event) => setGatewayForm((value) => ({ ...value, baseUrl: event.target.value }))} placeholder="https://llm.intranet.example/v1" /></label><label>Model<input value={gatewayForm.model} onChange={(event) => setGatewayForm((value) => ({ ...value, model: event.target.value }))} placeholder="模型名称" /></label><label>API Key<input type="password" autoComplete="off" value={gatewayForm.apiKey} onChange={(event) => setGatewayForm((value) => ({ ...value, apiKey: event.target.value }))} placeholder="仅本次请求使用，不回显" /></label><label>允许主机 / CIDR<input value={gatewayForm.allowedHosts} onChange={(event) => setGatewayForm((value) => ({ ...value, allowedHosts: event.target.value }))} placeholder="host.example, 10.0.0.0/8" /></label></div><div className="gateway-result" role="status"><strong>{gateway.configured ? '网关已热生效' : '等待配置'}</strong><span>{gateway.baseUrlDisplay ?? '未设置 Base URL'} · {gateway.model ?? '未设置模型'}</span></div><div className="page-actions"><button disabled={busy} onClick={() => void testGateway()}>测试连通性</button><button className="accent-button" disabled={busy} onClick={() => void saveGateway()}>保存并热生效</button><button className="danger-button" disabled={busy} onClick={() => void clearGateway()}>清除并回退规则</button></div></section>
        )}
      </section>
      {dialog ? <div className="modal-backdrop" role="presentation"><form className="account-dialog" role="dialog" aria-modal="true" aria-label="新建账户" onSubmit={(event) => { event.preventDefault(); void createAccount() }}><header><h2>新建账户</h2><button type="button" aria-label="关闭" onClick={() => setDialog(false)}>×</button></header><p>账号启用后可立即登录。初始密码只用于创建，之后可由管理员重置。</p><label>用户名<input required pattern="[A-Za-z0-9_.-]+" value={form.username} onChange={(event) => setForm((value) => ({ ...value, username: event.target.value }))} /></label><label>显示名<input required value={form.displayName} onChange={(event) => setForm((value) => ({ ...value, displayName: event.target.value }))} /></label><label>角色<select value={form.role} onChange={(event) => setForm((value) => ({ ...value, role: event.target.value as Account['role'] }))}><option value="operator">操作员</option><option value="admin">管理员</option></select></label><label>初始密码<input required type="password" autoComplete="new-password" value={form.password} onChange={(event) => setForm((value) => ({ ...value, password: event.target.value }))} /></label><footer><button type="button" onClick={() => setDialog(false)}>取消</button><button className="accent-button" disabled={busy} type="submit">创建账户</button></footer></form></div> : null}
      {editing ? <div className="modal-backdrop" role="presentation"><form className="account-dialog" role="dialog" aria-modal="true" aria-label={`编辑账户 ${editing.username}`} onSubmit={(event) => { event.preventDefault(); void (async () => { await updateAccount(editing, editForm); setEditing(null) })() }}><header><h2>编辑账户 · {editing.username}</h2><button type="button" aria-label="关闭" onClick={() => setEditing(null)}>×</button></header><p>角色变更会立即撤销该账户的现有会话；最后一个启用管理员不可降权。</p><label>显示名<input required value={editForm.displayName} onChange={(event) => setEditForm((value) => ({ ...value, displayName: event.target.value }))} /></label><label>角色<select value={editForm.role} onChange={(event) => setEditForm((value) => ({ ...value, role: event.target.value as Account['role'] }))}><option value="operator">操作员</option><option value="admin">管理员</option></select></label><footer><button type="button" onClick={() => setEditing(null)}>取消</button><button className="accent-button" disabled={busy} type="submit">保存账户</button></footer></form></div> : null}
    </main>
  )
}
