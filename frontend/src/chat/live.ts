import type { LiveTurn } from './turn'

type LiveEntry = {
  turn: LiveTurn
  controller: AbortController
}

const entries = new Map<number, LiveEntry>()
const listeners = new Set<() => void>()

let cachedIds: number[] = []
let cachedIdsKey = ''

function emit(): void {
  for (const listener of listeners) listener()
}

export function subscribeLive(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function getLiveTurn(conversationId: number | undefined | null): LiveTurn | null {
  if (conversationId === undefined || conversationId === null) return null
  return entries.get(conversationId)?.turn ?? null
}

export function liveControllerOf(conversationId: number | undefined | null): AbortController | null {
  if (conversationId === undefined || conversationId === null) return null
  return entries.get(conversationId)?.controller ?? null
}

export function getLiveConversationIds(): number[] {
  const key = [...entries.keys()].sort((a, b) => a - b).join(',')
  if (key !== cachedIdsKey) {
    cachedIdsKey = key
    cachedIds = key ? key.split(',').map(Number) : []
  }
  return cachedIds
}

export function startLive(conversationId: number, turn: LiveTurn, controller: AbortController): void {
  entries.set(conversationId, { turn, controller })
  emit()
}

export function patchLive(
  conversationId: number,
  controller: AbortController,
  updater: (turn: LiveTurn) => LiveTurn,
): void {
  const current = entries.get(conversationId)
  if (!current || current.controller !== controller) return
  const next = updater(current.turn)
  if (next === current.turn) return
  entries.set(conversationId, { ...current, turn: next })
  emit()
}

export function clearLive(conversationId: number, controller: AbortController): void {
  const current = entries.get(conversationId)
  if (!current || current.controller !== controller) return
  entries.delete(conversationId)
  emit()
}

/** Stop every active stream (e.g. on logout or account switch) and clear memory. */
export function resetLiveStore(): void {
  for (const entry of entries.values()) entry.controller.abort()
  if (entries.size > 0) {
    entries.clear()
    emit()
  }
}
