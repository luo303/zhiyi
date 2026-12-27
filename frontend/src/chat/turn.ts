import type { Citation, Message, Mode, StudyItem, ToolTraceItem } from '../types'

export type TurnStatus = 'streaming' | 'completed' | 'stopped' | 'failed'

export type LiveTurn = {
  id: string
  question: string
  mode: Mode
  phase: 'retrieving' | 'thinking' | 'writing' | string
  answer: string
  reasoning: string
  citations: Citation[]
  citationsVerified: boolean
  toolTrace: ToolTraceItem[]
  items: StudyItem[]
  userMessageId?: number
  messageId?: number
  status: TurnStatus
  error?: string
  reasoningMs: number
  reasoningStartedAt?: number
  elapsedMs: number
}

export type StreamEvent =
  | { type: 'status'; stage: string }
  | { type: 'user'; message_id: number }
  | { type: 'sources'; citations: Citation[] }
  | { type: 'tool'; item: ToolTraceItem }
  | { type: 'reasoning'; delta: string }
  | { type: 'token'; delta: string }
  | { type: 'citations'; citations: Citation[] }
  | {
      type: 'done'
      payload: {
        conversation_id?: number
        message_id: number
        content: string
        reasoning: string
        citations: Citation[]
        items: StudyItem[]
        status: string
        elapsed_ms: number
        reasoning_ms: number
        tool_trace?: ToolTraceItem[]
      }
    }
  | { type: 'error'; message: string }

export function createLiveTurn(id: string, question: string, mode: Mode): LiveTurn {
  return {
    id,
    question,
    mode,
    phase: 'retrieving',
    answer: '',
    reasoning: '',
    citations: [],
    citationsVerified: false,
    toolTrace: [],
    items: [],
    status: 'streaming',
    reasoningMs: 0,
    elapsedMs: 0,
  }
}

export function applyStreamEvent(turn: LiveTurn, event: StreamEvent): LiveTurn {
  switch (event.type) {
    case 'status':
      if (event.stage === 'retrieving' || event.stage === 'thinking' || event.stage === 'writing') {
        return {
          ...turn,
          phase: event.stage,
          reasoningStartedAt: event.stage === 'thinking' ? (turn.reasoningStartedAt ?? Date.now()) : turn.reasoningStartedAt,
        }
      }
      return turn
    case 'user':
      return { ...turn, userMessageId: event.message_id }
    case 'sources':
      return { ...turn, citations: event.citations }
    case 'tool': {
      const idx = turn.toolTrace.findIndex(item => item.call_id === event.item.call_id)
      const prev = idx >= 0 ? turn.toolTrace[idx] : undefined
      const nextItem = prev?.reasoning_chars !== undefined
        ? { ...event.item, reasoning_chars: prev.reasoning_chars }
        : event.item
      const next = [...turn.toolTrace]
      if (idx >= 0) next[idx] = nextItem
      else next.push(nextItem)
      return { ...turn, toolTrace: next }
    }
    case 'reasoning':
      return {
        ...turn,
        reasoning: turn.reasoning + event.delta,
        phase: turn.answer ? turn.phase : 'thinking',
        reasoningStartedAt: turn.reasoningStartedAt ?? Date.now(),
      }
    case 'token': {
      const reasoningMs = turn.reasoningMs > 0
        ? turn.reasoningMs
        : turn.reasoningStartedAt !== undefined
          ? Math.max(0, Date.now() - turn.reasoningStartedAt)
          : 0
      return { ...turn, answer: turn.answer + event.delta, phase: 'writing', reasoningMs }
    }
    case 'citations':
      return { ...turn, citations: event.citations, citationsVerified: true }
    case 'done': {
      const { payload } = event
      const status: TurnStatus = payload.status === 'stopped' ? 'stopped' : 'completed'
      return {
        ...turn,
        answer: payload.content,
        reasoning: payload.reasoning ?? turn.reasoning,
        citations: payload.citations ?? turn.citations,
        citationsVerified: true,
        items: payload.items ?? [],
        messageId: payload.message_id,
        status,
        phase: 'writing',
        reasoningMs: payload.reasoning_ms || turn.reasoningMs,
        elapsedMs: payload.elapsed_ms ?? turn.elapsedMs,
        toolTrace: payload.tool_trace ?? turn.toolTrace,
      }
    }
    case 'error':
      return { ...turn, status: 'failed', error: event.message }
    default:
      return turn
  }
}

export function liveTurnToMessage(turn: LiveTurn): Message {
  return {
    id: turn.messageId ?? `live-${turn.id}`,
    role: 'assistant',
    content: turn.answer,
    reasoning: turn.reasoning,
    status: turn.status === 'streaming' ? 'completed' : turn.status,
    citations: turn.citations,
    items: turn.items,
    streaming: turn.status === 'streaming',
    error: turn.error,
    phase: turn.phase,
    citationsVerified: turn.citationsVerified,
    mode: turn.mode,
    toolTrace: turn.toolTrace,
    reasoningMs: turn.reasoningMs,
    reasoningStartedAt: turn.reasoningStartedAt,
    elapsedMs: turn.elapsedMs,
  }
}

/**
 * Combine persisted conversation messages with the live in-flight turn without
 * duplicating either the user bubble or an already-settled assistant bubble.
 */
export function mergeHistoryWithLive(messages: Message[], live: LiveTurn | null | undefined): Message[] {
  if (!live) return messages

  const result = [...messages]
  // Already present as a persisted assistant message.
  if (live.messageId !== undefined && result.some(m => m.role === 'assistant' && m.id === live.messageId)) {
    return result
  }

  // Find our turn's user message (by server id or the trailing optimistic bubble).
  let userIdx = -1
  if (live.userMessageId !== undefined) {
    userIdx = result.findIndex(m => m.id === live.userMessageId && m.role === 'user')
  }
  if (userIdx < 0) {
    const last = result[result.length - 1]
    if (last && last.role === 'user') {
      const isOptimistic = typeof last.id === 'string' && last.id.startsWith('local-')
      if (isOptimistic || live.userMessageId === undefined) {
        userIdx = result.length - 1
        if (live.userMessageId !== undefined) result[userIdx] = { ...last, id: live.userMessageId }
      }
    }
  }

  if (userIdx >= 0) {
    // If an assistant answer for THIS user message is already persisted, do not append live again.
    const nextUserOffset = result.findIndex((m, idx) => idx > userIdx && m.role === 'user')
    const sliceEnd = nextUserOffset < 0 ? result.length : nextUserOffset
    const hasAssistantAfterUser = result.slice(userIdx + 1, sliceEnd).some(m => m.role === 'assistant')
    if (hasAssistantAfterUser) return result

    result.push(liveTurnToMessage(live))
    return result
  }

  result.push({
    id: live.userMessageId ?? `local-${live.id}`,
    role: 'user',
    content: live.question,
    citations: [],
  })
  result.push(liveTurnToMessage(live))
  return result
}
