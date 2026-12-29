import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ChevronLeft, ChevronRight, FileText, Hash, MapPin, X } from 'lucide-react'
import { CitationImage, sourceKind } from './Source'
import type { Citation } from '../types'
import { computeCitationPlacement } from '../chat/citation-placement.ts'
import type { CitationPlacement } from '../chat/citation-placement.ts'

type Props = {
  citations: Citation[]
  activeIndex: number
  onClose: () => void
  onSelect: (index: number) => void
  anchorRef: React.RefObject<HTMLButtonElement | null>
}

export function CitationCard({ citations, activeIndex, onClose, onSelect, anchorRef }: Props) {
  const cardRef = useRef<HTMLDivElement>(null)
  const [placement, setPlacement] = useState<CitationPlacement | null>(null)

  const position = citations.findIndex(c => c.index === activeIndex)
  const source = position >= 0 ? citations[position] : undefined

  const updatePlacement = useCallback(() => {
    const anchor = anchorRef.current
    const card = cardRef.current
    if (!card) return
    if (!anchor || !anchor.isConnected) {
      onClose()
      return
    }
    const scroller = anchor.closest('.scroll')
    setPlacement(prev => {
      const next = computeCitationPlacement({
        anchorRect: anchor.getBoundingClientRect(),
        cardHeight: card.offsetHeight,
        viewportWidth: window.innerWidth,
        viewportHeight: window.innerHeight,
        boundaryRect: scroller?.getBoundingClientRect(),
      })
      if (!next) {
        // Defer state update out of layout effect via microtask-safe close callback.
        queueMicrotask(onClose)
        return prev
      }
      return prev && Math.abs(prev.left - next.left) < 0.5 && Math.abs(prev.top - next.top) < 0.5
        && prev.above === next.above && prev.width === next.width ? prev : next
    })
  }, [onClose])

  useLayoutEffect(() => {
    updatePlacement()
  }, [updatePlacement, source])

  useEffect(() => {
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => updatePlacement())
    if (cardRef.current) ro.observe(cardRef.current)
    if (anchorRef.current?.parentElement) ro.observe(anchorRef.current.parentElement)
    return () => ro.disconnect()
  }, [anchorRef, updatePlacement])

  useEffect(() => {
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (!target) return
      if (cardRef.current?.contains(target)) return
      if (target instanceof Element && target.closest('button.reference')) return
      onClose()
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (cardRef.current?.querySelector('dialog[open]')) return
      if (event.key === 'Escape') {
        event.preventDefault()
        onClose()
      } else if (event.key === 'ArrowRight' && cardRef.current?.contains(document.activeElement) && citations.length > 1) {
        event.preventDefault()
        onSelect(citations[(position + 1) % citations.length].index)
      } else if (event.key === 'ArrowLeft' && cardRef.current?.contains(document.activeElement) && citations.length > 1) {
        event.preventDefault()
        onSelect(citations[(position - 1 + citations.length) % citations.length].index)
      }
    }
    document.addEventListener('pointerdown', onPointerDown, true)
    window.addEventListener('keydown', onKeyDown)
    window.addEventListener('resize', updatePlacement)
    window.addEventListener('scroll', updatePlacement, true)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true)
      window.removeEventListener('keydown', onKeyDown)
      window.removeEventListener('resize', updatePlacement)
      window.removeEventListener('scroll', updatePlacement, true)
    }
  }, [citations, onClose, onSelect, position, updatePlacement])

  if (!source) return null

  const prevSource = citations.length > 1
    ? citations[(position - 1 + citations.length) % citations.length]
    : undefined
  const nextSource = citations.length > 1
    ? citations[(position + 1) % citations.length]
    : undefined

  return createPortal(
    <div
      ref={cardRef}
      className={'citation-card' + (placement ? (placement.above ? ' is-above' : '') : ' is-measuring')}
      role="dialog"
      aria-modal="false"
      aria-label={`引用 ${source.index} 原文`}
      style={{ position: 'fixed', zIndex: 120, ...(placement ? { left: placement.left, top: placement.top, width: placement.width } : { width: Math.min(460, window.innerWidth - 24) }) }}
      onClick={e => e.stopPropagation()}
    >
      <div className="citation-card-accent" aria-hidden="true" />
      <header className="citation-card-head">
        <span className="citation-card-index">[{source.index}]</span>
        <div className="citation-card-title" title={source.document_title}>
          <FileText size={14} aria-hidden="true" />
          <span>{source.document_title}</span>
        </div>
        <button type="button" className="citation-card-close" aria-label="关闭引用卡片" title="关闭 (Esc)" onClick={onClose}>
          <X size={15} />
        </button>
      </header>

      <div className="citation-card-meta">
        {source.document_version ? (
          <span className="citation-meta-chip"><Hash size={11} aria-hidden="true" />版本 v{source.document_version}</span>
        ) : null}
        <span className="citation-meta-chip is-locator"><MapPin size={11} aria-hidden="true" />{source.locator}</span>
      </div>

      <div className="citation-card-quote">
        {source.visual_id && <CitationImage key={source.visual_id} source={source}/>}
        <div className="citation-card-quote-inner">{source.snippet}</div>
      </div>

      <footer className="citation-card-foot">
        <span className="citation-card-count">
          {sourceKind(source)} · {source.snippet.length} 字{citations.length > 1 ? ` · 引用 ${position + 1}/${citations.length}` : ''}
        </span>
        {prevSource && nextSource ? (
          <div className="citation-card-nav">
            <button type="button" onClick={() => onSelect(prevSource.index)} title={`上一处引用 [${prevSource.index}]（←）`} aria-label={`上一处引用 ${prevSource.index}`}>
              <ChevronLeft size={14} />上一处
            </button>
            <button type="button" onClick={() => onSelect(nextSource.index)} title={`下一处引用 [${nextSource.index}]（→）`} aria-label={`下一处引用 ${nextSource.index}`}>
              下一处<ChevronRight size={14} />
            </button>
          </div>
        ) : null}
      </footer>
    </div>,
    document.body,
  )
}
