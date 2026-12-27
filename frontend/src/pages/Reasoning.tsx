import { Brain, ChevronDown, LoaderCircle } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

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

type Props = {
  reasoning: string
  streaming: boolean
  reasoningMs?: number
  startedAt?: number
}

/**
 * Thinking timeline panel:
 * - expanded while streaming, collapsed once finished;
 * - a manual toggle overrides that default and is never overridden back by effects;
 * - renders plain text (no Markdown parser) with a bounded scroll area.
 */
export default function ReasoningPanel({ reasoning, streaming, reasoningMs = 0, startedAt }: Props) {
  const [override, setOverride] = useState<'open' | 'closed' | null>(null)
  const expanded = override !== null ? override === 'open' : streaming
  const bodyRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (streaming && expanded && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight
    }
  }, [reasoning, streaming, expanded])

  const summary = (() => {
    if (streaming) {
      if (startedAt) return <span className="reasoning-status">思考中 · <LiveTimer startedAt={startedAt} /></span>
      return <span className="reasoning-status">正在思考…</span>
    }
    if (reasoningMs > 0) return <span className="reasoning-done">已思考 {formatSeconds(reasoningMs)}</span>
    return <span className="reasoning-done">思考过程</span>
  })()

  return <section className={'reasoning-panel' + (streaming ? ' is-streaming' : '')} aria-label="思考过程">
    <button type="button" className="reasoning-toggle" aria-expanded={expanded}
      onClick={() => setOverride(expanded ? 'closed' : 'open')}>
      <Brain size={15} aria-hidden="true" />
      {summary}
      {streaming ? <LoaderCircle className="spin-icon" size={13} aria-hidden="true" /> : null}
      <ChevronDown className={'reasoning-chevron' + (expanded ? ' open' : '')} size={15} aria-hidden="true" />
    </button>
    {expanded ? <div className="reasoning-body" ref={bodyRef}>{reasoning || (streaming ? '正在梳理思路…' : '')}</div> : null}
  </section>
}
