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
    onToken: delta => events.push(delta),
    onCitations: rows => events.push(rows),
    onDone: payload => events.push(payload.message_id),
    onError: message => { throw new Error(message) },
  }, 'auto', new AbortController().signal).then(() => events)
}

test('split UTF-8 and CRLF boundaries, finish on done before transport closes', async t => {
  const data = 'event: token\r\ndata: {"delta":"中文"}\r\n\r\n' +
    'event: citations\ndata: {"citations":[]}\n\n' +
    'event: done\ndata: {"message_id":7}\n\n'
  assert.deepEqual(await receive(t, Buffer.from(data), true), ['中文', [], 7])
})

test('distinguish a truncated stream from a completed answer', async t => {
  await assert.rejects(receive(t, Buffer.from('event: token\ndata: {"delta":"部分"}\n\n')), /连接中断/)
})

test('surface provider errors', async t => {
  await assert.rejects(receive(t, Buffer.from('event: error\ndata: {"message":"模型错误"}\n\n')), /模型错误/)
})
