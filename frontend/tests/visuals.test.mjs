import { test } from 'node:test'
import assert from 'node:assert/strict'
import { fetchVisual, reparseDocument, saveVisionSettings, uploadDocument } from '../src/api.ts'

globalThis.window = { localStorage: { getItem: () => 'test-user' } }

test('upload revision and reparse keep the selected mode and version', async t => {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    requests.push([url, init.method])
    return Response.json({})
  })
  await uploadDocument(2, new File(['example'], 'lecture.pdf'), 81, 'smart')
  await reparseDocument(81, 'full')
  assert.deepEqual(requests, [
    ['/api/v1/courses/2/documents?previous_id=81&vision_mode=smart', 'POST'],
    ['/api/v1/documents/81/reparse?vision_mode=full', 'POST'],
  ])
})

test('visual requests bind both IDs, use bearer auth and support cancellation', async t => {
  const { signal } = new AbortController()
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(url, '/api/v1/documents/3/visuals/6')
    assert.equal(init.headers.Authorization, 'Bearer test-user')
    assert.equal(init.signal, signal)
    return new Response('png', { headers: { 'Content-Type': 'image/png' } })
  })
  const result = await fetchVisual(3, 6, signal)
  assert.equal(result.type, 'image/png')
})

test('copying a model uses the server-side key without exposing it to the browser', async t => {
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(url, '/api/v1/model-settings/vision')
    assert.deepEqual(JSON.parse(init.body), { default_mode: 'smart', reuse_chat: true })
    return Response.json({ configured: true })
  })
  assert.ok((await saveVisionSettings({ default_mode: 'smart', reuse_chat: true })).configured)
})
