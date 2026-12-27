import { test } from 'node:test'
import assert from 'node:assert/strict'
import { getConversation, streamMessage } from '../src/api.ts'

function receive(t, bytes, keepOpen = false, extra = {}) {
  const events = []
  const body = new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
      if (!keepOpen) controller.close()
    },
  })
  globalThis.window = { localStorage: { getItem: () => null } }
  t.mock.method(globalThis, 'fetch', async () => new Response(body))
  return streamMessage(1, '课程', {
    onStatus: stage => events.push(['status', stage]),
    onUser: messageId => events.push(['user', messageId]),
    onSources: rows => events.push(['sources', rows.map(r => r.index)]),
    onReasoning: delta => events.push(['reasoning', delta]),
    onToken: delta => events.push(['token', delta]),
    onCitations: rows => events.push(['citations', rows]),
    onDone: payload => events.push(['done', payload.message_id, payload.status]),
    onError: message => { throw new Error(message) },
    ...extra,
  }, 'auto', new AbortController().signal).then(() => events)
}

test('split UTF-8 and CRLF boundaries, finish on done before transport closes', async t => {
  const data = 'event: token\r\ndata: {"delta":"中文"}\r\n\r\n' +
    'event: citations\ndata: {"citations":[]}\n\n' +
    'event: done\ndata: {"message_id":7,"status":"completed"}\n\n'
  assert.deepEqual(await receive(t, Buffer.from(data), true), [['token', '中文'], ['citations', []], ['done', 7, 'completed']])
})

test('distinguish a truncated stream from a completed answer', async t => {
  await assert.rejects(receive(t, Buffer.from('event: token\ndata: {"delta":"部分"}\n\n')), /连接中断/)
})

test('surface provider errors', async t => {
  await assert.rejects(receive(t, Buffer.from('event: error\ndata: {"message":"模型错误"}\n\n')), /模型错误/)
})

test('dispatch reasoning, status, user, sources and skip heartbeats and unknown events', async t => {
  const data = [
    ': ping\n\n',
    'event: status\ndata: {"stage":"retrieving"}\n\n',
    'event: future_event\ndata: {"ignored":true}\n\n',
    'event: sources\ndata: {"citations":[{"index":1,"document_title":"a.md"},{"index":2,"document_title":"b.md"}]}\n\n',
    'event: user\ndata: {"message_id":41}\n\n',
    'event: status\ndata: {"stage":"thinking"}\n\n',
    'event: reasoning\ndata: {"delta":"先想"}\n\n',
    'event: reasoning\ndata: {"delta":"一下"}\n\n',
    'event: status\ndata: {"stage":"writing"}\n\n',
    'event: token\ndata: {"delta":"答"}\n\n',
    'event: done\ndata: {"conversation_id":1,"message_id":42,"status":"completed"}\n\n',
  ].join('')
  assert.deepEqual(await receive(t, Buffer.from(data)), [
    ['status', 'retrieving'],
    ['sources', [1, 2]],
    ['user', 41],
    ['status', 'thinking'],
    ['reasoning', '先想'],
    ['reasoning', '一下'],
    ['status', 'writing'],
    ['token', '答'],
    ['done', 42, 'completed'],
  ])
})

test('dispatch tool events and map persisted tool_trace to camelCase toolTrace', async t => {
  const data = [
    'event: tool\ndata: {"call_id":"c1","round":1,"name":"search_hybrid","label":"混合检索","status":"running","detail":"等价类","duration_ms":0}\n\n',
    'event: tool\ndata: {"call_id":"c1","round":1,"name":"search_hybrid","label":"混合检索","status":"done","detail":"命中 4 段","duration_ms":35}\n\n',
    'event: done\ndata: {"message_id":43,"status":"completed","tool_trace":[{"call_id":"c1","status":"done"}]}\n\n',
  ].join('')
  const seen = []
  const events = await receive(t, Buffer.from(data), false, {
    onTool: item => seen.push([item.call_id, item.status, item.detail]),
  })
  assert.deepEqual(seen, [
    ['c1', 'running', '等价类'],
    ['c1', 'done', '命中 4 段'],
  ])
  assert.deepEqual(events, [['done', 43, 'completed']])
})

test('getConversation maps persisted tool_trace to camelCase toolTrace', async t => {
  globalThis.window = { localStorage: { getItem: () => null } }
  t.mock.method(globalThis, 'fetch', async () => new Response(JSON.stringify({
    id: 1, course_id: 2, title: '复习', created_at: '', updated_at: '',
    messages: [
      { id: 1, role: 'user', content: '帮助我复习软件测试', citations: [], tool_trace: [] },
      {
        id: 2, role: 'assistant', content: '提纲[1]', citations: [], reasoning_ms: 120,
        tool_trace: [{ call_id: 'c1', round: 1, name: 'read_document', label: '阅读文档原文', status: 'done', detail: 'seq 0–11', duration_ms: 8 }],
      },
    ],
  }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
  const detail = await getConversation(1)
  assert.equal(detail.messages[0].toolTrace.length, 0)
  assert.equal(detail.messages[1].reasoningMs, 120)
  assert.equal(detail.messages[1].toolTrace[0].label, '阅读文档原文')
  assert.equal(detail.messages[1].tool_trace, undefined)
})

