import { errorMessage, getConversation, getConversations, streamMessage } from '../api.ts'
import type { Message, Mode } from '../types'
import { applyStreamEvent, createLiveTurn, type LiveTurn } from './turn.ts'
import { clearLive, liveControllerOf, patchLive, startLive } from './live.ts'

export type RunStreamDeps = {
  streamMessage: typeof streamMessage
  getConversation: typeof getConversation
  getConversations: typeof getConversations
  wait: (ms: number) => Promise<void>
  onSettled?: (conversationId: number, messages: Message[]) => void
  onError?: (conversationId: number, message: string, retryQuestion: string) => void
  onConversationsChanged?: (list: Awaited<ReturnType<typeof getConversations>>) => void
}

export type RunStreamInput = {
  courseId: number
  conversationId: number
  question: string
  mode: Mode
}

const defaultDeps: RunStreamDeps = {
  streamMessage,
  getConversation,
  getConversations,
  wait: ms => new Promise(resolve => setTimeout(resolve, ms)),
}

/**
 * Sync persisted messages from PostgreSQL after a stop, provider error, or network
 * interruption. Retries briefly because the server's disconnect handler may write
 * the partial assistant message a few milliseconds after the socket closes.
 */
export async function syncPersistedTurn(
  conversationId: number,
  deps: RunStreamDeps,
  options: { expectAssistant?: boolean } = {},
): Promise<Message[] | null> {
  const maxAttempts = options.expectAssistant === false ? 1 : 4
  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    try {
      const detail = await deps.getConversation(conversationId)
      const lastUserIdx = detail.messages.map(m => m.role).lastIndexOf('user')
      const hasUser = lastUserIdx >= 0
      const hasAssistantAfter = hasUser && detail.messages.slice(lastUserIdx + 1).some(m => m.role === 'assistant')
      if (options.expectAssistant === false ? hasUser : hasAssistantAfter) {
        return detail.messages
      }
    } catch {
      // Network might still be recovering; retry.
    }
    if (attempt < maxAttempts - 1) await deps.wait(120 * (attempt + 1))
  }
  try {
    const detail = await deps.getConversation(conversationId)
    return detail.messages
  } catch {
    return null
  }
}

export async function runCourseTurn(input: RunStreamInput, overrides: Partial<RunStreamDeps> = {}): Promise<void> {
  const deps: RunStreamDeps = { ...defaultDeps, ...overrides }
  const { courseId, conversationId, question, mode } = input
  if (liveControllerOf(conversationId)) return

  const controller = new AbortController()
  let current: LiveTurn = createLiveTurn(String(Date.now()) + '-' + Math.random().toString(36).slice(2, 6), question, mode)
  startLive(conversationId, current, controller)

  const dispatch = (event: Parameters<typeof applyStreamEvent>[1]) => {
    if (controller.signal.aborted && event.type !== 'done') return
    patchLive(conversationId, controller, prev => {
      current = applyStreamEvent(prev, event)
      return current
    })
  }

  const refreshConversations = () => {
    deps.getConversations(courseId)
      .then(list => deps.onConversationsChanged?.(list))
      .catch(() => undefined)
  }

  try {
    await deps.streamMessage(conversationId, question, {
      onStatus: stage => dispatch({ type: 'status', stage }),
      onUser: messageId => {
        dispatch({ type: 'user', message_id: messageId })
        // Persisted user message has a real DB id now; keep side lists fresh once.
        if (messageId) refreshConversations()
      },
      onSources: citations => dispatch({ type: 'sources', citations }),
      onTool: item => dispatch({ type: 'tool', item }),
      onReasoning: delta => dispatch({ type: 'reasoning', delta }),
      onToken: delta => dispatch({ type: 'token', delta }),
      onCitations: citations => dispatch({ type: 'citations', citations }),
      onDone: payload => dispatch({ type: 'done', payload }),
      onError: message => dispatch({ type: 'error', message }),
    }, mode, controller.signal)

    // Normal completion: persist canonical transcript to state BEFORE clearing live
    // so the UI never flashes an empty answer between the two renders.
    const settled = await syncPersistedTurn(conversationId, deps)
    if (settled) deps.onSettled?.(conversationId, settled)
    clearLive(conversationId, controller)
  } catch (error) {
    const aborted = controller.signal.aborted || (error instanceof DOMException && error.name === 'AbortError')
    // Backend persists partial assistant rows only when answer text is non-empty;
    // if the user stops during retrieval/thinking, skip the 1.2s polling loop.
    const expectAssistant = current.answer.trim().length > 0
    const settled = await syncPersistedTurn(conversationId, deps, { expectAssistant })
    if (settled) deps.onSettled?.(conversationId, settled)
    clearLive(conversationId, controller)
    const message = aborted ? '' : errorMessage(error)
    if (message) deps.onError?.(conversationId, message, question)
  } finally {
    clearLive(conversationId, controller)
    refreshConversations()
  }
}

export function stopCourseTurn(conversationId: number): void {
  liveControllerOf(conversationId)?.abort()
}
