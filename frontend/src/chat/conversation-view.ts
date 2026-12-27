export type ConversationViewState = 'welcome' | 'loading' | 'ready'

/**
 * Decide what the message pane renders for the current conversation selection.
 * `welcome` is reserved for the explicit "new conversation" state (active === undefined)
 * after initial course/thread loading finishes — never for an existing thread whose
 * history has not arrived yet, so switching threads never flashes the welcome hero.
 */
export function resolveConversationView({ active, hasCachedHistory, hasLiveTurn, loading }: {
  active: number | undefined
  hasCachedHistory: boolean
  hasLiveTurn: boolean
  loading: boolean
}): ConversationViewState {
  if (active === undefined) return loading ? 'loading' : 'welcome'
  if (hasCachedHistory || hasLiveTurn) return 'ready'
  return 'loading'
}
