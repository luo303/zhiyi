import { Children, isValidElement, useState } from 'react'
import type { ReactNode } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

function Steps({children}: {children?: ReactNode}) {
  const steps = Children.toArray(children).filter(isValidElement)
  const [current, setCurrent] = useState<number>()
  if (steps.length < 2) return <ol>{children}</ol>
  return <div className="steps">
    <div className="tools">
      <button aria-pressed={current === undefined} onClick={() => setCurrent(undefined)}>全部步骤</button>
      {steps.map((_, i) => <button key={i} aria-pressed={current === i} onClick={() => setCurrent(i)}>{i+1}</button>)}
    </div>
    {current === undefined ? <ol>{children}</ol> : <ol start={current + 1}>{steps[current]}</ol>}
  </div>
}

function Comparison({children}: {children?: ReactNode}) {
  const [column, setColumn] = useState(-1)
  return <div className="comparison"><table onClick={event => {
    const cell = (event.target as HTMLElement).closest('td,th') as HTMLTableCellElement | null
    if (cell) setColumn(cell.cellIndex === column ? -1 : cell.cellIndex)
  }}>
    <colgroup>{Array.from({length: column + 1}, (_, i) =>
      <col className={i === column ? 'highlight' : ''} key={i}/>)}</colgroup>
    {children}
  </table></div>
}

export default function Answer({content}: {content: string}) {
  return <Markdown skipHtml remarkPlugins={[remarkGfm]} components={{
    ol: Steps, table: Comparison, img: () => null, a: ({children}) => <>{children}</>,
  }}>{content}</Markdown>
}
