import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  applyStreamEvent,
  createLiveTurn,
  liveTurnToMessage,
  mergeHistoryWithLive,
} from '../src/chat/turn.ts'
import {
  clearLive,
  getLiveConversationIds,
  getLiveTurn,
  liveControllerOf,
  patchLive,
  resetLiveStore,
  startLive,
  subscribeLive,
} from '../src/chat/live.ts'

const history = [
  { id: 10, role: 'user', content: '旧问题', citations: [] },
  { id: 11, role: 'assistant', content: '旧回答', citations: [], reasoning: '旧思考', status: 'completed' },
]

test('live turn accumulates reasoning, answer, sources and settles on done snapshot', () => {
  let turn = createLiveTurn('turn-1', '什么是等价类？', 'auto')
  assert.equal(turn.phase, 'retrieving')
  turn = applyStreamEvent(turn, { type: 'status', stage: 'thinking' })
  turn = applyStreamEvent(turn, { type: 'sources', citations: [{ index: 1, document_title: 'a' }] })
  turn = applyStreamEvent(turn, { type: 'reasoning', delta: '核对' })
  turn = applyStreamEvent(turn, { type: 'reasoning', delta: '片段' })
  turn = applyStreamEvent(turn, { type: 'user', message_id: 21 })
  turn = applyStreamEvent(turn, { type: 'token', delta: '等价类' })
  turn = applyStreamEvent(turn, { type: 'token', delta: '划分[1]' })
  assert.equal(turn.reasoning, '核对片段')
  assert.equal(turn.answer, '等价类划分[1]')
  assert.equal(turn.userMessageId, 21)
  assert.equal(turn.citations.length, 1)

  const done = applyStreamEvent(turn, {
    type: 'done',
    payload: {
      conversation_id: 1,
      message_id: 22,
      content: '最终正文[1]',
      reasoning: '完整思考',
      citations: [{ index: 1, document_title: 'a', snippet: 's' }],
      items: [],
      status: 'completed',
      elapsed_ms: 3200,
      reasoning_ms: 800,
    },
  })
  assert.equal(done.status, 'completed')
  assert.equal(done.phase, 'writing')
  assert.equal(done.content, undefined)
  assert.equal(done.answer, '最终正文[1]')
  assert.equal(done.reasoning, '完整思考')
  assert.equal(done.reasoningMs, 800)
  assert.equal(done.elapsedMs, 3200)
  assert.equal(done.messageId, 22)
  assert.equal(done.citations.length, 1)
  const msg = liveTurnToMessage(done)
  assert.equal(msg.id, 22)
  assert.equal(msg.status, 'completed')
})

test('mergeHistoryWithLive never duplicates the user bubble with or without userMessageId', () => {
  let live = createLiveTurn('t1', '新提问', 'auto')
  // Optimistic user message in history before SSE user event arrives
  const optimistic = [...history, { id: 'local-1', role: 'user', content: '新提问', citations: [] }]
  const merged1 = mergeHistoryWithLive(optimistic, live)
  assert.deepEqual(merged1.map(m => m.content), ['旧问题', '旧回答', '新提问', ''])

  // History refetched with persisted user message id=20
  const fetched = [...history, { id: 20, role: 'user', content: '新提问', citations: [] }]
  live = applyStreamEvent(live, { type: 'user', message_id: 20 })
  live = applyStreamEvent(live, { type: 'token', delta: '回答中' })
  const merged2 = mergeHistoryWithLive(fetched, live)
  assert.deepEqual(merged2.map(m => m.content), ['旧问题', '旧回答', '新提问', '回答中'])
  assert.equal(merged2[2].id, 20)
  assert.equal(merged2[3].streaming, true)

  // Once the assistant message is persisted and present in history, live is not appended again
  const settledHistory = [...fetched, { id: 25, role: 'assistant', content: '回答完成', citations: [] }]
  const finished = { ...live, status: 'completed', messageId: 25, answer: '回答完成' }
  const merged3 = mergeHistoryWithLive(settledHistory, finished)
  assert.equal(merged3.length, 4)
  assert.equal(merged3[3].id, 25)

  // After a previous turn already finished in history and user starts a new question with the SAME text,
  // the earlier answered question must NOT be mistaken for the trailing user bubble.
  const repeatedQuestion = [
    ...history,
    { id: 20, role: 'user', content: '重复问题', citations: [] },
    { id: 21, role: 'assistant', content: '上次回答', citations: [] },
  ]
  const live2 = { ...createLiveTurn('t2', '重复问题', 'auto'), userMessageId: 30, answer: '新回答' }
  const mergedRepeat = mergeHistoryWithLive(repeatedQuestion, live2)
  assert.deepEqual(mergedRepeat.map(m => m.content), ['旧问题', '旧回答', '重复问题', '上次回答', '重复问题', '新回答'])
})

test('live store isolates conversations, respects controller identity, and keeps stable snapshots', () => {
  resetLiveStore()
  const c1 = new AbortController()
  const c2 = new AbortController()
  let notifications = 0
  const unsubscribe = subscribeLive(() => { notifications += 1 })

  startLive(101, createLiveTurn('t1', '问题A', 'auto'), c1)
  assert.equal(getLiveTurn(101).question, '问题A')
  assert.equal(getLiveTurn(102), null)
  assert.equal(liveControllerOf(101), c1)

  startLive(101, createLiveTurn('t2', '问题A2', 'auto'), c2)
  // Old controller cannot mutate or clear the newer turn
  patchLive(101, c1, turn => ({ ...turn, answer: '旧请求污染' }))
  clearLive(101, c1)
  assert.equal(getLiveTurn(101).question, '问题A2')

  const ids1 = getLiveConversationIds()
  const ids2 = getLiveConversationIds()
  assert.equal(ids1, ids2) // referential identity required by useSyncExternalStore
  assert.deepEqual([...ids1], [101])

  startLive(202, createLiveTurn('t3', '另一会话', 'auto'), new AbortController())
  assert.notEqual(getLiveConversationIds(), ids1)
  assert.deepEqual([...getLiveConversationIds()].sort(), [101, 202])

  resetLiveStore()
  assert.equal(c2.signal.aborted, true)
  assert.deepEqual([...getLiveConversationIds()], [])
  assert.ok(notifications >= 3)
  unsubscribe()
})

test('mergeHistoryWithLive is idempotent when persisted assistant already appended without messageId on live', () => {
  let live = createLiveTurn('t1', '问题', 'auto')
  live = applyStreamEvent(live, { type: 'user', message_id: 20 })
  live = applyStreamEvent(live, { type: 'token', delta: '半句回答' })
  // Suppose history was updated from server with partial assistant row (id=21, status='stopped')
  const historyWithPartial = [
    { id: 20, role: 'user', content: '问题', citations: [] },
    { id: 21, role: 'assistant', content: '半句回答', status: 'stopped', citations: [] },
  ]
  const merged = mergeHistoryWithLive(historyWithPartial, live)
  assert.equal(merged.length, 2)
  assert.equal(merged[1].id, 21)
  assert.equal(merged[1].status, 'stopped')
})

test('reasoningMs settles on first answer token without waiting for done event', () => {
  let turn = { ...createLiveTurn('t1', 'q', 'auto'), reasoningStartedAt: Date.now() - 1250 }
  turn = applyStreamEvent(turn, { type: 'reasoning', delta: '想' })
  turn = applyStreamEvent(turn, { type: 'token', delta: '答' })
  assert.ok(turn.reasoningMs >= 1000, `expected reasoningMs >= 1000, got ${turn.reasoningMs}`)
})

test('tool trace updates in place by call_id, survives done without tool_trace, and maps to message', () => {
  let turn = createLiveTurn('t-tool', '帮助我复习软件测试', 'auto')
  assert.deepEqual(turn.toolTrace, [])
  turn = applyStreamEvent(turn, {
    type: 'tool',
    item: { call_id: 'c1', round: 1, name: 'list_documents', label: '查看资料列表', status: 'running', detail: '', duration_ms: 0 },
  })
  turn = applyStreamEvent(turn, {
    type: 'tool',
    item: { call_id: 'c2', round: 1, name: 'read_document', label: '阅读文档原文', status: 'running', detail: '文档 3', duration_ms: 0 },
  })
  turn = applyStreamEvent(turn, {
    type: 'tool',
    item: { call_id: 'c1', round: 1, name: 'list_documents', label: '查看资料列表', status: 'done', detail: '找到 3 份已就绪资料', duration_ms: 12 },
  })
  assert.equal(turn.toolTrace.length, 2)
  assert.deepEqual(turn.toolTrace.map(t => t.status), ['done', 'running'])
  assert.equal(turn.toolTrace[0].detail, '找到 3 份已就绪资料')

  // done payload without tool_trace (e.g. old server) keeps streamed trace
  turn = applyStreamEvent(turn, {
    type: 'done',
    payload: {
      message_id: 90, content: '复习提纲', reasoning: '', citations: [], items: [],
      status: 'completed', elapsed_ms: 500, reasoning_ms: 100,
    },
  })
  assert.equal(turn.toolTrace.length, 2)
  const msg = liveTurnToMessage(turn)
  assert.equal(msg.toolTrace.length, 2)
  assert.equal(msg.toolTrace[1].name, 'read_document')

  // done payload with tool_trace is authoritative (stopped turns may carry partial trace)
  const finalTrace = [
    { call_id: 'c1', round: 1, name: 'list_documents', label: '查看资料列表', status: 'done', detail: '找到 3 份已就绪资料', duration_ms: 12 },
  ]
  const done2 = applyStreamEvent(turn, {
    type: 'done',
    payload: {
      message_id: 91, content: '复习提纲', reasoning: '', citations: [], items: [],
      status: 'stopped', elapsed_ms: 500, reasoning_ms: 100, tool_trace: finalTrace,
    },
  })
  assert.deepEqual(done2.toolTrace, finalTrace)
})
