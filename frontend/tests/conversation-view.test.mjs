import test from 'node:test'
import assert from 'node:assert/strict'
import { resolveConversationView } from '../src/chat/conversation-view.ts'

test('welcome renders only when no conversation is selected and initial load finished', () => {
  assert.equal(resolveConversationView({ active: undefined, hasCachedHistory: false, hasLiveTurn: false, loading: false }), 'welcome')
  assert.equal(resolveConversationView({ active: undefined, hasCachedHistory: false, hasLiveTurn: false, loading: true }), 'loading')
})

test('switching to an uncached conversation shows loading placeholder, never welcome', () => {
  assert.equal(resolveConversationView({ active: 12, hasCachedHistory: false, hasLiveTurn: false, loading: false }), 'loading')
})

test('cached conversation renders immediately even while refreshing', () => {
  assert.equal(resolveConversationView({ active: 12, hasCachedHistory: true, hasLiveTurn: false, loading: false }), 'ready')
  assert.equal(resolveConversationView({ active: 12, hasCachedHistory: true, hasLiveTurn: true, loading: false }), 'ready')
})

test('newly created conversation with live stream does not flash loading placeholder', () => {
  assert.equal(resolveConversationView({ active: 99, hasCachedHistory: false, hasLiveTurn: true, loading: false }), 'ready')
})
