import { test } from 'node:test'
import assert from 'node:assert/strict'
import { runCourseTurn } from '../src/chat/run-stream.ts'
import { getLiveTurn, resetLiveStore } from '../src/chat/live.ts'
import { stopCourseTurn } from '../src/chat/run-stream.ts'

function makeDeps(handler) {
  const conversations = new Map()
  return {
    conversations,
    deps: {
      streamMessage: (cid, content, handlers, mode, signal) => handler(cid, content, handlers, mode, signal),
      getConversation: async id => conversations.get(id) ?? { id, course_id: 1, title: '', created_at: '', updated_at: '', messages: [] },
      getConversations: async () => [],
      wait: async () => {},
    },
  }
}

test('concurrent turns in different conversations stay isolated and never overwrite each other', async () => {
  resetLiveStore()
  const { deps } = makeDeps(async (cid, content, h) => {
    h.onStatus('thinking')
    h.onReasoning(`${content}-思考`)
    h.onUser(cid * 10)
    h.onToken(`${content}-正文`)
    h.onDone({
      conversation_id: cid, message_id: cid * 100, content: `${content}-正文`,
      reasoning: `${content}-思考`, citations: [], items: [], status: 'completed',
      elapsed_ms: 100, reasoning_ms: 50,
    })
  })
  const eventsA = []
  const eventsB = []
  await Promise.all([
    runCourseTurn({ courseId: 1, conversationId: 101, question: 'A', mode: 'auto' }, {
      ...deps,
      onSettled: (cid, messages) => eventsA.push([cid, messages]),
    }),
    runCourseTurn({ courseId: 1, conversationId: 102, question: 'B', mode: 'quiz' }, {
      ...deps,
      onSettled: (cid, messages) => eventsB.push([cid, messages]),
    }),
  ])
  assert.equal(getLiveTurn(101), null)
  assert.equal(getLiveTurn(102), null)
  assert.equal(eventsA.length, 1)
  assert.equal(eventsB.length, 1)
})

test('live store is populated with reasoning and answer while streaming, and cleared on stop after syncing persisted partial', async () => {
  resetLiveStore()
  const persisted = []
  let streamSignal
  const { deps } = makeDeps(async (cid, content, h, _mode, signal) => {
    streamSignal = signal
    h.onUser(50)
    h.onReasoning('思考片段')
    h.onToken('部分正文')
    assert.equal(getLiveTurn(cid).answer, '部分正文')
    assert.equal(getLiveTurn(cid).reasoning, '思考片段')
    // Simulate backend persisting partial answer after disconnect
    persisted.push(
      { id: 50, role: 'user', content, citations: [] },
      { id: 51, role: 'assistant', content: '部分正文', reasoning: '思考片段', status: 'stopped', citations: [] },
    )
    return new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
    })
  })
  deps.getConversation = async id => ({
    id, course_id: 1, title: '', created_at: '', updated_at: '', messages: persisted,
  })
  const settled = []
  const stopping = runCourseTurn({ courseId: 1, conversationId: 5, question: '问题', mode: 'auto' }, {
    ...deps,
    onSettled: (cid, messages) => settled.push([cid, messages]),
  })
  // Wait one tick for stream to start and push tokens
  await new Promise(r => setTimeout(r, 5))
  assert.equal(streamSignal.aborted, false)
  stopCourseTurn(5)
  await stopping
  assert.equal(getLiveTurn(5), null)
  assert.equal(settled.length, 1)
  assert.equal(settled[0][0], 5)
  assert.equal(settled[0][1].length, 2)
  assert.equal(settled[0][1][1].status, 'stopped')
  assert.equal(settled[0][1][1].content, '部分正文')
})

test('provider error mid-stream syncs persisted failed messages and reports error to caller', async () => {
  resetLiveStore()
  const persisted = [
    { id: 60, role: 'user', content: '问题', citations: [] },
    { id: 61, role: 'assistant', content: '已写出的一半', reasoning: '', status: 'failed', citations: [] },
  ]
  const errors = []
  const settledCalls = []
  const { deps } = makeDeps(async (_cid, _content, h) => {
    h.onToken('已写出的一半')
    throw new Error('对话模型返回错误（HTTP 429）')
  })
  deps.getConversation = async id => ({ id, course_id: 1, title: '', created_at: '', updated_at: '', messages: persisted })
  await runCourseTurn({ courseId: 1, conversationId: 8, question: '问题', mode: 'auto' }, {
    ...deps,
    onError: (cid, message) => errors.push([cid, message]),
    onSettled: (cid, messages) => settledCalls.push([cid, messages]),
  })
  assert.equal(getLiveTurn(8), null)
  assert.deepEqual(errors, [[8, '对话模型返回错误（HTTP 429）']])
  assert.equal(settledCalls.length, 1)
  assert.equal(settledCalls[0][1][1].status, 'failed')
  assert.equal(settledCalls[0][1][1].content, '已写出的一半')
})

test('on normal completion onSettled runs BEFORE clearLive so UI never flashes empty', async () => {
  resetLiveStore()
  let liveAtSettled = 'unset'
  const { deps } = makeDeps(async (cid, content, h) => {
    h.onUser(70)
    h.onToken('完整回答')
    h.onDone({
      conversation_id: cid, message_id: 71, content: '完整回答',
      reasoning: '', citations: [], items: [], status: 'completed', elapsed_ms: 100, reasoning_ms: 0,
    })
  })
  deps.getConversation = async id => ({
    id, course_id: 1, title: '', created_at: '', updated_at: '',
    messages: [
      { id: 70, role: 'user', content: 'Q', citations: [] },
      { id: 71, role: 'assistant', content: '完整回答', reasoning: '', status: 'completed', citations: [] },
    ],
  })
  await runCourseTurn({ courseId: 1, conversationId: 9, question: 'Q', mode: 'auto' }, {
    ...deps,
    onSettled: () => { liveAtSettled = getLiveTurn(9)?.answer ?? 'null' },
  })
  assert.equal(liveAtSettled, '完整回答')
  assert.equal(getLiveTurn(9), null)
})

test('stop during thinking (no answer text) resolves quickly without 1.2s of polling retries', async () => {
  resetLiveStore()
  let fetchCount = 0
  let totalWaitMs = 0
  let streamSignal
  const ctx = makeDeps(async (cid, content, h, _mode, signal) => {
    streamSignal = signal
    h.onUser(80)
    h.onReasoning('正在深度思考但还没写正文')
    return new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => {
        // Server stores the user message only; no assistant row for empty answer.
        ctx.conversations.set(cid, {
          id: cid, course_id: 1, title: '', created_at: '', updated_at: '',
          messages: [{ id: 80, role: 'user', content, citations: [] }],
        })
        reject(new DOMException('Aborted', 'AbortError'))
      })
    })
  })
  const deps = ctx.deps
  const baseGetConversation = deps.getConversation
  deps.getConversation = async id => { fetchCount += 1; return baseGetConversation(id) }
  const baseWait = deps.wait
  deps.wait = async ms => { totalWaitMs += ms; return baseWait(ms) }

  const settled = []
  const stopping = runCourseTurn({ courseId: 1, conversationId: 12, question: '思考中停止', mode: 'auto' }, {
    ...deps,
    onSettled: (cid, messages) => settled.push([cid, messages]),
  })
  await new Promise(r => setTimeout(r, 5))
  assert.equal(streamSignal.aborted, false)
  stopCourseTurn(12)
  await stopping
  assert.equal(getLiveTurn(12), null)
  assert.ok(totalWaitMs <= 500, `expected <=500ms of retry wait, got ${totalWaitMs}`)
  assert.ok(fetchCount <= 3, `expected <=3 history fetches, got ${fetchCount}`)
  assert.equal(settled.length, 1)
  assert.equal(settled[0][1].length, 1)
})
