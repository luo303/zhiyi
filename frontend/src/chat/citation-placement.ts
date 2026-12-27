export type CitationRect = { left: number; top: number; right: number; bottom: number; width: number; height: number }
export type CitationPlacement = { left: number; top: number; above: boolean; width: number }

const MARGIN = 12
const GAP = 10

/**
 * Compute viewport-fixed coordinates for the citation popover. Returns null when the
 * anchor badge has scrolled out of its visible scroll container (or viewport), so the
 * caller can dismiss the popover instead of leaving it stranded at the viewport edge.
 */
export function computeCitationPlacement({ anchorRect, cardHeight, viewportWidth, viewportHeight, boundaryRect }: {
  anchorRect: CitationRect
  cardHeight: number
  viewportWidth: number
  viewportHeight: number
  boundaryRect?: CitationRect
}): CitationPlacement | null {
  if (anchorRect.bottom < 0 || anchorRect.top > viewportHeight || anchorRect.right < 0 || anchorRect.left > viewportWidth) return null
  if (boundaryRect && (anchorRect.bottom < boundaryRect.top || anchorRect.top > boundaryRect.bottom)) return null

  const width = Math.max(200, Math.min(460, viewportWidth - MARGIN * 2))
  const spaceBelow = viewportHeight - anchorRect.bottom - GAP - MARGIN
  const spaceAbove = anchorRect.top - GAP - MARGIN
  const above = spaceBelow < Math.min(cardHeight, 200) && spaceAbove > spaceBelow

  let top = above ? anchorRect.top - GAP - cardHeight : anchorRect.bottom + GAP
  top = Math.max(MARGIN, Math.min(top, Math.max(MARGIN, viewportHeight - cardHeight - MARGIN)))

  const left = Math.max(MARGIN, Math.min(anchorRect.left, viewportWidth - width - MARGIN))
  return { left, top, above, width }
}
