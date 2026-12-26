import { useEffect, useRef, useState } from 'react'
import { ChevronRight, Trash2, Upload, FileText } from 'lucide-react'
import { activateDocument, deleteDocument, errorMessage, getDocuments, retryDocument, uploadDocument } from '../api'
import { formatBytes, formatDate } from '../format'
import type { DocumentItem } from '../types'

export default function Documents({ courseId, onDelete }: { courseId: number; onDelete: (ids: number[]) => void }) {
  const [docs, setDocs] = useState<DocumentItem[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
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
      if (file) void change(() => uploadDocument(courseId, file, previous.current))
    }}/>
    <button className="btn btn-secondary btn-block" disabled={busy} onClick={() => pick()}>
      <Upload size={16}/>上传资料
    </button>
    {error && <div role="alert" className="banner banner-error">{error}</div>}
    {[...groups.values()].map(versions => {
      const newest = versions[0]
      const active = versions.find(d => d.is_current) ?? newest
      const locked = busy || versions.some(d => d.status === 'processing')
      return <details key={newest.series_id}>
        <summary><FileText size={17}/><span>{active.filename}</span>
          <small>{newest.deleting ? '待删除' : newest.status === 'processing' ? '处理中' :
            versions.some(d => d.status === 'failed') ? '有失败版本' : 'v' + active.version}</small>
          <ChevronRight size={14}/>
        </summary>
        {!newest.deleting && versions.map(d => <div key={d.id} className="revision">
          <strong>v{d.version} {d.filename}</strong> {d.is_current && '· 当前'}
          <div>{formatDate(d.created_at)} · {formatBytes(d.size_bytes)}</div>
          {d.status === 'processing' && '处理中'}
          {d.status === 'failed' && <div role="alert">{d.error}
            <button disabled={locked} onClick={() => change(() => retryDocument(d.id))}>重试</button></div>}
          {!d.is_current && d.status === 'ready' &&
            <button disabled={locked} onClick={() => change(() => activateDocument(d.id))}>启用此版本</button>}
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
