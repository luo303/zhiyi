import { test } from 'node:test'
import assert from 'node:assert/strict'
import { extractMermaidSource, mermaidCacheKey, mermaidViewState, namespaceMermaidSvg } from '../src/chat/mermaid-block.ts'

test('extractMermaidSource only matches fenced mermaid code blocks', () => {
  assert.equal(extractMermaidSource({ className: 'language-mermaid', children: 'flowchart LR\nA-->B\n' }),
    'flowchart LR\nA-->B')
  assert.equal(extractMermaidSource({ className: 'language-mermaid language-foo', children: ['graph TD\n', 'A-->B\n'] }),
    'graph TD\nA-->B')
  assert.equal(extractMermaidSource({ className: 'language-text', children: 'A-->B' }), null)
  assert.equal(extractMermaidSource({ children: 'flowchart LR\nA-->B' }), null)
  assert.equal(extractMermaidSource({ className: 'language-mermaid', children: '   \n' }), null)
})

test('mermaidViewState never renders diagrams while streaming or after a render failure', () => {
  assert.equal(mermaidViewState('flowchart LR\nA-->B', true, 'idle').mode, 'code')
  assert.equal(mermaidViewState('flowchart LR\nA-->B', false, 'idle').mode, 'diagram')
  assert.equal(mermaidViewState('flowchart LR\nA-->B', false, 'error').mode, 'code')
  assert.equal(mermaidViewState('flowchart LR\nA-->B', true, 'error').mode, 'code')
})

test('mermaidCacheKey separates themes and code so theme switches re-render cleanly', () => {
  const darkKey = mermaidCacheKey('flowchart LR\nA-->B', 'dark')
  assert.equal(darkKey, mermaidCacheKey('flowchart LR\nA-->B\n', 'dark'))
  assert.notEqual(darkKey, mermaidCacheKey('flowchart LR\nA-->B', 'light'))
  assert.notEqual(darkKey, mermaidCacheKey('flowchart LR\nA-->C', 'dark'))
  assert.notEqual(mermaidCacheKey('ab\nc', 'dark'), mermaidCacheKey('ab', 'dark\nc'))
})

test('namespaceMermaidSvg rewrites the generated id and its internal references per instance', () => {
  const svg = '<svg id="mermaid-svg-7"><style>#mermaid-svg-7{fill:red}#mermaid-svg-7 .x{}</style><path marker-end="url(#mermaid-svg-7-marker)"/></svg>'
  const first = namespaceMermaidSvg(svg, 'mm-inst-a')
  const second = namespaceMermaidSvg(svg, 'mm-inst-b')
  assert.ok(first.startsWith('<svg id="mm-inst-a">'))
  assert.ok(first.includes('#mm-inst-a{fill:red}'))
  assert.ok(first.includes('url(#mm-inst-a-marker)'))
  assert.ok(second.includes('id="mm-inst-b"'))
  assert.ok(!first.includes('mermaid-svg-7'))
  assert.equal(namespaceMermaidSvg('<span>no id</span>', 'x'), '<span>no id</span>')
})
