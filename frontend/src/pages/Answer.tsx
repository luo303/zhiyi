import { Children, createContext, isValidElement, memo, useContext, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import type { Citation, Mode } from '../types'
import Markdown from 'react-markdown'
import type { Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import LearningView from './LearningView'
import { learningTable } from '../chat/learning.ts'
import { extractMermaidSource } from '../chat/mermaid-block.ts'
import MermaidBlock from './MermaidBlock'
import { createTextThrottle } from '../chat/throttle.ts'
import { studyPreview } from '../chat/study-preview.ts'
import { useTypewriter } from '../chat/useTypewriter.ts'

/**
 * Keep citation data in context rather than rebuilding the `components` map on
 * each render. A fresh function per render would be treated by React as a new
 * component type, unmounting every <p>/<li>/<table> and resetting interaction state.
 */
const AnswerText = createContext('')
const CitationsContext = createContext<Citation[]>([])
const MarkdownStreamingContext = createContext(false)

type CitationActions = {
  activeIndex: number | null
  onSelect: (index: number, anchor: HTMLButtonElement) => void
}

const CitationActionsContext = createContext<CitationActions>({
  activeIndex: null,
  onSelect: () => undefined,
})

function ReferenceInline({ children }: { children?: ReactNode }) {
  const citations = useContext(CitationsContext)
  const { activeIndex, onSelect } = useContext(CitationActionsContext)
  return Children.map(children, child => {
    if (typeof child !== 'string') return child
    return child.split(/([\[【]\d{1,3}[\]】])/g).map((part, i) => {
      if (!(i % 2)) return part
      const num = Number(part.slice(1, -1))
      const source = citations.find(c => c.index === num)
      if (!source) return part
      const active = activeIndex === source.index
      return <button type="button" className={'reference' + (active ? ' is-active' : '')} key={i}
        data-cite={source.index}
        title={`${source.document_title} · ${source.locator}`}
        aria-label={`查看引用 ${source.index}`}
        aria-expanded={active}
        onClick={e => {
          e.stopPropagation()
          onSelect(source.index, e.currentTarget)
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

const Comparison: NonNullable<Components['table']> = ({ children, node }) => {
  const content = useContext(AnswerText)
  const citations = useContext(CitationsContext)
  const start = node?.position?.start.offset
  const end = node?.position?.end.offset
  const view = useMemo(() => citations.length && start != null && end != null
    ? learningTable(content.slice(start, end), new Set(citations.map(c => c.index)))
    : null, [content, citations, start, end])
  const [column, setColumn] = useState(-1)
  const table = <div className="comparison"><table onClick={event => {
    const cell = (event.target as HTMLElement).closest('td,th') as HTMLTableCellElement | null
    if (cell) setColumn(cell.cellIndex === column ? -1 : cell.cellIndex)
  }}>
    <colgroup>{Array.from({ length: column + 1 }, (_, i) =>
      <col className={i === column ? 'highlight' : ''} key={i} />)}</colgroup>
    {children}
  </table></div>
  return view ? <LearningView {...view} original={table}
    cite={mark => <ReferenceInline>{mark}</ReferenceInline>} /> : table
}

function CodePre({ children }: { children?: ReactNode }) {
  const streaming = useContext(MarkdownStreamingContext)
  if (isValidElement(children)) {
    const props = children.props as { className?: unknown; children?: unknown }
    const source = extractMermaidSource(props)
    if (source !== null) return <MermaidBlock source={source} streaming={streaming} />
  }
  return <pre>{children}</pre>
}

const MD_COMPONENTS: Components = {
  p: ({ children }) => <p><ReferenceInline>{children}</ReferenceInline></p>,
  li: ({ children }) => <li><ReferenceInline>{children}</ReferenceInline></li>,
  td: ({ children }) => <td><ReferenceInline>{children}</ReferenceInline></td>,
  th: ({ children }) => <th><ReferenceInline>{children}</ReferenceInline></th>,
  strong: ({ children }) => <strong><ReferenceInline>{children}</ReferenceInline></strong>,
  em: ({ children }) => <em><ReferenceInline>{children}</ReferenceInline></em>,
  del: ({ children }) => <del><ReferenceInline>{children}</ReferenceInline></del>,
  h1: ({ children }) => <h1><ReferenceInline>{children}</ReferenceInline></h1>,
  h2: ({ children }) => <h2><ReferenceInline>{children}</ReferenceInline></h2>,
  h3: ({ children }) => <h3><ReferenceInline>{children}</ReferenceInline></h3>,
  h4: ({ children }) => <h4><ReferenceInline>{children}</ReferenceInline></h4>,
  blockquote: ({ children }) => <blockquote><ReferenceInline>{children}</ReferenceInline></blockquote>,
  ol: Steps,
  table: Comparison,
  pre: CodePre,
  img: () => null,
  a: ({ children }) => <>{children}</>,
}

const REMARK_PLUGINS = [remarkGfm]

const MemoizedMarkdown = memo(function MemoizedMarkdown({ content, citations, streaming }: { content: string; citations: Citation[]; streaming?: boolean }) {
  return <CitationsContext.Provider value={citations}>
    <AnswerText.Provider value={streaming ? '' : content}>
      <MarkdownStreamingContext.Provider value={Boolean(streaming)}>
        <Markdown skipHtml remarkPlugins={REMARK_PLUGINS} components={MD_COMPONENTS}>{content}</Markdown>
      </MarkdownStreamingContext.Provider>
    </AnswerText.Provider>
  </CitationsContext.Provider>
})

export function MarkdownBody({ content, citations, streaming, activeCitation = null, onSelectCitation }: {
  content: string
  citations: Citation[]
  streaming?: boolean
  activeCitation?: number | null
  onSelectCitation?: (index: number, anchor: HTMLButtonElement) => void
}) {
  const actions = useMemo(
    () => ({ activeIndex: activeCitation, onSelect: onSelectCitation ?? (() => undefined) }),
    [activeCitation, onSelectCitation],
  )
  // MemoizedMarkdown skips AST re-parsing; CitationActionsContext still updates buttons.
  return <CitationActionsContext.Provider value={actions}>
    <MemoizedMarkdown streaming={streaming} content={content} citations={citations} />
  </CitationActionsContext.Provider>
}

/**
 * Streaming answer body: leading+trailing throttle (55ms) keeps Markdown parsing
 * bounded (~18 parses/sec) while typewriter runs at 60fps; full text renders once
 * `active` turns false. Timers are cancelled only on unmount, never per tick.
 */
function StreamingMarkdown({ content, citations, active, activeCitation, onSelectCitation }: {
  content: string
  citations: Citation[]
  active: boolean
  activeCitation?: number | null
  onSelectCitation?: (index: number, anchor: HTMLButtonElement) => void
}) {
  const [value, setValue] = useState(content)
  const [throttle] = useState(() => createTextThrottle(55, {}, (v) => setValue(v)))

  useEffect(() => {
    if (active) throttle.push(content)
    else throttle.flush(content)
  }, [content, active, throttle])

  useEffect(() => () => throttle.cancel(), [throttle])

  return <div className={active ? 'answer streaming-body' : 'answer'}>
    <MarkdownBody streaming={active} content={active ? value : content} citations={citations} activeCitation={activeCitation} onSelectCitation={onSelectCitation} />
    {active && <span className="stream-caret" aria-hidden="true" />}
  </div>
}

export type AnswerProps = {
  content: string
  citations: Citation[]
  streaming?: boolean
  mode?: Mode
  activeCitation?: number | null
  onSelectCitation?: (index: number, anchor: HTMLButtonElement) => void
}

/**
 * Isolated body renderer: typewriter ticks (~60fps timer) and Markdown throttle re-render
 * ONLY this memo component, never the surrounding transcript or history bubbles.
 * Loaded lazily by CoursePage so react-markdown stays out of the page chunk.
 */
export default memo(function Answer({
  content, citations, streaming = false, mode = 'auto', activeCitation = null, onSelectCitation,
}: AnswerProps) {
  const shown = useTypewriter(content, streaming)
  const preview = useMemo(() => studyPreview(shown, mode), [shown, mode])

  if (!streaming) {
    return <div className="answer">
      <MarkdownBody content={content} citations={citations} activeCitation={activeCitation} onSelectCitation={onSelectCitation} />
    </div>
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

  return <StreamingMarkdown content={shown} citations={citations} active={streaming} activeCitation={activeCitation} onSelectCitation={onSelectCitation} />
})
