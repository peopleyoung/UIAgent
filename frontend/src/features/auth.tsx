import { useState, type FormEvent } from 'react'

export type SessionInfo = {
  username: string
  displayName: string
  sessionId: string
  csrfToken: string
  expiresAt: string
  role: 'operator' | 'admin'
}

type LoginPageProps = {
  onLogin: (username: string, password: string) => Promise<string | undefined>
}

export function LoginPage({ onLogin }: LoginPageProps) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError('')
    setBusy(true)
    try {
      const message = await onLogin(username.trim(), password)
      if (message) setError(message)
      else setPassword('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '登录失败，请检查账号和密码')
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="auth-screen">
      <form className="auth-card" onSubmit={submit} aria-label="UIAgent 工控登录">
        <div className="auth-mark">UI</div>
        <p className="eyebrow">PRECISION DARK CONSOLE</p>
        <h1>UIAgent</h1>
        <p className="auth-subtitle">工业视觉编排与产线监控</p>
        <label>账号<input aria-label="账号" autoComplete="username" value={username} onChange={(event) => setUsername(event.target.value)} required /></label>
        <label>密码<input aria-label="密码" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} required /></label>
        {error ? <div className="auth-error" role="alert">{error}</div> : null}
        <button className="auth-submit" type="submit" disabled={busy || !username.trim() || !password}>{busy ? '验证中…' : '登录控制台'}</button>
        <p className="auth-note">登录后将进入与你的权限匹配的工作空间。</p>
      </form>
    </main>
  )
}
