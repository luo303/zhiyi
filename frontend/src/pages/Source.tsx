import { useEffect, useRef, useState } from 'react'
import { fetchVisual } from '../api'
import type { Citation } from '../types'

export function Source({ source }: { source: Citation }) {
  const [open, setOpen] = useState(false)
  return <details onToggle={e => setOpen(e.currentTarget.open)} className="source" data-source={source.index}>
    <summary>[{source.index}] {source.document_title}{source.document_version && ` v${source.document_version}`} · {source.locator}</summary>
    {open && source.visual_id && <CitationImage key={source.visual_id} source={source}/>}
    {source.snippet}
  </details>
}

export function sourceKind(source: Citation) {
  switch (source.kind) {
    case 'visual': return '图片识别'
    case 'visual_uncertain': return '图片识别 · 待核对'
    case 'table': return '原生表格'
    case 'diagram': return '图表源码'
    default: return '原文片段'
  }
}

export function CitationImage({ source }: { source: Citation }) {
  const [url, setUrl] = useState('')
  const [failed, setFailed] = useState(false)
  const [zoom, setZoom] = useState(false)
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const abort = new AbortController()
    let objectUrl = ''
    fetchVisual(source.document_id, source.visual_id!, abort.signal).then(blob => {
      if (!abort.signal.aborted) {
        objectUrl = URL.createObjectURL(blob)
        setUrl(objectUrl)
      }
    }).catch(() => { if (!abort.signal.aborted) setFailed(true) })
    return () => { abort.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl) }
  }, [source.document_id, source.visual_id])
  const label = source.locator + ' · ' + (source.source_span || '原图')
  return <div className="visual-source">
    <small>{sourceKind(source)} · {source.source_span}</small>
    {url ? <>
      <button type="button" onClick={() => dialog.current?.showModal()}>
        <img src={url} alt={label}/>放大查看原图
      </button>
      <dialog ref={dialog} aria-label={label} onClose={() => setZoom(false)}
        onClick={e => { if (e.target === dialog.current) dialog.current?.close() }}>
        <div className="button-row">
          <button type="button" onClick={() => setZoom(!zoom)}>{zoom ? '适应窗口' : '查看大图'}</button>
          <button type="button" onClick={() => dialog.current?.close()}>关闭原图</button>
        </div>
        <div className="visual-scroll"><img className={zoom ? 'full-size' : ''} src={url} alt={label}/></div>
      </dialog>
    </> : <div>{failed ? '原图已删除或暂时无法加载，以下为识别快照。' : '正在加载原图…'}</div>}
  </div>
}
