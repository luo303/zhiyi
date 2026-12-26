import { Box, Globe2, KeyRound, Check } from 'lucide-react'
import { Sculpture, useEntrance } from '../Motion'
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
    if (!confirm('清除模型配置和已保存的密钥？')) return
    setSaving(true)
    try {
      await clearModelSettings()
      setSettings({ configured: false, base_url: null, model: null, has_api_key: false })
      setBaseUrl('')
      setModel('')
      setApiKey('')
      setNotice('配置已清除')
    } catch (err) {
      setError(errorMessage(err))
    } finally { setSaving(false) }
  }

  const root = useEntrance('.field, .button-row', loading)
  if (loading) return <div className="page"><div className="loading">加载中…</div></div>

  return (
    <div className="split settings" ref={root}>
      <Sculpture/>
      <section className="form-sheet">
        <header><h1>模型设置</h1>
          {settings?.configured && <span className="connected">已配置</span>}
        </header>
        <form className="form" onSubmit={handleSubmit}>
          <label className="field">
            <span>OpenAI 兼容接口</span><Globe2/>
            <input
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              placeholder="https://example.com/v1"
            />
          </label>
          <label className="field">
            <span>模型名称</span><Box/>
            <input
              value={model}
              onChange={(event) => setModel(event.target.value)}
              placeholder="模型 ID"
            />
          </label>
          <label className="field">
            <span>API Key</span><KeyRound/>
            <input
              type="password"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              autoComplete="off"
              placeholder={settings?.has_api_key ? '留空则保留已保存的 Key' : '请输入 API Key'}
            />
          </label>
          <p className="muted small">开启 <Link to="/memory">记忆提炼</Link> 会额外调用此模型。</p>
          {error && <div className="banner banner-error">{error}</div>}
          {notice && <div className="banner banner-success">{notice}</div>}
          <div className="button-row">
            <button className="btn btn-primary" type="submit" disabled={saving}><Check/>
              {saving ? '保存中…' : '保存配置'}
            </button>
            {settings?.configured && (
              <button className="btn btn-ghost" type="button" disabled={saving} onClick={handleClear}>
                清除配置
              </button>
            )}
          </div>
        </form>
      </section>
    </div>
  )
}
