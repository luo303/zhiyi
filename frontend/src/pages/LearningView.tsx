import { useState } from 'react'
import type { ReactNode } from 'react'
import { ArrowDownWideNarrow, ChevronDown, RotateCcw, Search, Table2 } from 'lucide-react'
import type { LearningTable } from '../chat/learning.ts'
import { formats } from './LearningModes'

type Props = LearningTable & {
  cite: (mark: string) => ReactNode
  original: ReactNode
}

export default function LearningView({ kind, rows, cite, original }: Props) {
  const [plain, setPlain] = useState(false)
  const [filter, setFilter] = useState('')
  const [group, setGroup] = useState('')
  const [checked, setChecked] = useState<number[]>([])
  const [sorted, setSorted] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const { name, icon: Icon } = formats[kind]
  const groups = [...new Set(rows.map(row => row[0]))]
  const visible = rows.filter(row => row.slice(0, 3).some(cell =>
    cell.toLowerCase().includes(filter.trim().toLowerCase())))
  const max = kind === 'chart' ? Math.max(...rows.map(row => Number(row[1]))) : 0
  const bars = sorted ? [...rows].sort((a, b) => Number(b[1]) - Number(a[1])) : rows

  return <section className={'learning learn-' + kind} aria-label={name}>
    <header>
      <Icon /><strong>{name}</strong><span className="learn-count">{rows.length} 项</span>
      <button type="button" aria-pressed={plain} onClick={() => setPlain(!plain)}>
        <Table2 />{plain ? '返回视图' : '原表'}
      </button>
    </header>
    <div hidden={!plain}>{plain && original}</div>
    <div hidden={plain}>
      {kind === 'map' && <>
        {groups.length > 1 && <div className="learn-controls">
          {['', ...groups].map(g => <button type="button" key={g} aria-pressed={group === g}
            onClick={() => setGroup(g)}>{g || '全部模块'}</button>)}
        </div>}
        {groups.filter(g => !group || group === g).map(g => <div className="learn-branch" key={g}>
          <strong>{g}</strong>
          <div>{rows.filter(r => r[0] === g).map(([, topic, note, mark], i) =>
            <div className="learn-leaf" key={i}><strong>{topic}</strong>{cite(mark)}<div>{note}</div></div>)}</div>
        </div>)}
      </>}
      {kind === 'glossary' && <>
        <label className="learn-search"><Search /><input type="search" aria-label="筛选术语"
          placeholder="搜索术语、释义或辨识点" value={filter} onChange={e => setFilter(e.target.value)} /></label>
        {!visible.length && <div className="muted" role="status">未找到匹配的术语</div>}
        <div className="learn-grid">{visible.map(([term, meaning, clue, mark], i) =>
          <div className="learn-term" key={i}><strong>{term}</strong>{cite(mark)}
            <p>{meaning}</p><div><b>辨识点</b> {clue}</div>
          </div>)}</div>
      </>}
      {kind === 'timeline' && rows.map(([when, event, note, mark], i) =>
        <div className="learn-event" key={i}>
          <div>{when}</div><strong>{event}</strong>{cite(mark)}
          <details open={i === 0}><summary>阶段说明</summary>{note}</details>
        </div>)}
      {kind === 'pitfalls' && <>
        <div className="learn-controls"><span>先找错，再展开核对</span>
          <button type="button" onClick={() => setExpanded(!expanded)}>{expanded ? '全部收起' : '全部展开'}</button>
        </div>
        <div key={String(expanded)}>{rows.map(([mistake, fix, why, mark], i) =>
          <details className="learn-error" key={i} open={expanded}>
            <summary><b>误区</b><span>{mistake}</span><ChevronDown /></summary>
            <div><b>纠正</b> {fix}{cite(mark)}</div><div>依据 · {why}</div>
          </details>)}</div>
      </>}
      {kind === 'checklist' && <>
        <div className="learn-controls">
          <span aria-live="polite">已完成 {checked.length} / {rows.length}</span>
          <progress value={checked.length} max={rows.length} aria-label="自查进度" />
          <button type="button" disabled={!checked.length} onClick={() => setChecked([])}><RotateCcw />重置</button>
        </div>
        {rows.map(([task, standard, mark], i) =>
          <div className="learn-task" key={i}>
            <label><input type="checkbox" checked={checked.includes(i)}
              onChange={e => setChecked(e.target.checked ? [...checked, i] : checked.filter(n => n !== i))} />
              <span><strong>{task}</strong><small>{standard}</small></span></label>{cite(mark)}
          </div>)}
        <small className="muted">勾选仅在当前页面有效</small>
      </>}
      {kind === 'chart' && <>
        <div className="learn-controls"><span>{rows[0][2] === '1' ? '无量纲' : '单位 · ' + rows[0][2]}</span>
          <button type="button" aria-pressed={sorted} onClick={() => setSorted(!sorted)}>
            <ArrowDownWideNarrow />{sorted ? '恢复顺序' : '从高到低'}
          </button></div>
        {bars.map(([label, value, unit, mark]) => <div className="learn-bar" key={label}>
          <div><span>{label}{cite(mark)}</span><strong>{value}{unit === '1' ? '' : ' ' + unit}</strong></div>
          <div aria-hidden="true"><div style={{ width: (max ? Number(value) / max * 100 : 0) + '%' }} /></div>
        </div>)}
        <small className="muted">条长从零起，按本组最大值缩放</small>
      </>}
    </div>
  </section>
}
