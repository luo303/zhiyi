import { Box, Globe2, KeyRound, Check } from 'lucide-react'
import { Sculpture, useEntrance } from '../Motion'
import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { clearModelSettings, errorMessage, getModelSettings, saveModelSettings } from '../api'
import { getVisionSettings, saveVisionSettings, clearVisionSettings, testVisionSettings } from '../api'
import type { ModelSettings, VisionMode } from '../types'

export default function SettingsPage() {
  const [vision, setVision] = useState(false)
  return <ModelForm key={String(vision)} vision={vision} setVision={setVision}/>
}

function ModelForm({ vision, setVision }: { vision: boolean; setVision: (value: boolean) => void }) {
  const [reuse, setReuse] = useState(false)
  const [mode, setMode] = useState<VisionMode>('smart')
  const [enabled, setEnabled] = useState(true)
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
        const data = vision ? await getVisionSettings() : await getModelSettings()
        if ('default_mode' in data && !cancelled) {
          const visual = data as Awaited<ReturnType<typeof getVisionSettings>>
          setEnabled(visual.enabled)
          setMode(visual.configured ? visual.default_mode : 'smart')
        }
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
  }, [vision])

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError('')
    setNotice('')
    const trimmedBaseUrl = baseUrl.trim()
    const trimmedModel = model.trim()
    const trimmedKey = apiKey.trim()
    if (!reuse && (!trimmedBaseUrl || !trimmedModel)) {
      setError('请填写接口地址和模型名称')
      return
    }
    if (!reuse && !settings?.has_api_key && !trimmedKey) {
      setError('首次配置需要填写 API Key')
      return
    }
    setSaving(true)
    try {
      const fields = {
        base_url: trimmedBaseUrl,
        model: trimmedModel,
        ...(trimmedKey ? { api_key: trimmedKey } : {}),
      }
      const input = { ...(!reuse ? fields : {}), default_mode: mode, reuse_chat: reuse }
      if (vision && (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'test') {
        await testVisionSettings(input)
        setNotice('测试图读取正确。点击保存后配置才会生效。')
        return
      }
      const saved = vision ? await saveVisionSettings(input) : await saveModelSettings(fields)
      setReuse(false)
      setBaseUrl(saved.base_url ?? '')
      setModel(saved.model ?? '')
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
      if (vision) await clearVisionSettings()
      else await clearModelSettings()
      setReuse(false)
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
        <div className="segmented model-tabs" aria-label="模型类型">
          <button disabled={saving} aria-pressed={!vision} onClick={() => setVision(false)}>对话模型</button>
          <button disabled={saving} aria-pressed={vision} onClick={() => setVision(true)}>视觉模型</button>
        </div>
        <form className="form" onSubmit={handleSubmit}>
          {vision && <>
            <p className="muted small">{enabled
              ? '开启视觉解析后，课件图片、页面截图和相关文字会发送给此模型，按调用计费。仅支持公网 HTTPS 接口。'
              : '管理员已关闭视觉解析。'}</p>
            <label className="reuse-chat"><input type="checkbox" checked={reuse}
              onChange={e => setReuse(e.target.checked)}/>复制当前对话配置（含密钥，后续独立保存）</label>
          </>}
          {!reuse && <>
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
          </>}
          {vision ? <label className="field"><span>默认文档解析模式</span>
            <select value={mode} onChange={e => setMode(e.target.value as VisionMode)}>
              <option value="basic">基础解析 · 不发送图片</option>
              <option value="smart">智能视觉解析 · 自动选图</option>
              <option value="full">全页视觉解析 · PDF 和 PPTX</option>
            </select></label> : <p className="muted small">开启 <Link to="/memory">记忆提炼</Link> 会额外调用此模型。</p>}
          {error && <div className="banner banner-error">{error}</div>}
          {notice && <div className="banner banner-success">{notice}</div>}
          <div className="button-row">
            <button className="btn btn-primary" type="submit" disabled={saving || !enabled}><Check/>
              {saving ? '处理中…' : '保存配置'}
            </button>
            {vision && <button className="btn btn-secondary" type="submit" value="test" disabled={saving || !enabled}
              title="发送一张数字测试图，会消耗一次调用">测试连接</button>}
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
