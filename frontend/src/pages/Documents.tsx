import { useEffect, useRef, useState } from 'react'
import { ChevronRight, Trash2, Upload, FileText } from 'lucide-react'
import { getVisionSettings, reparseDocument, activateDocument, deleteDocument, errorMessage, getDocuments, retryDocument, uploadDocument } from '../api'
import { formatBytes, formatDate } from '../format'
import type { DocumentItem, VisionMode } from '../types'

export default function Documents({ courseId, onDelete }: { courseId: number; onDelete: (ids: number[]) => void }) {
  const [docs, setDocs] = useState<DocumentItem[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [mode, setMode] = useState<VisionMode>('basic')
  const [vision, setVision] = useState(false)
  useEffect(() => {
    let live = true
    getVisionSettings().then(settings => {
      if (!live) return
      const available = settings.enabled && settings.configured
      setVision(available)
      setMode(available ? settings.default_mode : 'basic')
    }).catch(err => { if (live) setError(errorMessage(err)) })
    return () => { live = false }
  }, [courseId])
  const picker = useRef<HTMLInputElement>(null)
  const previous = useRef<number>(undefined)

  useEffect(() => {
    if (busy) return
    let live = true
    let timer: number
    async function refresh() {
      try {
        const rows = await getDocuments(courseId)
        if (!live) return
        setDocs(rows)
        if (rows.some(d => d.status === 'processing')) timer = window.setTimeout(refresh, 1800)
      } catch (e) {
        if (live) setError(errorMessage(e))
      }
    }
    void refresh()
    return () => { live = false; clearTimeout(timer) }
  }, [courseId, busy])

  async function change(action: () => Promise<unknown>) {
    setBusy(true)
    setError('')
    try { await action() }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  function pick(id?: number) {
    previous.current = id
    picker.current?.click()
  }

  const groups = new Map<string, DocumentItem[]>()
  for (const doc of docs) {
    if (!groups.has(doc.series_id)) groups.set(doc.series_id, [])
    groups.get(doc.series_id)!.push(doc)
  }
  return <section className="documents">
    <input hidden ref={picker} type="file" accept=".pdf,.md,.markdown,.docx,.pptx" onChange={event => {
      const file = event.target.files?.[0]
      event.target.value = ''
      if (file) void change(() => uploadDocument(courseId, file, previous.current, mode))
    }}/>
    <button className="btn btn-secondary btn-block" disabled={busy} onClick={() => pick()}>
      <Upload size={16}/>上传资料
    </button>
    {vision && <div className="document-mode">
      <select aria-label="文档解析模式" value={mode} onChange={e => setMode(e.target.value as VisionMode)}>
        <option value="basic">基础解析</option><option value="smart">智能视觉解析</option>
        <option value="full">全页视觉解析</option>
      </select>
      {mode !== 'basic' && <small>图片及相关文字将发送给视觉模型，按调用计费。</small>}
    </div>}
    {!vision && <small className="muted">基础解析 · 可在模型设置中开启图片识别</small>}
    {error && <div role="alert" className="banner banner-error">{error}</div>}
    {[...groups.values()].map(versions => {
      const newest = versions[0]
      const active = versions.find(d => d.is_current) ?? newest
      const locked = busy || versions.some(d => d.status === 'processing')
      return <details key={newest.series_id}>
        <summary><FileText size={17}/><span>{active.filename}</span>
          <small>{newest.deleting ? '待删除' : newest.status === 'processing' ? '处理中' :
            newest.vision_status === 'partial' ? '部分识别' : versions.some(d => d.status === 'failed') ? '有失败版本' : 'v' + active.version}</small>
          <ChevronRight size={14}/>
        </summary>
        {!newest.deleting && versions.map(d => <div key={d.id} className="revision">
          <strong>v{d.version} {d.filename}</strong> {d.is_current && '· 当前'}
          <div>{formatDate(d.created_at)} · {formatBytes(d.size_bytes)}</div>
          {d.status === 'processing' && <div>处理中
            {Date.now() - Date.parse(d.updated_at) > 180000 &&
              <button disabled={busy} onClick={() => change(() => retryDocument(d.id))}>尝试恢复中断的处理</button>}
          </div>}
          {d.vision_mode !== 'basic' && <div>
            {d.vision_mode === 'smart' ? '智能视觉' : '全页视觉'} · 已识别 {d.vision_stats.recognized ?? 0} 张
            <div>调用 {d.vision_stats.calls ?? 0} 次 · 复用 {d.vision_stats.reused ?? 0} 张</div>
            {!!d.vision_stats.failed && <div role="status">
              {d.vision_stats.failed} 处未识别或需核对
              <details><summary>查看识别详情</summary>
                {d.vision_stats.issues?.map((s, i) => <div key={i}>{s}</div>)}
              </details>
            </div>}
          </div>}
          {d.vision_stats?.warning && <div>{d.vision_stats.warning}</div>}
          <button disabled={locked} onClick={() => {
            if (confirm('按所选模式重新解析为新版本？成功后自动启用，视觉请求可能产生费用。'))
              void change(() => reparseDocument(d.id, mode))
          }}>重新解析</button>{' '}
          {d.status === 'failed' && <div role="alert">{d.error}
            <button disabled={locked} onClick={() => change(() => retryDocument(d.id))}>重试</button></div>}
          {!d.is_current && d.status === 'ready' &&
            <button disabled={locked} onClick={() => { if (d.vision_status !== 'partial' || confirm('此版本部分图像未识别或待核对，仍要启用？')) void change(() => activateDocument(d.id)) }}>启用此版本</button>}
        </div>)}
        <div className="button-row">
          {!newest.deleting && <button className="btn btn-secondary btn-small" disabled={locked}
            onClick={() => pick(active.id)}>上传新版</button>}
          <button className="btn btn-ghost btn-small danger" disabled={locked} onClick={() => {
            if (confirm(`永久删除「${active.filename}」的全部 ${versions.length} 个版本？关联练习也会删除，历史回答和引用快照会保留。`))
              void change(async () => {
                await deleteDocument(active.id)
                onDelete(versions.map(d => d.id))
              })
          }}><Trash2 size={14}/>{newest.deleting ? '重试删除' : '删除资料'}</button>
        </div>
      </details>
    })}
  </section>
}
