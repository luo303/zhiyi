const headers = {
  map: '模块|知识点|要点|来源',
  glossary: '术语|释义|辨识点|来源',
  timeline: '时间或阶段|事件|说明|来源',
  pitfalls: '误区|纠正|依据|来源',
  checklist: '检查项|达标标准|来源',
  chart: '项目|数值|单位|来源',
}

export type ViewKind = keyof typeof headers
export type LearningTable = { kind: ViewKind; rows: string[][] }

// Only accept the small, plain-text subset described in the system prompt.
// Parse the original table span so GFM's padding/truncation cannot mask bad rows.
export function learningTable(raw: string, sources: Set<number>): LearningTable | null {
  const lines = raw.trim().split(/\r?\n/)
  if (lines.length < 3 || lines.length > 14) return null
  const [header, divider, ...rows] = lines.map(line =>
    line.trim().replace(/^\||\|$/g, '').split('|').map(cell => cell.trim()))
  const kind = (Object.keys(headers) as ViewKind[]).find(k => headers[k] === header.join('|'))
  if (!kind || divider.length !== header.length || divider.some(c => !/^:?-+:?$/.test(c))) return null
  for (const row of rows) {
    const source = row.at(-1)?.match(/^(?:\[(\d{1,3})\]|【(\d{1,3})】)$/)
    if (row.length !== header.length || !source || !sources.has(Number(source[1] ?? source[2]))) return null
    if (row.slice(0, -1).some(c => !c || /[\x60<>\\]|\*\*|!\[|【\d+】|\[\d+\]|\]\(/.test(c))) return null
  }
  if (kind === 'chart') {
    if (rows.length < 2 || new Set(rows.map(r => r[0])).size !== rows.length) return null
    if (rows.some(([, value, unit]) => unit !== rows[0][2] ||
      !/^\d{1,12}(?:\.\d{1,10})?$/.test(value))) return null
  }
  return { kind, rows }
}
