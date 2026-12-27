import { useEffect, useRef, useState } from 'react'
import { typewriterSliceLength, typewriterTick } from './typewriter.ts'

const TICK_MS = 16

/**
 * Smoothly reveal `target` at reading pace while `active` is true.
 *
 * - Event-driven timer scheduling (not rAF, which Chrome freezes in hidden tabs).
 * - Stops its timer once caught up (zero idle polling) and wakes immediately when
 *   new `target` text arrives via the `[target]` effect below.
 * - When the document is hidden or `active` becomes false, snaps to full `target`
 *   immediately so switching tabs/conversations never replays a stale backlog.
 */
export function useTypewriter(target: string, active: boolean): string {
  const [shown, setShown] = useState(target)
  const shownRef = useRef(shown)
  const targetRef = useRef(target)
  targetRef.current = target
  const wakeRef = useRef<(() => void) | null>(null)

  useEffect(() => {
    if (!active || document.hidden) {
      shownRef.current = targetRef.current
      setShown(targetRef.current)
      wakeRef.current = null
      return
    }

    const syncNow = () => {
      shownRef.current = targetRef.current
      setShown(targetRef.current)
    }

    let timer: ReturnType<typeof setTimeout> | null = null
    const clear = () => {
      if (timer !== null) {
        clearTimeout(timer)
        timer = null
      }
    }

    const tick = () => {
      timer = null
      if (!active || document.hidden) {
        syncNow()
        return
      }
      const result = typewriterTick(shownRef.current.length, targetRef.current.length, false, false)
      if (result.nextLength !== shownRef.current.length) {
        shownRef.current = targetRef.current.slice(0, result.nextLength)
        setShown(shownRef.current)
      }
      if (result.nextDelayMs !== null) timer = setTimeout(tick, result.nextDelayMs)
    }

    const schedule = (ms: number) => {
      if (timer !== null) return
      timer = setTimeout(tick, ms)
    }

    // Wake on new token without resetting an already-scheduled tick, keeping ~60fps pacing.
    wakeRef.current = () => {
      const slice = typewriterSliceLength(shownRef.current, targetRef.current)
      if (slice !== shownRef.current.length) {
        shownRef.current = targetRef.current.slice(0, slice)
        setShown(shownRef.current)
      }
      schedule(TICK_MS)
    }

    const onVisibility = () => {
      clear()
      syncNow()
    }
    document.addEventListener('visibilitychange', onVisibility)
    wakeRef.current()

    return () => {
      clear()
      wakeRef.current = null
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [active])

  useEffect(() => {
    if (active) wakeRef.current?.()
  }, [target, active])

  return active ? shown : target
}
