import test from 'node:test'
import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { learningTable } from '../src/chat/learning.ts'

const examples = {
  map: ['模块|知识点|要点|来源', '基础|甲|定义|[1]', '进阶|乙|区别|[2]'],
  glossary: ['术语|释义|辨识点|来源', '甲|含义|特征|[1]'],
  timeline: ['时间或阶段|事件|说明|来源', '准备|启动|背景|[1]'],
  pitfalls: ['误区|纠正|依据|来源', '甲等于乙|二者不同|适用条件不同|[1]'],
  checklist: ['检查项|达标标准|来源', '辨析|能独立举例|[1]'],
  chart: ['项目|数值|单位|来源', '甲|12.5|%|[1]', '乙|25|%|[2]'],
}

function table([header, ...rows]) {
  return [header, header.split('|').map(() => '---').join('|'), ...rows]
    .map(line => '| ' + line.replaceAll('|', ' | ') + ' |').join('\n')
}

test('only complete, plain, cited rows with comparable numbers become views', () => {
  const raw = table(examples.chart)
  const parse = value => learningTable(value, new Set([1, 2]))
  for (const bad of ['-1', '1e3', 'Infinity', '', '1,000', '10%', 'NaN']) {
    assert.equal(parse(raw.replace('12.5', bad)), null)
  }
  for (const bad of ['甲 | 多余', '乙', '**甲**', '甲[2]', '<img>', '[甲](url)']) {
    assert.equal(parse(raw.replace('甲', bad)), null)
  }
  assert.equal(parse(raw.replace('%', '秒')), null)
  assert.equal(parse(raw.replace('[2]', '[3]')), null)
  assert.equal(parse(raw.replace('项目', '名称')), null)
  assert.equal(parse(table(examples.chart.slice(0, 2))), null)
  assert.equal(parse(table([examples.map[0], ...Array(13).fill(examples.map[1])])), null)
})

test('real Markdown rendering, citation actions, mixed views and fallback', async t => {
  const server = await createServer({ configFile: false, optimizeDeps: { noDiscovery: true }, server: { middlewareMode: true, hmr: false, watch: null }, appType: 'custom' })
  t.after(() => server.close())
  const { MarkdownBody } = await server.ssrLoadModule('/src/pages/Answer.tsx')
  const citations = [1, 2].map(index => ({ index, document_title: '课件', locator: '第1页' }))
  const render = (content, props) => renderToStaticMarkup(createElement(MarkdownBody, { content, citations, activeCitation: 1, ...props }))
  const content = Object.values(examples).map(table).join('\n\n### 下一节\n\n')
  const html = render('开头 📝\n\n' + content)
  for (const kind of Object.keys(examples)) assert.ok(html.includes('learning learn-' + kind), kind)
  assert.equal(html.match(/data-cite="1"/g).length, 6)
  assert.equal(html.match(/reference is-active/g).length, 6)
  assert.match(html, /width:50%/)
  assert.match(html, /width:100%/)
  for (const props of [{ streaming: true }, { citations: [] }]) {
    const fallback = render(content, props)
    assert.doesNotMatch(fallback, /learning learn-/)
    assert.equal(fallback.match(/<table/g).length, 6)
  }
})
