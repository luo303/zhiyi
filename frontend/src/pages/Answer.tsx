import { Children, createContext, isValidElement, memo, useContext, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import type { Citation, Mode } from '../types'
import Markdown from 'react-markdown'
import type { Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { createTextThrottle } from '../chat/throttle.ts'
import { studyPreview } from '../chat/study-preview.ts'
import { useTypewriter } from '../chat/useTypewriter.ts'

/**
 * Keep citation data in context rather than rebuilding the `components` map on
 * each render. A fresh function per render would be treated by React as a new
 * component type, unmounting every <p>/<li>/<table> and resetting interaction state.
 */
const CitationsContext = createContext<Citation[]>([])

function ReferenceInline({ children }: { children?: ReactNode }) {
  const citations = useContext(CitationsContext)
  return Children.map(children, child => {
    if (typeof child !== 'string') return child
    return child.split(/([\[【]\d{1,3}[\]】])/g).map((part, i) => {
      if (!(i % 2)) return part
      const num = Number(part.slice(1, -1))
      const source = citations.find(c => c.index === num)
      if (!source) return part
      return <button type="button" className="reference" key={i} title={`${source.document_title} · ${source.locator}`}
        aria-label={`查看引用 ${source.index}`} onClick={e => {
          const article = e.currentTarget.closest('article, .answer-wrap')
          const details = article?.querySelector<HTMLDetailsElement>(
            `details[data-source="${source.index}"]`)
          if (details) {
            details.open = true
            details.querySelector('summary')?.focus({ preventScroll: true })
            details.scrollIntoView({ block: 'nearest' })
          }
        }}>{source.index}</button>
    })
  })
}

function Steps({ children }: { children?: ReactNode }) {
  const steps = Children.toArray(children).filter(isValidElement)
  const [current, setCurrent] = useState<number>()
  if (steps.length < 2) return <ol>{children}</ol>
  return <div className="steps">
    <div className="tools">
      <button type="button" aria-pressed={current === undefined} onClick={() => setCurrent(undefined)}>全部步骤</button>
      {steps.map((_, i) => <button type="button" key={i} aria-pressed={current === i} onClick={() => setCurrent(i)}>{i + 1}</button>)}
    </div>
    {current === undefined ? <ol>{children}</ol> : <ol start={current + 1}>{steps[current]}</ol>}
  </div>
}

function Comparison({ children }: { children?: ReactNode }) {
  const [column, setColumn] = useState(-1)
  return <div className="comparison"><table onClick={event => {
    const cell = (event.target as HTMLElement).closest('td,th') as HTMLTableCellElement | null
    if (cell) setColumn(cell.cellIndex === column ? -1 : cell.cellIndex)
  }}>
    <colgroup>{Array.from({ length: column + 1 }, (_, i) =>
      <col className={i === column ? 'highlight' : ''} key={i} />)}</colgroup>
    {children}
  </table></div>
}

const MD_COMPONENTS: Components = {
  p: ({ children }) => <p><ReferenceInline>{children}</ReferenceInline></p>,
  li: ({ children }) => <li><ReferenceInline>{children}</ReferenceInline></li>,
  td: ({ children }) => <td><ReferenceInline>{children}</ReferenceInline></td>,
  th: ({ children }) => <th><ReferenceInline>{children}</ReferenceInline></th>,
  ol: Steps,
  table: Comparison,
  img: () => null,
  a: ({ children }) => <>{children}</>,
}

export function MarkdownBody({ content, citations }: { content: string; citations: Citation[] }) {
  return <CitationsContext.Provider value={citations}>
    <Markdown skipHtml remarkPlugins={[remarkGfm]} components={MD_COMPONENTS}>{content}</Markdown>
  </CitationsContext.Provider>
}

/**
 * Streaming answer body: leading+trailing throttle (55ms) keeps Markdown parsing
 * bounded (~18 parses/sec) while typewriter runs at 60fps; full text renders once
 * `active` turns false. Timers are cancelled only on unmount, never per tick.
 */
function StreamingMarkdown({ content, citations, active }: { content: string; citations: Citation[]; active: boolean }) {
  const [value, setValue] = useState(content)
  const [throttle] = useState(() => createTextThrottle(55, {}, (v) => setValue(v)))

  useEffect(() => {
    if (active) throttle.push(content)
    else throttle.flush(content)
  }, [content, active, throttle])

  useEffect(() => () => throttle.cancel(), [throttle])

  return <div className={active ? 'answer streaming-body' : 'answer'}>
    <MarkdownBody content={active ? value : content} citations={citations} />
    {active && <span className="stream-caret" aria-hidden="true" />}
  </div>
}

export type AnswerProps = {
  content: string
  citations: Citation[]
  streaming?: boolean
  mode?: Mode
}

/**
 * Isolated body renderer: typewriter ticks (~60fps timer) and Markdown throttle re-render
 * ONLY this memo component, never the surrounding transcript or history bubbles.
 * Loaded lazily by CoursePage so react-markdown stays out of the page chunk.
 */
export default memo(function Answer({ content, citations, streaming = false, mode = 'auto' }: AnswerProps) {
  const shown = useTypewriter(content, streaming)
  const preview = useMemo(() => studyPreview(shown, mode), [shown, mode])

  if (!streaming) {
    return <div className="answer"><MarkdownBody content={content} citations={citations} /></div>
  }

  const previewRequested = mode === 'cards' || mode === 'quiz'
  const showStudyPreview = Boolean(shown.trim()) && (preview.kind === 'study' || (previewRequested && /^\s*\|/.test(shown)))
  if (showStudyPreview) {
    return <div className="study-stream-preview">
      <p className="muted small">{preview.label || '正在整理练习…'}</p>
      {preview.questions.length ? <ol>{preview.questions.map((q, i) => <li key={i}>{q}</li>)}</ol> : null}
      <span className="stream-caret" aria-hidden="true" />
    </div>
  }

  // Before the first body token arrives, progress is already shown by ReasoningPanel.
  if (!shown.trim()) return null

  return <StreamingMarkdown content={shown} citations={citations} active={streaming} />
})
