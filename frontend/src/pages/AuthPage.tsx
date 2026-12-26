import { Mail, LockKeyhole, ArrowRight } from 'lucide-react'
import { Mark, Sculpture, useEntrance } from '../Motion'
import { useState } from 'react'
import type { FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { errorMessage, login, register, setToken } from '../api'

export default function AuthPage({ mode }: { mode: 'login' | 'register' }) {
  const root = useEntrance('.field, .btn, .link-row', mode)
  const isLogin = mode === 'login'
  const navigate = useNavigate()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError('')
    setLoading(true)
    try {
      const response = isLogin
        ? await login(email.trim(), password)
        : await register(email.trim(), password)
      setToken(response.access_token)
      navigate('/')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="split auth" ref={root}>
      <div className="auth-brand"><Mark/>知忆</div>
      <Sculpture variant={3}/>
      <div className="form-sheet">
        <h1>{isLogin ? '登录' : '创建账户'}</h1>
        <form className="form" onSubmit={handleSubmit}>
          <label className="field">
            <span>邮箱</span><Mail/>
            <input
              type="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              autoComplete="email"
              placeholder="name@example.com"
              required
            />
          </label>
          <label className="field">
            <span>密码</span><LockKeyhole/>
            <input
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete={isLogin ? 'current-password' : 'new-password'}
              minLength={8}
              maxLength={128}
              placeholder={isLogin ? '输入密码' : '至少 8 位'}
              required
            />
          </label>
          {error && <div className="banner banner-error">{error}</div>}
          <button className="btn btn-primary btn-block" type="submit" disabled={loading}>
            {loading ? '请稍候…' : isLogin ? '登录' : '注册'}<ArrowRight/>
          </button>
        </form>
        <p className="link-row">
          {isLogin ? (
            <>还没有账号？<Link to="/register">注册</Link></>
          ) : (
            <>已有账号？<Link to="/login">登录</Link></>
          )}
        </p>
      </div>
    </div>
  )
}
