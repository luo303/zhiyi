import type { ToolTraceItem } from '../types'

export type ReasoningTimelineEntry =
  | { type: 'text'; text: string }
  | { type: 'tools'; items: ToolTraceItem[] }

/**
 * Interleave reasoning text with tool-call clusters in chronological order.
 *
 * Position comes from `reasoning_chars` (recorded by chat.py when a tool call is
 * first seen, relative to the persisted `reasoning` string, so streaming and
 * history reload produce the exact same order). Tools sharing an offset (e.g.
 * parallel calls in one round) share one cluster; items without an offset from
 * older servers fall back to the end in arrival order.
 */
export function buildReasoningTimeline(
  reasoning: string,
  toolTrace: readonly ToolTraceItem[],
): ReasoningTimelineEntry[] {
  if (!toolTrace.length) {
    return reasoning ? [{ type: 'text', text: reasoning }] : []
  }

  const decorated = toolTrace.map((item, index) => {
    const raw = item.reasoning_chars
    const hasOffset = typeof raw === 'number' && Number.isFinite(raw)
    const pos = hasOffset ? Math.max(0, Math.min(reasoning.length, Math.floor(raw))) : reasoning.length
    return { item, index, pos, rank: hasOffset ? 0 : 1 }
  })
  decorated.sort((a, b) => a.rank - b.rank || a.pos - b.pos || a.index - b.index)

  const entries: ReasoningTimelineEntry[] = []
  let cursor = 0
  let i = 0
  while (i < decorated.length) {
    const { pos, rank } = decorated[i]
    const group: ToolTraceItem[] = []
    while (i < decorated.length && decorated[i].pos === pos && decorated[i].rank === rank) {
      group.push(decorated[i].item)
      i += 1
    }
    if (pos > cursor) {
      entries.push({ type: 'text', text: reasoning.slice(cursor, pos) })
    }
    entries.push({ type: 'tools', items: group })
    cursor = pos
  }
  if (cursor < reasoning.length) {
    entries.push({ type: 'text', text: reasoning.slice(cursor) })
  }
  return entries
}
