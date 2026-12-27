import { test } from 'node:test'
import assert from 'node:assert/strict'
import { nextTypewriterLength, typewriterSliceLength } from '../src/chat/typewriter.ts'
import { studyPreview } from '../src/chat/study-preview.ts'

test('typewriter advances smoothly, catches up on backlog, and never stalls when done', () => {
  assert.equal(nextTypewriterLength(0, 40, false), 1)
  assert.equal(nextTypewriterLength(0, 200, false), 2)
  assert.equal(nextTypewriterLength(0, 400, false), 3)
  assert.equal(nextTypewriterLength(10, 400, true), 400)
  assert.equal(nextTypewriterLength(10, 10, false), 10)
})

test('typewriter rewinds to common prefix when target is replaced or shortened', () => {
  assert.equal(typewriterSliceLength('abcdef', 'abXYZ'), 2)
  assert.equal(typewriterSliceLength('abcdef', 'abc'), 3)
  assert.equal(typewriterSliceLength('abc', 'abcdef'), 3)
})

test('study preview hides table answers while streaming cards or quiz rows', () => {
  const partial = '| 问题 | 答案 | 来源 |\n| --- | --- | --- |\n| 什么是等价类？ | 划分输入 |'
  const preview = studyPreview(partial, 'cards')
  assert.equal(preview.kind, 'study')
  assert.deepEqual(preview.questions, ['什么是等价类？'])
  assert.ok(!preview.questions.join('').includes('划分输入'))

  const quizPartial = '| 题目 | A | B | C | 正解 | 解析 | 来源 |\n| --- | --- | --- | --- | --- | --- | --- |\n| 黑盒方法有哪些？ | 等价类 | 边界值 | 白盒 |'
  assert.deepEqual(studyPreview(quizPartial, 'quiz').questions, ['黑盒方法有哪些？'])
  // Incomplete row text (half-typed question) is not shown until newline or final
  const halfRow = '| 题目 | A |\n| --- | --- |\n| 正在输入'
  assert.deepEqual(studyPreview(halfRow, 'quiz').questions, [])
})

test('study preview falls back to normal markdown for non-table answers', () => {
  assert.equal(studyPreview('当前课程资料不足，无法回答。', 'cards').kind, 'text')
  assert.equal(studyPreview('| 概念 | 说明 |\n| --- | --- |\n| A | B |', 'auto').kind, 'text')
  assert.equal(studyPreview('', 'cards').kind, 'text')
})

test('study preview handles leading intro prose before card/quiz table without leaking answers', () => {
  const withIntro = '下面是为你整理的复习卡：\n| 问题 | 答案 | 来源 |\n| --- | --- | --- |\n| 第一题 | 秘密答案一 | [1] |\n| 第二题 | 秘密答案二 |'
  const p1 = studyPreview(withIntro, 'cards')
  assert.equal(p1.kind, 'study')
  assert.deepEqual(p1.questions, ['第一题', '第二题'])
  assert.ok(!JSON.stringify(p1).includes('秘密答案'))

  // Header still being typed in quiz mode
  const partialHeader = '好的，我来出题：\n| 题目 | A | B'
  const p2 = studyPreview(partialHeader, 'quiz')
  assert.equal(p2.kind, 'study')
  assert.deepEqual(p2.questions, [])

  // Ordinary prose in auto mode with no table stays text
  assert.equal(studyPreview('这是普通回答，不含表格。', 'auto').kind, 'text')
})

test('typewriter schedule never stalls after catching up and wakes on new target', async () => {
  const { typewriterTick } = await import('../src/chat/typewriter.ts')
  // Idle at catch-up: must report no immediate work (delay null), and advance again once target grows
  const idle = typewriterTick(10, 10, false, true)
  assert.equal(idle.nextLength, 10)
  assert.equal(idle.nextDelayMs, null)
  const resumed = typewriterTick(idle.nextLength, 25, false, false)
  assert.ok(resumed.nextLength > 10, `expected advance after new tokens, got ${resumed.nextLength}`)
  assert.ok(resumed.nextDelayMs !== null && resumed.nextDelayMs <= 50)
  // When tab hidden, immediately jump to full target
  const hidden = typewriterTick(5, 500, true, true)
  assert.equal(hidden.nextLength, 500)
  assert.equal(hidden.nextDelayMs, null)
})
