import { test } from 'node:test'
import assert from 'node:assert/strict'
import { formatSeconds } from '../src/chat/duration.ts'

test('formatSeconds renders whole seconds without decimals', () => {
  assert.equal(formatSeconds(0), '0s')
  assert.equal(formatSeconds(400), '0s')
  assert.equal(formatSeconds(999), '0s')
  assert.equal(formatSeconds(1000), '1s')
  assert.equal(formatSeconds(1499), '1s')
  assert.equal(formatSeconds(1900), '1s')
  assert.equal(formatSeconds(59_400), '59s')
  assert.equal(formatSeconds(61_000), '61s')
  assert.equal(formatSeconds(-500), '0s')
})
