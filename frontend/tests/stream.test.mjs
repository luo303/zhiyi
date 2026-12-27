import { test } from 'node:test'
import assert from 'node:assert/strict'
import { streamMessage } from '../src/api.ts'

function receive(t, bytes, keepOpen = false) {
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
