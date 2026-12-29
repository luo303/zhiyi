import { useEffect, useId, useRef, useState } from 'react'
import type { MermaidConfig } from 'mermaid'
import {
  mermaidCacheKey,
  mermaidViewState,
  namespaceMermaidSvg,
  type DiagramTheme,
} from '../chat/mermaid-block.ts'

const SVG_CACHE = new Map<string, string>()
const SVG_CACHE_LIMIT = 60
let renderSeq = 0
let renderQueue: Promise<unknown> = Promise.resolve()
let mermaidModule: typeof import('mermaid')['default'] | null = null
let initializedTheme: DiagramTheme | null = null

function loadMermaid() {
  return import('mermaid').then(mod => mod.default)
}

function currentTheme(): DiagramTheme {
  return document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'
}

function renderDiagram(source: string, theme: DiagramTheme): Promise<string> {
  const task = renderQueue.then(async () => {
    const cached = SVG_CACHE.get(mermaidCacheKey(source, theme))
    if (cached) return cached
    const mermaid = mermaidModule ?? (await loadMermaid())
    mermaidModule = mermaid
    const config: MermaidConfig = {
      startOnLoad: false,
      securityLevel: 'strict',
      suppressErrorRendering: true,
      logLevel: 'fatal',
      theme: theme === 'dark' ? 'dark' : 'default',
      fontFamily: '"PingFang SC", "Microsoft YaHei", -apple-system, sans-serif',
    }
    if (initializedTheme !== theme) {
      mermaid.initialize(config)
      initializedTheme = theme
    }
    const id = `mermaid-svg-${++renderSeq}`
    // No container argument: mermaid mounts temp nodes in <body> and removes them
    // on both success and (with suppressErrorRendering) failure.
    const { svg } = await mermaid.render(id, source)
    SVG_CACHE.set(mermaidCacheKey(source, theme), svg)
    if (SVG_CACHE.size > SVG_CACHE_LIMIT) {
      const oldest = SVG_CACHE.keys().next().value
      if (oldest !== undefined) SVG_CACHE.delete(oldest)
    }
    return svg
  })
  renderQueue = task.catch(() => undefined)
  return task
}

export default function MermaidBlock({ source, streaming }: { source: string; streaming?: boolean }) {
  const [theme, setTheme] = useState<DiagramTheme>(currentTheme)
  const [rendered, setRendered] = useState<{ key: string; svg?: string; failed?: boolean }>({ key: '' })
  const [zoom, setZoom] = useState(false)
  const [copied, setCopied] = useState(false)
  const dialog = useRef<HTMLDialogElement>(null)
  const instance = useId().replace(/[^a-zA-Z0-9_-]/g, '')

  useEffect(() => {
    const root = document.documentElement
    const observer = new MutationObserver(() => setTheme(currentTheme()))
    observer.observe(root, { attributes: true, attributeFilter: ['data-theme'] })
    return () => observer.disconnect()
  }, [])

  const cacheKey = mermaidCacheKey(source, theme)

  useEffect(() => {
    if (streaming) return
    const cached = SVG_CACHE.get(cacheKey)
    if (cached) {
      setRendered({ key: cacheKey, svg: cached })
      return
    }
    let active = true
    renderDiagram(source, theme)
      .then(svg => { if (active) setRendered({ key: cacheKey, svg }) })
      .catch(() => { if (active) setRendered({ key: cacheKey, failed: true }) })
    return () => { active = false }
  }, [cacheKey, source, streaming, theme])

  const current = rendered.key === cacheKey ? rendered : undefined
  const svg = current?.svg ?? SVG_CACHE.get(cacheKey)
  const status = current?.failed ? 'error' : 'idle'
  const view = mermaidViewState(source, Boolean(streaming), status)

  const codeFallback = (note?: string) => (
    <div className="mermaid-block">
      {note && <small className="mermaid-note">{note}</small>}
      <pre className="mermaid-source"><code className="language-mermaid">{source}</code></pre>
    </div>
  )

  if (view.mode === 'code') {
    return codeFallback(status === 'error' ? 'Mermaid 语法无法渲染，已显示源码' : undefined)
  }
  if (!svg) return codeFallback()

  const displaySvg = svg ? namespaceMermaidSvg(svg, `mermaid-${instance}`) : ''
  const modalSvg = svg ? namespaceMermaidSvg(svg, `mermaid-${instance}-zoom`) : ''
  return (
    <div className="mermaid-diagram">
      <div className="mermaid-toolbar">
        <span>Mermaid 图</span>
        <div className="mermaid-actions">
          <button type="button" onClick={() => {
            void navigator.clipboard?.writeText(source).then(() => {
              setCopied(true)
              window.setTimeout(() => setCopied(false), 1500)
            }).catch(() => undefined)
          }}>{copied ? '已复制' : '复制源码'}</button>
          <button type="button" onClick={() => dialog.current?.showModal()}>放大</button>
        </div>
      </div>
      <div className="mermaid-canvas" dangerouslySetInnerHTML={{ __html: displaySvg }} />
      <dialog ref={dialog} className="mermaid-modal" aria-label="Mermaid 图放大预览"
        onClick={e => { if (e.target === dialog.current) dialog.current?.close() }}
        onClose={() => setZoom(false)}>
        <div className="mermaid-modal-bar">
          <button type="button" onClick={() => setZoom(!zoom)}>{zoom ? '适应窗口' : '原始大小'}</button>
          <button type="button" onClick={() => dialog.current?.close()}>关闭</button>
        </div>
        <div className="mermaid-modal-body">
          <div className={zoom ? 'mermaid-zoom-inner is-native' : 'mermaid-zoom-inner'}
            dangerouslySetInnerHTML={{ __html: modalSvg }} />
        </div>
      </dialog>
    </div>
  )
}
