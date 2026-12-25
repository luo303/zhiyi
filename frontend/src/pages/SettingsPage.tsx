import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { clearModelSettings, errorMessage, getModelSettings, saveModelSettings } from '../api'
import type { ModelSettings } from '../types'

export default function SettingsPage() {
  const [settings, setSettings] = useState<ModelSettings | null>(null)
  const [baseUrl, setBaseUrl] = useState('')
  const [model, setModel] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const data = await getModelSettings()
        if (cancelled) return
        setSettings(data)
        setBaseUrl(data.base_url ?? '')
        setModel(data.model ?? '')
      } catch (err) {
        if (!cancelled) setError(errorMessage(err))
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError('')
    setNotice('')
    const trimmedBaseUrl = baseUrl.trim()
    const trimmedModel = model.trim()
    const trimmedKey = apiKey.trim()
    if (!trimmedBaseUrl || !trimmedModel) {
      setError('请填写接口地址和模型名称')
      return
    }
    if (!settings?.has_api_key && !trimmedKey) {
      setError('首次配置需要填写 API Key')
      return
    }
    setSaving(true)
    try {
      const saved = await saveModelSettings({
        base_url: trimmedBaseUrl,
        model: trimmedModel,
        ...(trimmedKey ? { api_key: trimmedKey } : {}),
      })
      setSettings(saved)
      setApiKey('')
      setNotice('配置已保存')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setSaving(false)
    }
  }

  async function handleClear() {
    setError('')
    setNotice('')
    try {
      await clearModelSettings()
      setSettings({ configured: false, base_url: null, model: null, has_api_key: false })
      setBaseUrl('')
      setModel('')
      setApiKey('')
      setNotice('配置已清除')
    } catch (err) {
      setError(errorMessage(err))
    }
  }

  if (loading) return <div className="page"><div className="loading">加载中…</div></div>

  return (
    <div className="page narrow-page">
      <div className="page-head">
        <div>
          <h1 className="page-title">模型设置</h1>
          <p className="page-subtitle">配置你自己的 OpenAI 兼容对话模型（BYOK）。</p>
        </div>
      </div>
      <section className="panel settings-card">
        <div className="settings-status">
          <span className={`status ${settings?.configured ? 'status-ready' : 'status-processing'}`}>
            {settings?.configured ? '已配置' : '未配置'}
          </span>
          {settings?.configured && (
            <span className="muted">
              {settings.model} · API Key {settings.has_api_key ? '已保存' : '未保存'}
            </span>
          )}
        </div>
        <form className="form" onSubmit={handleSubmit}>
          <label className="field">
            <span>接口地址</span>
            <input
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              placeholder="https://example.com/v1 或 https://example.com/v1/chat/completions"
            />
          </label>
          <label className="field">
            <span>模型</span>
            <input
              value={model}
              onChange={(event) => setModel(event.target.value)}
              placeholder="模型 ID"
            />
          </label>
          <label className="field">
            <span>API Key</span>
            <input
              type="password"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              autoComplete="off"
              placeholder={settings?.has_api_key ? '留空则保留已保存的 Key' : '请输入 API Key'}
            />
          </label>
          <p className="muted small">
            当前支持 OpenAI Chat Completions 协议（/chat/completions）。平台内置的 Embedding 模型由服务端配置，无需在这里填写。
          </p>
          <p className="muted small">
            API Key 仅在服务端加密保存，接口不会回显。
          </p>
          <p className="muted small">
            长期记忆提炼也会使用当前配置的模型（每轮回答后会在后台额外调用一次）。可在{' '}
            <Link to="/memory">记忆</Link> 页切换“自动保存 / 仅待确认 / 关闭”。
          </p>
          {error && <div className="banner banner-error">{error}</div>}
          {notice && <div className="banner banner-success">{notice}</div>}
          <div className="button-row">
            <button className="btn btn-primary" type="submit" disabled={saving}>
              {saving ? '保存中…' : '保存配置'}
            </button>
            {settings?.configured && (
              <button className="btn btn-ghost" type="button" onClick={handleClear}>
                清除配置
              </button>
            )}
          </div>
        </form>
      </section>
    </div>
  )
}
