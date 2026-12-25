import { useEffect, useRef, useState } from 'react'
import type { ChangeEvent, KeyboardEvent, ReactNode } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  createConversation,
  errorMessage,
  getConversation,
  getConversations,
  getCourse,
  getDocuments,
  getModelSettings,
  retryDocument,
  streamMessage,
  uploadDocument,
} from '../api'
import { formatBytes, formatDate } from '../format'
import type {
  Citation,
  Conversation,
  Course,
  DocumentItem,
  Message,
  ModelSettings,
} from '../types'

const CITATION_RE = /(\[\d{1,3}\]|【\d{1,3}】)/g

const STATUS_LABELS: Record<DocumentItem['status'], string> = {
  processing: '处理中',
  ready: '就绪',
  failed: '失败',
}

function AnswerText({ text }: { text: string }) {
  const parts: ReactNode[] = []
  let lastIndex = 0
  CITATION_RE.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = CITATION_RE.exec(text)) !== null) {
    if (match.index > lastIndex) parts.push(text.slice(lastIndex, match.index))
    parts.push(
      <span className="inline-citation" key={`${match.index}-${match[0]}`}>
        {match[0]}
      </span>,
    )
    lastIndex = match.index + match[0].length
  }
  if (lastIndex < text.length) parts.push(text.slice(lastIndex))
  return <>{parts}</>
}

function Citations({ citations }: { citations: Citation[] }) {
  return (
    <div className="citations">
      <div className="citations-title">引用资料</div>
      <ol className="citation-list">
        {citations.map((citation) => (
          <li className="citation" key={citation.index}>
            <div className="citation-title">
              [{citation.index}] {citation.document_title} · {citation.locator}
            </div>
            <div className="citation-snippet">{citation.snippet}</div>
          </li>
        ))}
      </ol>
    </div>
  )
}

function MessageBubble({ message }: { message: Message }) {
  const isUser = message.role === 'user'
  return (
    <div className={`message ${isUser ? 'message-user' : 'message-assistant'}`}>
      <div className="message-role">{isUser ? '你' : '知忆'}</div>
      <div className="message-bubble">
        <div className="answer">{isUser ? message.content : <AnswerText text={message.content} />}</div>
        {!isUser && message.pending && !message.content && (
          <div className="typing">正在检索课程资料并生成回答…</div>
        )}
        {!isUser && message.citations.length > 0 && <Citations citations={message.citations} />}
      </div>
    </div>
  )
}

export default function CoursePage() {
  const { courseId: rawCourseId } = useParams<{ courseId: string }>()
  const courseId = Number(rawCourseId)
  const [course, setCourse] = useState<Course | null>(null)
  const [documents, setDocuments] = useState<DocumentItem[]>([])
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [activeConversationId, setActiveConversationId] = useState<number | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [modelSettings, setModelSettings] = useState<ModelSettings | null>(null)
  const [loading, setLoading] = useState(true)
  const [pageError, setPageError] = useState('')
  const [docsError, setDocsError] = useState('')
  const [chatError, setChatError] = useState('')
  const [uploading, setUploading] = useState(false)
  const [streaming, setStreaming] = useState(false)
  const [input, setInput] = useState('')
  const messagesRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!Number.isFinite(courseId) || courseId <= 0) {
      setPageError('课程不存在')
      setLoading(false)
      return
    }
    let cancelled = false
    ;(async () => {
      try {
        const [courseData, documentsData, conversationsData, modelData] = await Promise.all([
          getCourse(courseId),
          getDocuments(courseId),
          getConversations(courseId),
          getModelSettings(),
        ])
        if (cancelled) return
        setCourse(courseData)
        setDocuments(documentsData)
        setConversations(conversationsData)
        setModelSettings(modelData)
        if (conversationsData.length > 0) {
          const detail = await getConversation(conversationsData[0].id)
          if (cancelled) return
          setActiveConversationId(detail.id)
          setMessages(detail.messages ?? [])
        }
      } catch (err) {
        if (!cancelled) setPageError(errorMessage(err))
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [courseId])

  const hasProcessing = documents.some((document) => document.status === 'processing')

  useEffect(() => {
    if (!hasProcessing) return
    const timer = window.setInterval(() => {
      getDocuments(courseId).then(setDocuments).catch(() => undefined)
    }, 1500)
    return () => window.clearInterval(timer)
  }, [courseId, hasProcessing])

  const lastMessage = messages[messages.length - 1]
  useEffect(() => {
    const element = messagesRef.current
    if (element) element.scrollTop = element.scrollHeight
  }, [messages, lastMessage?.content])

  async function handleUpload(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    setUploading(true)
    setDocsError('')
    try {
      const created = await uploadDocument(courseId, file)
      setDocuments((previous) => [created, ...previous])
    } catch (err) {
      setDocsError(errorMessage(err))
    } finally {
      setUploading(false)
    }
  }

  async function handleRetry(documentId: number) {
    setDocsError('')
    try {
      const updated = await retryDocument(documentId)
      setDocuments((previous) =>
        previous.map((document) => (document.id === updated.id ? updated : document)),
      )
    } catch (err) {
      setDocsError(errorMessage(err))
    }
  }

  async function handleNewConversation() {
    if (streaming) return
    setChatError('')
    try {
      const created = await createConversation(courseId)
      setConversations((previous) => [created, ...previous])
      setActiveConversationId(created.id)
      setMessages([])
    } catch (err) {
      setChatError(errorMessage(err))
    }
  }

  async function handleSelectConversation(event: ChangeEvent<HTMLSelectElement>) {
    const value = event.target.value
    if (!value) return
    setChatError('')
    try {
      const detail = await getConversation(Number(value))
      setActiveConversationId(detail.id)
      setMessages(detail.messages ?? [])
    } catch (err) {
      setChatError(errorMessage(err))
    }
  }

  async function handleSend() {
    const content = input.trim()
    if (!content || streaming || !course || !modelSettings?.configured) return
    setChatError('')
    setStreaming(true)
    setInput('')
    let targetConversationId: number | null = activeConversationId
    try {
      if (targetConversationId === null) {
        const created = await createConversation(courseId)
        targetConversationId = created.id
        setActiveConversationId(created.id)
        setConversations((previous) => [created, ...previous])
      }
      const assistantKey = `local-assistant-${Date.now()}`
      const optimisticUser: Message = {
        id: `local-user-${Date.now()}`,
        role: 'user',
        content,
        citations: [],
      }
      const optimisticAssistant: Message = {
        id: assistantKey,
        role: 'assistant',
        content: '',
        citations: [],
        pending: true,
      }
      setMessages((previous) => [...previous, optimisticUser, optimisticAssistant])
      await streamMessage(targetConversationId, content, {
        onToken: (delta) =>
          setMessages((previous) =>
            previous.map((message) =>
              message.id === assistantKey
                ? { ...message, content: message.content + delta }
                : message,
            ),
          ),
        onCitations: (citations) =>
          setMessages((previous) =>
            previous.map((message) =>
              message.id === assistantKey ? { ...message, citations } : message,
            ),
          ),
        onDone: (payload) =>
          setMessages((previous) =>
            previous.map((message) =>
              message.id === assistantKey
                ? { ...message, id: payload.message_id, pending: false }
                : message,
            ),
          ),
        onError: (message) => {
          setChatError(message)
          setMessages((previous) =>
            previous.map((item) =>
              item.id === assistantKey ? { ...item, pending: false } : item,
            ),
          )
        },
      })
    } catch (err) {
      setChatError(errorMessage(err))
    } finally {
      setStreaming(false)
      if (targetConversationId !== null) {
        try {
          const [freshConversations, freshConversation] = await Promise.all([
            getConversations(courseId),
            getConversation(targetConversationId),
          ])
          setConversations(freshConversations)
          setActiveConversationId(freshConversation.id)
          setMessages(freshConversation.messages ?? [])
        } catch {
          // Keep the locally streamed messages if refreshing fails.
        }
      }
    }
  }

  function handleComposerKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      void handleSend()
    }
  }

  if (loading) {
    return (
      <div className="page">
        <div className="loading">加载中…</div>
      </div>
    )
  }

  if (pageError || !course) {
    return (
      <div className="page">
        <div className="banner banner-error">{pageError || '课程不存在'}</div>
        <Link className="btn btn-secondary" to="/">返回课程列表</Link>
      </div>
    )
  }

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <Link className="back-link" to="/">← 返回课程列表</Link>
          <h1 className="page-title">{course.title}</h1>
          {course.description && <p className="page-subtitle">{course.description}</p>}
        </div>
        <Link className="btn btn-secondary" to="/settings">模型设置</Link>
      </div>
      {!modelSettings?.configured && (
        <div className="banner banner-warning">
          尚未配置对话模型。请先到 <Link to="/settings">模型设置</Link> 填写 OpenAI 兼容接口、模型和 API Key。
        </div>
      )}
      <div className="course-layout">
        <section className="panel doc-panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">课程资料</h2>
              <p className="muted small">支持 PDF、Markdown、PPTX、DOCX</p>
            </div>
            <label className={`btn btn-primary upload-button${uploading ? ' disabled' : ''}`}>
              {uploading ? '上传中…' : '上传文档'}
              <input
                type="file"
                accept=".pdf,.md,.markdown,.docx,.pptx"
                onChange={handleUpload}
                disabled={uploading}
              />
            </label>
          </div>
          {docsError && <div className="banner banner-error">{docsError}</div>}
          <div className="doc-list">
            {documents.length === 0 ? (
              <div className="empty-state">还没有上传文档。上传后会显示解析状态。</div>
            ) : (
              documents.map((document) => (
                <div className="doc-item" key={document.id}>
                  <div className="doc-top">
                    <div className="doc-name" title={document.filename}>
                      {document.filename}
                    </div>
                    <span className={`status status-${document.status}`}>
                      {STATUS_LABELS[document.status]}
                    </span>
                  </div>
                  <div className="doc-meta">
                    {formatBytes(document.size_bytes)} · 上传于 {formatDate(document.created_at)}
                    {document.status === 'ready' && ` · ${document.chunk_count} 个片段`}
                  </div>
                  {document.status === 'failed' && (
                    <div className="doc-error">
                      <span>{document.error ?? '处理失败'}</span>
                      <button
                        className="btn btn-ghost btn-small"
                        type="button"
                        onClick={() => void handleRetry(document.id)}
                      >
                        重试
                      </button>
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        </section>
        <section className="panel chat-panel">
          <div className="panel-header chat-header">
            <h2 className="panel-title">课程问答</h2>
            <div className="chat-toolbar">
              <select
                className="select"
                value={activeConversationId ? String(activeConversationId) : ''}
                onChange={handleSelectConversation}
                disabled={streaming}
                aria-label="选择会话"
              >
                {conversations.length === 0 && <option value="">暂无会话</option>}
                {conversations.map((conversation) => (
                  <option key={conversation.id} value={conversation.id}>
                    {conversation.title}
                  </option>
                ))}
              </select>
              <button
                className="btn btn-secondary"
                type="button"
                onClick={() => void handleNewConversation()}
                disabled={streaming}
              >
                新建会话
              </button>
            </div>
          </div>
          {chatError && <div className="banner banner-error">{chatError}</div>}
          <div className="messages" ref={messagesRef}>
            {messages.length === 0 ? (
              <div className="empty-state">
                还没有消息。输入问题开始提问；回答会引用当前课程中已就绪的资料。
              </div>
            ) : (
              messages.map((message) => <MessageBubble key={message.id} message={message} />)
            )}
          </div>
          <div className="composer">
            <textarea
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={handleComposerKeyDown}
              disabled={!modelSettings?.configured || streaming}
              placeholder={modelSettings?.configured ? '输入问题，Enter 发送，Shift+Enter 换行' : '请先在模型设置中配置对话模型'}
              rows={3}
              maxLength={4000}
            />
            <button
              className="btn btn-primary"
              type="button"
              onClick={() => void handleSend()}
              disabled={streaming || !modelSettings?.configured || !input.trim()}
            >
              {streaming ? '回答中…' : '发送'}
            </button>
          </div>
          <div className="muted small composer-hint">
            回答只基于当前课程中已就绪的资料。对话完成后会在后台提炼长期记忆，可在{' '}
            <Link to="/memory">记忆</Link> 页查看或关闭。
          </div>
        </section>
      </div>
    </div>
  )
}
