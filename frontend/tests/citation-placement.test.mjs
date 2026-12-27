import test from 'node:test'
import assert from 'node:assert/strict'
import { computeCitationPlacement } from '../src/chat/citation-placement.ts'

const rect = (left, top, width, height) => ({ left, top, right: left + width, bottom: top + height, width, height })

test('places card below anchor when space allows', () => {
  const p = computeCitationPlacement({ anchorRect: rect(300, 200, 20, 16), cardHeight: 220, viewportWidth: 1440, viewportHeight: 900 })
  assert.ok(p)
  assert.equal(p.above, false)
  assert.equal(p.top, 226)
  assert.equal(p.left, 300)
  assert.equal(p.width, 460)
})

test('flips above anchor when space below is tight', () => {
  const p = computeCitationPlacement({ anchorRect: rect(300, 820, 20, 16), cardHeight: 220, viewportWidth: 1440, viewportHeight: 900 })
  assert.ok(p)
  assert.equal(p.above, true)
  assert.equal(p.top, 820 - 10 - 220)
})

test('clamps card inside narrow mobile viewport without horizontal overflow', () => {
  const p = computeCitationPlacement({ anchorRect: rect(340, 300, 20, 16), cardHeight: 240, viewportWidth: 390, viewportHeight: 780 })
  assert.ok(p)
  assert.ok(p.left >= 12)
  assert.ok(p.left + p.width <= 390 - 12)
})

test('returns null when anchor scrolled out of its scroll container or viewport', () => {
  const anchor = rect(300, 420, 20, 16)
  // Scrolled above the visible chat scroll container
  assert.equal(computeCitationPlacement({ anchorRect: rect(300, 30, 20, 16), cardHeight: 220, viewportWidth: 1440, viewportHeight: 900, boundaryRect: rect(0, 120, 1440, 700) }), null)
  // Scrolled below the visible chat scroll container
  assert.equal(computeCitationPlacement({ anchorRect: rect(300, 840, 20, 16), cardHeight: 220, viewportWidth: 1440, viewportHeight: 900, boundaryRect: rect(0, 120, 1440, 700) }), null)
  // Off-viewport horizontally
  assert.equal(computeCitationPlacement({ anchorRect: rect(-60, 300, 20, 16), cardHeight: 220, viewportWidth: 1440, viewportHeight: 900 }), null)
  assert.ok(computeCitationPlacement({ anchorRect: anchor, cardHeight: 220, viewportWidth: 1440, viewportHeight: 900, boundaryRect: rect(0, 120, 1440, 700) }))
})
