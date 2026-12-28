import { Sculpture, useEntrance } from '../Motion'
import { lazy, Suspense, memo, useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ArrowUp, ArrowLeft, BookOpen, FileText, MessageCircle, Plus, Square } from 'lucide-react'
import { createConversation, errorMessage, getConversation, getConversations, getCourse, getModelSettings } from '../api'
import type { Citation, Conversation, Course, Message, Mode } from '../types'
import { getLiveConversationIds, getLiveTurn, subscribeLive } from '../chat/live.ts'
import { runCourseTurn, stopCourseTurn } from '../chat/run-stream.ts'
import { mergeHistoryWithLive } from '../chat/turn.ts'
import { resolveConversationView } from '../chat/conversation-view.ts'
import { formats, LearningModes } from './LearningModes'
import Documents from './Documents'
import ReasoningPanel from './Reasoning'
import MessageViewport from './MessageViewport'
import { CitationCard } from './CitationCard'

const Answer = lazy(() => import('./Answer'))
const Deck = lazy(() => import('./Study').then(m => ({ default: m.Deck })))
const Review = lazy(() => import('./Study').then(m => ({ default: m.Review })))

type CitationPopover = {
  messageKey: number | string
  citations: Citation[]
  index: number
  anchor: HTMLButtonElement
}

const Bubble = memo(function Bubble({ message, courseId, activeCitationIndex, onSelectCitation }: {
  message: Message
  courseId: number
  activeCitationIndex: number | null
  onSelectCitation: (messageKey: number | string, citations: Citation[], index: number, anchor: HTMLButtonElement) => void
}) {
  if (message.role === 'user') return <div className="question">{message.content}</div>

  const streaming = Boolean(message.streaming)
  const reasoning = message.reasoning ?? ''
  const toolTrace = message.toolTrace ?? []
  const hasRunningTool = toolTrace.some(item => item.status === 'running')
  const inThinkingStage = streaming && message.phase !== 'writing' && !message.content
  const showReasoning = reasoning.length > 0 || inThinkingStage || toolTrace.length > 0
  const citations = message.citations ?? []

  return <article className="answer-wrap">
    {showReasoning ? (
      <ReasoningPanel
        reasoning={reasoning}
        streaming={streaming && (message.phase !== 'writing' || hasRunningTool)}
        reasoningMs={message.reasoningMs ?? 0}
        startedAt={message.reasoningStartedAt}
        toolTrace={toolTrace}
      />
    ) : null}

    <Suspense fallback={message.content ? <div className="plain">{message.content}</div> : null}>
      {message.items?.length && !streaming ? (
        <Deck key={message.items.map(i => i.id).join(',')} items={message.items} courseId={courseId} />
      ) : (
        <Answer
          content={message.content}
          citations={citations}
          streaming={streaming}
          mode={message.mode ?? 'auto'}
          activeCitation={activeCitationIndex}
          onSelectCitation={(index, anchor) => onSelectCitation(message.id, citations, index, anchor)}
        />
      )}
    </Suspense>

    {message.status === 'stopped' && !streaming ? <p className="turn-flag">已停止生成</p> : null}
    {message.status === 'failed' && !streaming ? <p className="turn-flag failed">回答未完成</p> : null}
  </article>
})

export default function CoursePage() {
  const id = Number(useParams().courseId)
  return <Workspace key={id} courseId={id} />
}

function Workspace({ courseId }: { courseId: number }) {
  const [course, setCourse] = useState<Course>()
  const [configured, setConfigured] = useState(false)
  const [threads, setThreads] = useState<Conversation[]>([])
  const [active, setActive] = useState<number>()
  const [history, setHistory] = useState<Record<number, Message[]>>({})
  const [panel, setPanel] = useState<'chat' | 'documents' | 'review'>('chat')
  const [loading, setLoading] = useState(true)
  const [initialError, setInitialError] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [input, setInput] = useState('')
  const [mode, setMode] = useState<Mode>('auto')
  const [citationPopover, setCitationPopover] = useState<CitationPopover | null>(null)
  const composer = useRef<HTMLTextAreaElement>(null)

  const closeCitation = useCallback(() => setCitationPopover(null), [])
  const handleSelectCitation = useCallback((messageKey: number | string, citations: Citation[], index: number, anchor: HTMLButtonElement) => {
    setCitationPopover(prev => (
      prev && prev.messageKey === messageKey && prev.index === index && prev.anchor === anchor
        ? null
        : { messageKey, citations, index, anchor }
    ))
  }, [])

  const liveTurn = useSyncExternalStore(subscribeLive, () => getLiveTurn(active))
  const liveIds = useSyncExternalStore(subscribeLive, getLiveConversationIds)
  const streaming = liveTurn !== null

  const errorKey = String(active ?? 'new')
  const error = errors[errorKey] ?? ''

  const setConversationError = useCallback((key: string, message: string) => {
    setErrors(old => {
      const next = { ...old }
      if (message) next[key] = message
      else delete next[key]
      return next
    })
  }, [])

  const cacheDetail = useCallback((id: number, messages: Message[]) => {
    setHistory(old => ({ ...old, [id]: messages }))
  }, [])

  // Sequence number per conversation so rapid thread switches never let a stale
  // slow response overwrite a newer fetch of the same thread.
  const fetchSeq = useRef(new Map<number, number>())
  const loadConversationDetail = useCallback((id: number) => {
    const seq = (fetchSeq.current.get(id) ?? 0) + 1
    fetchSeq.current.set(id, seq)
    getConversation(id)
      .then(detail => {
        if (fetchSeq.current.get(id) === seq) {
          setHistory(old => ({ ...old, [detail.id]: detail.messages }))
          setConversationError(String(id), '')
        }
      })
      .catch(e => {
        if (fetchSeq.current.get(id) === seq) {
          setHistory(old => (old[id] ? old : { ...old, [id]: [] }))
          setConversationError(String(id), errorMessage(e))
        }
      })
  }, [setConversationError])

  useEffect(() => {
    let live = true
    async function initialize() {
      try {
        const [info, list, model] = await Promise.all([getCourse(courseId), getConversations(courseId), getModelSettings()])
        if (!live) return
        setCourse(info)
        setThreads(list)
        setConfigured(model.configured)
        if (list.length) {
          const detail = await getConversation(list[0].id)
          if (live) {
            setActive(detail.id)
            setHistory(old => ({ ...old, [detail.id]: detail.messages }))
          }
        } else setPanel('documents')
      } catch (e) { if (live) setInitialError(errorMessage(e)) }
      finally { if (live) setLoading(false) }
    }
    void initialize()
  }, [courseId])

  function removePractice(ids: number[]) {
    setHistory(old => {
      const next: Record<number, Message[]> = {}
      for (const [key, list] of Object.entries(old)) {
        next[Number(key)] = list.map(message => {
          if (!message.items?.some(item => ids.includes(item.source.document_id))) return message
          return { ...message, items: message.items.filter(item => !ids.includes(item.source.document_id)) }
        })
      }
      return next
    })
  }

  function showChat(next: 'chat' | 'documents') {
    setPanel(next)
    closeCitation()
    if (next === 'chat' && active !== undefined) loadConversationDetail(active)
  }

  function select(id?: number) {
    if (loading) return
    setActive(id)
    closeCitation()
    setPanel('chat')
    setInput('')
    setMode('auto')
    setInitialError('')
    if (id !== undefined) loadConversationDetail(id)
  }

  async function send() {
    const question = input.trim()
    if (!question || loading || !configured) return
    if (active !== undefined && liveTurn) return

    setInput('')
    setConversationError(errorKey, '')

    try {
      let conversationId = active
      if (conversationId === undefined) {
        const created = await createConversation(courseId)
        conversationId = created.id
        setThreads(old => [created, ...old.filter(t => t.id !== created.id)])
        setActive(conversationId)
        setPanel('chat')
      }
      const cid = conversationId

      await runCourseTurn({ courseId, conversationId: cid, question, mode }, {
        onSettled: (id, messages) => cacheDetail(id, messages),
        onError: (id, message) => setConversationError(String(id), message),
        onConversationsChanged: list => setThreads(list),
      })
      requestAnimationFrame(() => composer.current?.focus({ preventScroll: true }))
    } catch (e) {
      setConversationError(errorKey, errorMessage(e))
      setInput(question)
    }
  }

  const root = useEntrance('.threads,.documents,.review', panel + loading)
  const visibleMessages = useMemo(() => {
    if (active === undefined) return []
    return mergeHistoryWithLive(history[active] ?? [], liveTurn)
  }, [active, history, liveTurn])

  const conversationView = resolveConversationView({
    active,
    hasCachedHistory: active !== undefined && history[active] !== undefined,
    hasLiveTurn: liveTurn !== null,
    loading,
  })

  if (!course) return <div className="loading">{initialError || error || '加载中…'}</div>

  return <div ref={root} className={'workspace panel-' + panel}>
    <aside>
      <Link to="/" className="course-back"><ArrowLeft size={17} />{course.title}</Link>
      <div className="switcher">
        <button type="button" aria-pressed={panel === 'chat'} disabled={loading} onClick={() => showChat('chat')}><MessageCircle />会话</button>
        <button type="button" aria-pressed={panel === 'documents'} disabled={loading} onClick={() => showChat('documents')}><FileText />资料</button>
        <button type="button" aria-pressed={panel === 'review'} disabled={loading} onClick={() => setPanel('review')}><BookOpen />复习</button>
      </div>
      {panel === 'documents' ? <Documents courseId={courseId} onDelete={removePractice} /> : <div className="threads">
        <button type="button" className="btn btn-secondary btn-block" disabled={loading} onClick={() => select()}><Plus size={17} />新会话</button>
        {threads.map(t => {
          const isLive = liveIds.includes(t.id)
          return <button type="button" className={'thread' + (isLive ? ' is-generating' : '')}
            key={t.id} title={t.title} aria-current={active === t.id && panel === 'chat'} onClick={() => select(t.id)}>
            <span className="thread-title">{t.title}</span>
            {isLive ? <span className="live-dot" role="status" aria-label="正在生成" /> : null}
          </button>
        })}
      </div>}
    </aside>
    {panel === 'review' ? <div className="review-scroll"><Suspense fallback={<div className="loading">加载中…</div>}><Review courseId={courseId} /></Suspense></div> :
      <section className="chat">
        <div className="chat-heading">
          <span>{threads.find(t => t.id === active)?.title ?? '新会话'}</span>
          {liveIds.length > 0 && !streaming ? <span className="muted small live-hint"> · 有会话正在后台生成</span> : null}
        </div>
        <MessageViewport resetKey={`${active ?? 'new'}:${panel}`}>
          {conversationView === 'welcome' ? (
            <div className="welcome">
              <Sculpture variant={courseId % 4} small /><h1>{course.title}</h1>
              {course.description && <p>{course.description}</p>}
              {configured && !input && <div className="learn-start">
                {(['map', 'pitfalls', 'quiz'] as const).map(key => {
                  const { name, icon: Icon, hint } = formats[key]
                  return <button type="button" key={key} onClick={() => {
                    setMode(key)
                    setInput(hint)
                    composer.current?.focus()
                  }}><Icon /><strong>{name}</strong><span>{hint}</span></button>
                })}
              </div>}
            </div>
          ) : conversationView === 'loading' ? (
            <div className="loading chat-history-loading" role="status">正在加载会话记录…</div>
          ) : visibleMessages.map(message => (
            <Bubble
              key={message.id}
              message={message}
              courseId={courseId}
              activeCitationIndex={citationPopover?.messageKey === message.id ? citationPopover.index : null}
              onSelectCitation={handleSelectCitation}
            />
          ))}
        </MessageViewport>
        <div className="dock">
          {error && <div role="alert" className="banner banner-error">{error}</div>}
          {!configured ? <Link className="btn btn-primary" to="/settings">配置对话模型</Link> :
            <div className="composer">
              <textarea rows={2} ref={composer} aria-label="课程问题" maxLength={4000} disabled={loading}
                placeholder={streaming ? '正在回答，可切换会话或点击停止…' : formats[mode].hint}
                value={input}
                onChange={e => setInput(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault()
                    void send()
                  }
                }} />
              <div className="tools">
                <LearningModes mode={mode} disabled={streaming}
                  choose={key => { setMode(key); composer.current?.focus() }} />
                {streaming ? <button type="button" className="send stop" aria-label="停止生成" title="停止生成" onClick={() => { if (active !== undefined) stopCourseTurn(active) }}><Square size={16} /></button> :
                  <button type="button" className="send" aria-label="发送" disabled={loading || !input.trim()} onClick={() => void send()}><ArrowUp /></button>}
              </div>
            </div>}
        </div>
        {citationPopover ? (
          <CitationCard
            citations={citationPopover.citations}
            activeIndex={citationPopover.index}
            onClose={closeCitation}
            onSelect={index => setCitationPopover(prev => (prev ? { ...prev, index } : null))}
            anchorRef={{ current: citationPopover.anchor }}
          />
        ) : null}
      </section>}
  </div>
}
