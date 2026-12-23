import { useState } from 'react'
import { Rest } from '../api/client'

export default function LoginPage({ onSuccess }: { onSuccess: () => void }) {
  const [username, setUsername] = useState('adm')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const submit = async () => {
    if (!username.trim()) {
      setError('请输入用户名')
      return
    }
    if (!password.trim()) {
      setError('请输入访问口令')
      return
    }
    setLoading(true)
    setError('')
    try {
      await Rest.login(password, username.trim())
      onSuccess()
    } catch (err: any) {
      setError(err?.message || '登录失败')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="login-wrap">
      <div className="login-card">
        <img className="login-logo" src="/logo.png" alt="WDClaude" />
        <h2>WDClaude Web UI</h2>
        <p>请输入用户名与访问口令。首次启动时口令会打印在服务端控制台。</p>
        <input
          type="text"
          value={username}
          placeholder="用户名（默认 adm）"
          onChange={(e) => setUsername(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') submit()
          }}
        />
        <input
          type="password"
          value={password}
          placeholder="访问口令"
          onChange={(e) => setPassword(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') submit()
          }}
        />
        {error && (
          <div className="badge err" style={{ display: 'block', marginBottom: 8 }}>
            {error}
          </div>
        )}
        <button className="primary" onClick={submit} disabled={loading}>
          {loading ? '登录中...' : '登录'}
        </button>
      </div>
    </div>
  )
}
