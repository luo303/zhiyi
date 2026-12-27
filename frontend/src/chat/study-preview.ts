import type { Mode } from '../types'

export type StudyPreview = {
  kind: 'text' | 'study'
  questions: string[]
  label: string
}

function cells(line: string): string[] {
  const trimmed = line.trim()
  if (!trimmed.startsWith('|')) return []
  return trimmed.replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim())
}

function isDivider(row: string[]): boolean {
  return row.length > 0 && row.every(c => c === '' || /^:?-+:?$/.test(c))
}

/**
 * During streaming, show only question stems of card/quiz tables so answers and
 * correct options are never leaked before backend validation finishes.
 */
export function studyPreview(text: string, mode: Mode): StudyPreview {
  const explicit = mode === 'cards' || mode === 'quiz'
  const lines = text.split('\n')

  let headerIndex = -1
  let isQuiz = false

  // Scan the first few non-code lines for a leading card/quiz table header,
  // tolerating a short introductory sentence before the Markdown table.
  for (let i = 0; i < Math.min(lines.length, 6); i += 1) {
    const raw = lines[i].trim()
    if (!raw) continue
    if (!raw.startsWith('|')) {
      // Allow at most one line of intro prose before a table, and never after content lines.
      if (i > 1 && lines.slice(0, i).some(l => l.trim())) break
      continue
    }
    const row = cells(raw)
    const first = row[0] ?? ''
    if ('问题'.startsWith(first) && first !== '' && (row.length < 2 || '答案'.startsWith(row[1] ?? ''))) {
      headerIndex = i
      isQuiz = false
      break
    }
    if ('题目'.startsWith(first) && first !== '' && (row.length < 2 || 'A'.startsWith(row[1] ?? ''))) {
      headerIndex = i
      isQuiz = true
      break
    }
    // First pipe-line is not a study table (e.g. a comparison table): treat as text.
    break
  }

  if (headerIndex < 0) return { kind: 'text', questions: [], label: '' }

  const nextLine = lines[headerIndex + 1]
  const nextCells = nextLine !== undefined ? cells(nextLine) : []
  const dividerStarted = isDivider(nextCells) && nextCells.some(c => c.length > 0)

  const labelFor = (count: number) => count
    ? `正在整理${isQuiz ? '小测' : '练习'}（已收到 ${count} 题）…`
    : `正在整理${isQuiz ? '小测' : '复习卡'}…`

  // In auto mode, require a table divider before switching into study preview so a
  // 2-column "题目 | 说明" comparison table is not mistaken for a quiz.
  if (!explicit && !dividerStarted) {
    return { kind: 'text', questions: [], label: '' }
  }

  const questions: string[] = []
  const lastIdx = lines.length - 1
  for (let i = headerIndex + 2; i < lines.length; i += 1) {
    const raw = lines[i]
    if (!raw.trim() || !raw.trim().startsWith('|')) continue
    // Do not preview a row that is still being typed (no closing pipe yet).
    if (i === lastIdx && !raw.trimEnd().endsWith('|')) continue
    const row = cells(raw)
    if (row[0] && !isDivider(row)) questions.push(row[0])
  }

  return {
    kind: 'study',
    questions,
    label: labelFor(questions.length),
  }
}
