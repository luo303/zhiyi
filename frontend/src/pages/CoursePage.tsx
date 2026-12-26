import { Sculpture, useEntrance } from '../Motion'
import { lazy, Suspense, memo, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ArrowUp, ArrowLeft, BookOpen, FileText, Layers, ListOrdered, MessageCircle, Plus, Sparkles, Square, Table2, ListChecks } from 'lucide-react'
import { createConversation, errorMessage, getConversation, getConversations, getCourse, getModelSettings, streamMessage } from '../api'
import type { Citation, Conversation, Course, Message, Mode } from '../types'
import Documents from './Documents'
import { Deck, Review, Source } from './Study'
const Answer = lazy(() => import('./Answer'))

const modes = [
  ['auto', '自动', Sparkles], ['compare', '对比', Table2], ['steps', '步骤', ListOrdered],
  ['cards', '复习卡', Layers], ['quiz', '小测', ListChecks],
] as const

const Bubble = memo(function Bubble({message, courseId}: {message: Message; courseId: number}) {
  if (message.role === 'user') return <div className="question">{message.content}</div>
  if (message.items?.length) return <Deck key={message.items.map(i => i.id).join(',')} items={message.items} courseId={courseId}/>
  return <article className="answer">
    <Suspense fallback={<div className="plain">{message.content}</div>}>
      <Answer content={message.content} citations={message.citations}/>
    </Suspense>
    {message.citations.map(source => <Source key={source.index} source={source}/>)}
  </article>
})

export default function CoursePage() {
  const id = Number(useParams().courseId)
  return <Workspace key={id} courseId={id}/>
}

function Workspace({courseId}: {courseId: number}) {
  const [course, setCourse] = useState<Course>()
  const [configured, setConfigured] = useState(false)
  const [threads, setThreads] = useState<Conversation[]>([])
  const [active, setActive] = useState<number>()
  const [messages, setMessages] = useState<Message[]>([])
  const [panel, setPanel] = useState<'chat' | 'documents' | 'review'>('chat')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [input, setInput] = useState('')
  const [mode, setMode] = useState<Mode>('auto')
  const [streaming, setStreaming] = useState(false)
  const controller = useRef<AbortController | null>(null)
  const liveText = useRef<HTMLDivElement>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const composer = useRef<HTMLTextAreaElement>(null)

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
          if (live) { setActive(detail.id); setMessages(detail.messages) }
        } else setPanel('documents')
      } catch (e) { if (live) setError(errorMessage(e)) }
      finally { if (live) setLoading(false) }
    }
    void initialize()
    return () => { live = false; controller.current?.abort() }
  }, [courseId])

  function bottom() {
    const el = scroll.current
    if (el && follow.current) el.scrollTop = el.scrollHeight
  }
  useEffect(bottom, [messages, streaming, panel])

  async function showChat(next: 'chat' | 'documents') {
    if (panel === 'review' && active) {
      setLoading(true)
      try {
        const detail = await getConversation(active)
        setMessages(detail.messages)
      } catch (e) { setError(errorMessage(e)) }
      finally { setLoading(false) }
    }
    setPanel(next)
  }

  function removePractice(ids: number[]) {
    setMessages(old => old.map(message => {
      if (!message.items?.some(item => ids.includes(item.source.document_id))) return message
      return { ...message, items: message.items.filter(item => !ids.includes(item.source.document_id)) }
    }))
  }

  async function select(id?: number) {
    if (loading || streaming) return
    setLoading(true)
    setError('')
    try {
      const detail = id ? await getConversation(id) : undefined
      follow.current = true
      setActive(id)
      setMessages(detail?.messages ?? [])
      setPanel('chat')
      setInput('')
      setMode('auto')
    } catch (e) { setError(errorMessage(e)) }
    finally { setLoading(false) }
  }

  async function send() {
    const question = input.trim()
    if (!question || loading || controller.current || !configured) return
    const abort = new AbortController()
    controller.current = abort
    setStreaming(true)
    setInput('')
    setError('')
    follow.current = true
    const user: Message = {id: 'user-' + Date.now(), role: 'user', content: question, citations: []}
    setMessages(old => [...old, user])
    let answer = ''
    let citations: Citation[] = []
    let frame = 0
    let painted = 0
    let study = false
    let done = false
    let id = active
    function paint() {
      frame = 0
      if (!liveText.current) return
      if (!study && painted < 128) study = /^\s*\|?\s*(问题|题目)\s*\|/.test(answer)
      if (study) {
        // A complete row can preview a question without revealing the answer.
        const rows = answer.split('\n').slice(2)
        const questions = rows.flatMap(row => {
          const parts = row.trim().replace(/^\|/, '').split('|')
          return parts.length > 1 && parts[0].trim() ? [parts[0].trim()] : []
        })
        liveText.current.textContent = questions.map((q, i) => (i + 1) + '. ' + q).join('\n') || '正在整理练习…'
      } else {
        const node = liveText.current.firstChild
        if (node instanceof Text) node.appendData(answer.slice(painted))
        else liveText.current.textContent = answer
      }
      painted = answer.length
      bottom()
    }
    try {
      if (!id) {
        const created = await createConversation(courseId)
        if (abort.signal.aborted) throw new Error()
        id = created.id
        setActive(id)
        setThreads(old => [created, ...old])
      }
      await streamMessage(id, question, {
        onToken(delta) {
          answer += delta
          if (!frame) frame = requestAnimationFrame(paint)
        },
        onCitations(rows) { citations = rows },
        onDone(payload) {
          done = true
          cancelAnimationFrame(frame)
          setMessages(old => [...old, {id: payload.message_id, content: answer, role: 'assistant', citations, items: payload.items}])
          setStreaming(false)
        },
        onError(message) { throw new Error(message) },
      }, mode, abort.signal)
    } catch (e) {
      if (!done) {
        setError(abort.signal.aborted ? '已停止生成' : errorMessage(e))
        setInput(question)
        if (answer) setMessages(old => [...old, {id: 'assistant-' + Date.now(), role: 'assistant', content: answer, citations: []}])
        else setMessages(old => old.filter(m => m.id !== user.id))
      }
    } finally {
      cancelAnimationFrame(frame)
      controller.current = null
      setStreaming(false)
      requestAnimationFrame(() => composer.current?.focus({preventScroll: true}))
      if (id) getConversations(courseId).then(list => {
        if (!controller.current) setThreads(list)
      }).catch(() => undefined)
    }
  }

  const root = useEntrance('.threads,.documents,.review', panel + loading)
  if (!course) return <div className="loading">{error || '加载中…'}</div>
  return <div ref={root} className={'workspace panel-' + panel}>
    <aside>
      <Link to="/" className="course-back"><ArrowLeft size={17}/>{course.title}</Link>
      <div className="switcher">
        <button aria-pressed={panel === 'chat'} disabled={loading} onClick={() => showChat('chat')}><MessageCircle/>会话</button>
        <button aria-pressed={panel === 'documents'} disabled={loading} onClick={() => showChat('documents')}><FileText/>资料</button>
        <button aria-pressed={panel === 'review'} disabled={loading || streaming} onClick={() => setPanel('review')}><BookOpen/>复习</button>
      </div>
      {panel === 'documents' ? <Documents courseId={courseId} onDelete={removePractice}/> : <div className="threads">
        <button className="btn btn-secondary btn-block" disabled={loading || streaming} onClick={() => select()}><Plus size={17}/>新会话</button>
        {threads.map(t => <button className="thread" disabled={loading || streaming} key={t.id} title={t.title}
          aria-current={active === t.id && panel === 'chat'} onClick={() => select(t.id)}>{t.title}</button>)}
      </div>}
    </aside>
    {panel === 'review' ? <Review courseId={courseId}/> :
      <section className="chat">
        <div className="chat-heading">{threads.find(t => t.id === active)?.title ?? '新会话'}</div>
        <div className="scroll" ref={scroll} onScroll={e => {
          const el = e.currentTarget
          follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 72
        }}>
          <div className="transcript">
            {!messages.length && !loading && <div className="welcome">
              <Sculpture variant={courseId % 4} small/><h1>{course.title}</h1>
              {course.description && <p>{course.description}</p>}
            </div>}
            {messages.map(message => <Bubble key={message.id} courseId={courseId} message={message}/>)}
            {streaming && <div ref={liveText} className="stream" aria-label="生成中"/>}
          </div>
        </div>
        <div className="dock">
          {error && <div role="alert" className="banner banner-error">{error}</div>}
          {!configured ? <Link className="btn btn-primary" to="/settings">配置对话模型</Link> :
          <div className="composer">
            <textarea rows={2} ref={composer} aria-label="课程问题" maxLength={4000} disabled={loading || streaming}
              placeholder={mode === 'auto' ? '问一个课程问题…' : '输入学习主题…'} value={input}
              onChange={e => setInput(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault()
                  void send()
                }
              }}/>
            <div className="tools">
              {modes.map(([key, name, Icon]) => <button key={key} aria-pressed={mode === key} disabled={streaming}
                onClick={() => { setMode(key); composer.current?.focus() }}><Icon/>{name}</button>)}
              {streaming ? <button className="send" aria-label="停止生成" onClick={() => controller.current?.abort()}><Square size={16}/></button> :
                <button className="send" aria-label="发送" disabled={loading || !input.trim()} onClick={send}><ArrowUp/></button>}
            </div>
          </div>}
        </div>
      </section>}
  </div>
}
