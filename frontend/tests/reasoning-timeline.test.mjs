import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildReasoningTimeline } from '../src/chat/reasoning-timeline.ts'
import { applyStreamEvent, createLiveTurn } from '../src/chat/turn.ts'

function tool(callId, reasoningChars, extra = {}) {
  return {
    call_id: callId,
    round: 1,
    name: 'search_hybrid',
    label: '混合检索资料',
    status: 'done',
    detail: '召回 8 个片段',
    duration_ms: 120,
    ...(reasoningChars === undefined ? {} : { reasoning_chars: reasoningChars }),
    ...extra,
  }
}

test('timeline interleaves text segments and tool clusters in chronological order', () => {
  const p1 = '先查看资料列表'
  const p2 = '接着阅读关键章节'
  const p3 = '核对细节后准备作答'
  const reasoning = p1 + p2 + p3
  const items = buildReasoningTimeline(reasoning, [
    tool('a', p1.length),
    tool('b', (p1 + p2).length),
  ])
  assert.deepEqual(items.map(i => i.type), ['text', 'tools', 'text', 'tools', 'text'])
  assert.equal(items[0].text, p1)
  assert.deepEqual(items[1].items.map(i => i.call_id), ['a'])
  assert.equal(items[2].text, p2)
  assert.deepEqual(items[3].items.map(i => i.call_id), ['b'])
  assert.equal(items[4].text, p3)
})

test('parallel tools sharing an offset group into one cluster, including offset 0', () => {
  const p1 = '先检索一轮'
  const p2 = '补充阅读'
  const items = buildReasoningTimeline(p1 + p2, [
    tool('t0', 0),
    tool('a', p1.length),
    tool('b', p1.length),
    tool('c', p1.length),
  ])
  assert.deepEqual(items.map(i => i.type), ['tools', 'text', 'tools', 'text'])
  assert.deepEqual(items[0].items.map(i => i.call_id), ['t0'])
  assert.equal(items[1].text, p1)
  assert.deepEqual(items[2].items.map(i => i.call_id), ['a', 'b', 'c'])
  assert.equal(items[3].text, p2)
})

test('tools without reasoning text render as a single cluster and legacy items without offset go last', () => {
  const onlyTools = buildReasoningTimeline('', [tool('a', 0), tool('b', 0)])
  assert.deepEqual(onlyTools.map(i => i.type), ['tools'])
  assert.equal(onlyTools[0].items.length, 2)

  const legacy = buildReasoningTimeline('完整思考内容', [
    tool('late', undefined),
    tool('early', 2),
  ])
  assert.deepEqual(legacy.map(i => i.type), ['text', 'tools', 'text', 'tools'])
  assert.equal(legacy[0].text, '完整')
  assert.deepEqual(legacy[1].items.map(i => i.call_id), ['early'])
  assert.equal(legacy[2].text, '思考内容')
  assert.deepEqual(legacy[3].items.map(i => i.call_id), ['late'])
})

test('out-of-range offsets are clamped and pure text passes through untouched', () => {
  const clamped = buildReasoningTimeline('四个字', [tool('neg', -5), tool('big', 999)])
  assert.deepEqual(clamped.map(i => i.type), ['tools', 'text', 'tools'])
  assert.equal(clamped[1].text, '四个字')

  assert.deepEqual(buildReasoningTimeline('只有思考', []), [{ type: 'text', text: '只有思考' }])
  assert.deepEqual(buildReasoningTimeline('', []), [])
})

test('streamed running->done updates keep tool position anchored at its first reasoning offset', () => {
  let turn = createLiveTurn('t-offset', '复习软件测试', 'auto')
  turn = applyStreamEvent(turn, { type: 'reasoning', delta: '先看资料' })
  turn = applyStreamEvent(turn, {
    type: 'tool',
    item: tool('c1', turn.reasoning.length, { status: 'running', detail: '', duration_ms: 0 }),
  })
  turn = applyStreamEvent(turn, { type: 'reasoning', delta: '，再看大纲' })
  turn = applyStreamEvent(turn, {
    type: 'tool',
    item: tool('c1', turn.reasoning.length, { status: 'done', detail: '找到 3 份资料', duration_ms: 35 }),
  })

  // Streaming fallback (if server omitted reasoning_chars on tool events) keeps first-seen anchor:
  assert.equal(turn.toolTrace[0].reasoning_chars, 4)
  const timeline = buildReasoningTimeline(turn.reasoning, turn.toolTrace)
  assert.deepEqual(timeline.map(i => i.type), ['text', 'tools', 'text'])
  assert.equal(timeline[0].text, '先看资料')
  assert.equal(timeline[1].items[0].status, 'done')
  assert.equal(timeline[1].items[0].detail, '找到 3 份资料')
  assert.equal(timeline[2].text, '，再看大纲')
})
