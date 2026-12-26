import { useEntrance } from '../Motion'
import { useEffect, useState } from 'react'
import { ChevronLeft, ChevronRight, RotateCw, Library } from 'lucide-react'
import { attempt, errorMessage, getStudy } from '../api'
import type { Citation, StudyItem } from '../types'

export function Source({ source }: { source: Citation }) {
  return <details className="source" data-source={source.index}>
    <summary>[{source.index}] {source.document_title}{source.document_version && ` v${source.document_version}`} · {source.locator}</summary>
    {source.snippet}
  </details>
}

export function Deck({ items, courseId }: {items: StudyItem[]; courseId: number}) {
  const [index, setIndex] = useState(0)
  const [flipped, setFlipped] = useState(false)
  const [selected, setSelected] = useState<number>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [results, setResults] = useState(() => items.map(i => i.mastered))
  const item = items[index]
  const quiz = item.correct !== null

  function move(to: number) {
    setFlipped(false)
    setSelected(undefined)
    setError('')
    setIndex(to)
  }

  async function submit(answer: number | boolean) {
    setBusy(true)
    setError('')
    try {
      const { mastered } = await attempt(courseId, item.id,
        typeof answer === 'boolean' ? { remembered: answer } : { choice: answer })
      setResults(old => old.map((r, i) => i === index ? mastered : r))
      if (typeof answer === 'number') setSelected(answer)
      else if (index < items.length - 1) move(index + 1)
      else setFlipped(false)
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const root = useEntrance('h3,.option', String(index))
  useEffect(() => {
    if (!flipped && selected === undefined) return
    const footer = root.current?.querySelector('footer')
    footer?.scrollIntoView({
      block: 'nearest',
      behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
    })
  }, [root, flipped, selected])
  return <div ref={root} className={flipped ? "deck flipped" : "deck"}>
    <header><strong>{quiz ? '单选小测' : '复习卡'}</strong>
      <span>已掌握 {results.filter(Boolean).length} / {items.length}</span></header>
    <progress value={results.filter(Boolean).length} max={items.length}/>
    <h3>{item.question}</h3>
    {quiz ? item.options.map((option, i) =>
      <button key={i} disabled={busy || selected !== undefined} onClick={() => submit(i)}
        className={'option ' + (selected === undefined ? '' : i === item.correct ? 'right' : i === selected ? 'wrong' : '')}>
        <b>{'ABC'[i]}</b>{option}
      </button>) : !flipped &&
        <button className="btn btn-secondary" onClick={() => setFlipped(true)}><RotateCw size={16}/>翻看答案</button>}
    {(flipped || selected !== undefined) && <div className="explanation" role="status">
      {quiz && <b>{selected === item.correct ? '答对了' : '正确答案 ' + 'ABC'[item.correct!]} · </b>}
      {item.answer}
      <Source source={item.source}/>
      {!quiz && <div className="button-row">
        <button disabled={busy} className="btn btn-secondary" onClick={() => submit(false)}>再练</button>
        <button disabled={busy} className="btn btn-primary" onClick={() => submit(true)}>已掌握</button>
      </div>}
    </div>}
    {error && <div role="alert">{error}</div>}
    <footer>
      <button aria-label="上一题" disabled={busy || !index} onClick={() => move(index - 1)}><ChevronLeft/></button>
      {index + 1} / {items.length}
      {results[index] !== null && (results[index] ? ' · 已掌握' : ' · 再练')}
      {index < items.length - 1 ?
        <button aria-label="下一题" disabled={busy} onClick={() => move(index + 1)}><ChevronRight/></button> :
        <button aria-label="从头练习" disabled={busy} onClick={() => move(0)}><RotateCw/></button>}
    </footer>
  </div>
}

export function Review({courseId}: {courseId: number}) {
  const [items, setItems] = useState<StudyItem[]>()
  const [error, setError] = useState('')
  const [filter, setFilter] = useState('全部')
  useEffect(() => {
    let live = true
    getStudy(courseId).then(rows => { if (live) setItems(rows) }).catch(e => setError(errorMessage(e)))
    return () => { live = false }
  }, [courseId, filter])
  const visible = items?.filter(i => filter === '全部' || (filter === '再练' ? i.mastered === false :
    filter === '复习卡' ? i.correct === null : i.correct !== null))
  return <div className="review">
    <h2><Library/> 复习</h2>
    <div className="tabs">{['全部', '复习卡', '小测', '再练'].map(name =>
      <button className={filter === name ? 'tab active' : 'tab'} key={name}
        onClick={() => { if (name !== filter) { setItems(undefined); setError(''); setFilter(name) } }}>{name}</button>)}</div>
    {error || (!visible ? '加载中…' : visible.length ? <Deck items={visible} courseId={courseId}/> :
      <div className="empty-state">{items?.length ? '暂无练习' : '在问答中选择「复习卡」或「小测」生成练习'}</div>)}
  </div>
}
