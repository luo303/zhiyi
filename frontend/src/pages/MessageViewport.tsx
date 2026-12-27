import { ArrowDown } from 'lucide-react'
import { useLayoutEffect, useRef, useState, type ReactNode, type UIEvent } from 'react'

const FOLLOW_DISTANCE = 72
const JUMP_BUTTON_DISTANCE = 160

function bottomOffset(el: HTMLElement): number {
  return Math.max(0, el.scrollHeight - el.clientHeight)
}

type Props = {
  resetKey: unknown
  children: ReactNode
}

/**
 * Scroll viewport that follows streaming content only while the user is near the
 * bottom, and exposes a jump-to-bottom button when they scroll away.
 */
export default function MessageViewport({ resetKey, children }: Props) {
  const viewportRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)
  const followsLatest = useRef(true)
  const [showJump, setShowJump] = useState(false)

  useLayoutEffect(() => {
    const viewport = viewportRef.current
    const content = contentRef.current
    if (!viewport || !content) return
    followsLatest.current = true
    viewport.scrollTop = bottomOffset(viewport)
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => {
      const bottom = bottomOffset(viewport)
      if (followsLatest.current) viewport.scrollTop = bottom
      else setShowJump(bottom - viewport.scrollTop > JUMP_BUTTON_DISTANCE)
    })
    observer.observe(viewport)
    observer.observe(content)
    return () => observer.disconnect()
  }, [resetKey])

  function handleScroll(event: UIEvent<HTMLDivElement>) {
    const viewport = event.currentTarget
    const distance = bottomOffset(viewport) - viewport.scrollTop
    followsLatest.current = distance <= FOLLOW_DISTANCE
    setShowJump(distance > JUMP_BUTTON_DISTANCE)
  }

  function jumpToBottom() {
    const viewport = viewportRef.current
    if (!viewport) return
    const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    followsLatest.current = true
    setShowJump(false)
    // Smooth scroll relies on rAF, which Chrome pauses in hidden tabs; jump directly there.
    if (!reduceMotion && !document.hidden && typeof viewport.scrollTo === 'function') {
      viewport.scrollTo({ top: bottomOffset(viewport), behavior: 'smooth' })
    } else {
      viewport.scrollTop = bottomOffset(viewport)
    }
  }

  return <div className="viewport-shell">
    <div className="scroll" ref={viewportRef} role="region" aria-label="会话消息" tabIndex={0} onScroll={handleScroll}>
      <div ref={contentRef} className="transcript">{children}</div>
    </div>
    {showJump ? <button type="button" className="jump-bottom" aria-label="回到底部" title="回到底部" onClick={jumpToBottom}>
      <ArrowDown size={16} aria-hidden="true" />
    </button> : null}
  </div>
}
