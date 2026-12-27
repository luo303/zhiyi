import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createTextThrottle } from '../src/chat/throttle.ts'

test('throttle emits leading immediately, never starves under 16ms token bursts, and flushes on end', () => {
  let clock = 0
  const emitted = []
  const timers = []
  const t = createTextThrottle(55, {
    now: () => clock,
    setTimer: (fn, ms) => {
      const handle = { fn, at: clock + ms, cancelled: false }
      timers.push(handle)
      return handle
    },
    clearTimer: handle => { handle.cancelled = true },
  }, value => emitted.push(value))

  // Simulate 16ms typewriter ticks for 1 second (text grows each tick)
  for (let i = 1; i <= 62; i += 1) {
    t.push('x'.repeat(i))
    clock += 16
    // Fire any timers scheduled up to `clock`
    for (const handle of timers) {
      if (!handle.cancelled && handle.at <= clock) {
        handle.cancelled = true
        handle.fn()
      }
    }
  }
  // Must have updated multiple times during the second (leading + intermediate), NOT stuck at length 1!
  assert.ok(emitted.length >= 15, `expected >= 15 updates during 1s burst, got ${emitted.length}`)
  assert.equal(emitted[0], 'x')
  const lastBeforeFlush = emitted[emitted.length - 1]
  assert.ok(lastBeforeFlush.length < 62)
  t.flush('x'.repeat(62))
  assert.equal(emitted[emitted.length - 1], 'x'.repeat(62))
})
