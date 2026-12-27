const STEP_NORMAL = 1
const STEP_FAST = 2
const STEP_CATCH_UP = 3
const BACKLOG_FAST = 120
const BACKLOG_CATCH_UP = 280

/** Characters to reveal on this frame given target backlog and completion state. */
export function nextTypewriterLength(current: number, targetLength: number, done: boolean): number {
  if (done || current >= targetLength) return targetLength
  const backlog = targetLength - current
  const step = backlog > BACKLOG_CATCH_UP ? STEP_CATCH_UP : backlog > BACKLOG_FAST ? STEP_FAST : STEP_NORMAL
  return Math.min(targetLength, current + step)
}

/** Common prefix length kept when the underlying target is replaced or shortened. */
export function typewriterSliceLength(shown: string, target: string): number {
  if (target.startsWith(shown)) return shown.length
  const limit = Math.min(shown.length, target.length)
  let prefix = 0
  while (prefix < limit && shown[prefix] === target[prefix]) prefix += 1
  return prefix
}

const TICK_MS = 16

export function typewriterTick(
  currentLength: number,
  targetLength: number,
  done: boolean,
  hidden: boolean,
): { nextLength: number; nextDelayMs: number | null } {
  if (done || hidden) return { nextLength: targetLength, nextDelayMs: null }
  const nextLength = nextTypewriterLength(currentLength, targetLength, false)
  return { nextLength, nextDelayMs: nextLength < targetLength ? TICK_MS : null }
}
