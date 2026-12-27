import { BookOpen, Brain, ChevronDown, FileText, Files, ListTree, LoaderCircle, Search, Wrench } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { ToolTraceItem } from '../types'
import { buildReasoningTimeline } from '../chat/reasoning-timeline.ts'

function formatSeconds(ms: number): string {
  return `${(Math.max(0, ms) / 1000).toFixed(1)}s`
}

function LiveTimer({ startedAt }: { startedAt: number }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 100)
    return () => clearInterval(timer)
  }, [])
  return <>{formatSeconds(now - startedAt)}</>
}

function toolIcon(name: string) {
  switch (name) {
    case 'search_hybrid': return Search
    case 'search_keyword': return Search
    case 'list_documents': return Files
    case 'get_document_outline': return ListTree
    case 'read_document': return BookOpen
    default: return FileText
  }
}

function ToolStep({ item }: { item: ToolTraceItem }) {
  const Icon = toolIcon(item.name)
  return (
    <div className={`tool-step is-${item.status}`}>
      <Icon size={14} aria-hidden="true" />
      <div className="tool-step-text">
        <span className="tool-step-label">{item.label || item.name}</span>
        {item.detail ? <span className="tool-step-detail">{item.detail}</span> : null}
      </div>
      {item.status === 'running' ? <LoaderCircle className="spin-icon" size={13} aria-label="正在执行" />
        : item.status === 'error' ? <Wrench size={13} aria-label="执行异常" />
        : item.status === 'skipped' ? <span className="tool-step-flag">跳过</span>
        : <span className="tool-step-ms">{item.duration_ms}ms</span>}
    </div>
  )
}

type Props = {
  reasoning: string
  streaming: boolean
  reasoningMs?: number
  startedAt?: number
  toolTrace?: ToolTraceItem[]
}

/**
 * Thinking timeline panel:
 * - expanded while streaming, collapsed once finished;
 * - a manual toggle overrides that default and is never overridden back by effects;
 * - interleaves reasoning segments with tool clusters in chronological order;
 * - renders plain text (no Markdown parser) with a bounded scroll area.
 */
export default function ReasoningPanel({ reasoning, streaming, reasoningMs = 0, startedAt, toolTrace = [] }: Props) {
  const [override, setOverride] = useState<'open' | 'closed' | null>(null)
  const expanded = override !== null ? override === 'open' : streaming
  const bodyRef = useRef<HTMLDivElement>(null)
  const finishedCalls = toolTrace.filter(item => item.status !== 'running').length
  const timeline = useMemo(() => buildReasoningTimeline(reasoning, toolTrace), [reasoning, toolTrace])

  useEffect(() => {
    if (streaming && expanded && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight
    }
  }, [reasoning, toolTrace, streaming, expanded])

  const summary = (() => {
    const suffix = finishedCalls > 0 ? ` · 已查阅 ${finishedCalls} 次` : ''
    if (streaming) {
      const label = startedAt
        ? <>思考中 · <LiveTimer startedAt={startedAt} /></>
        : '正在思考…'
      return <span className="reasoning-status">{label}{suffix ? ` · 已查阅 ${finishedCalls} 次` : ''}</span>
    }
    if (reasoningMs > 0) return <span className="reasoning-done">已思考 {formatSeconds(reasoningMs)}{suffix}</span>
    return <span className="reasoning-done">{finishedCalls > 0 ? `已查阅 ${finishedCalls} 次资料` : '思考过程'}</span>
  })()

  return <section className={'reasoning-panel' + (streaming ? ' is-streaming' : '')} aria-label="思考过程">
    <button type="button" className="reasoning-toggle" aria-expanded={expanded}
      onClick={() => setOverride(expanded ? 'closed' : 'open')}>
      <Brain size={15} aria-hidden="true" />
      {summary}
      {streaming ? <LoaderCircle className="spin-icon" size={13} aria-hidden="true" /> : null}
      <ChevronDown className={'reasoning-chevron' + (expanded ? ' open' : '')} size={15} aria-hidden="true" />
    </button>
    {expanded ? (
      <div className="reasoning-body" ref={bodyRef}>
        {timeline.length > 0 ? (
          <ol className="reasoning-timeline" aria-label="思考与工具时间线">
            {timeline.map((entry, idx) => entry.type === 'text' ? (
              <li key={`text-${idx}`} className="tl-item tl-text">
                <span className="tl-dot" aria-hidden="true" />
                <div className="reasoning-text">{entry.text}</div>
              </li>
            ) : (
              <li key={`tools-${idx}`} className="tl-item tl-tools">
                <span className="tl-node" aria-hidden="true"><Wrench size={11} /></span>
                <div className="tl-tools-group">
                  {entry.items.map(item => <ToolStep key={item.call_id} item={item} />)}
                </div>
              </li>
            ))}
          </ol>
        ) : streaming ? '正在梳理思路…' : null}
      </div>
    ) : null}
  </section>
}
