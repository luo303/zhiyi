import { Plus, X, ArrowUpRight, Search, LayoutGrid, List } from 'lucide-react'
import { useEffect, useState, useRef } from 'react'
import type { FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { createCourse, errorMessage, getCourses } from '../api'
import { Sculpture, useEntrance } from '../Motion'
import type { Course } from '../types'

export default function CoursesPage() {
  const dialog = useRef<HTMLDialogElement>(null)
  const [query, setQuery] = useState('')
  const navigate = useNavigate()
  const [courses, setCourses] = useState<Course[]>([])
  const [loading, setLoading] = useState(true)
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const data = await getCourses()
        if (!cancelled) setCourses(data)
      } catch (err) {
        if (!cancelled) setError(errorMessage(err))
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  async function handleCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError('')
    const trimmedTitle = title.trim()
    if (!trimmedTitle) {
      setError('请填写课程名称')
      return
    }
    setCreating(true)
    try {
      const course = await createCourse(trimmedTitle, description.trim())
      setCourses((previous) => [course, ...previous])
      setTitle('')
      setDescription('')
      navigate(`/courses/${course.id}`)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setCreating(false)
    }
  }

  const [list, setList] = useState(() => localStorage.getItem('zhiyi-view') === 'list')
  const page = useEntrance('.course-card, .first-course', loading + '-' + list)
  const visible = courses.filter(c => (c.title + ' ' + c.description).toLowerCase().includes(query.trim().toLowerCase()))
  return (
    <div ref={page} className="page library">
      <div className="page-head">
        <h1>我的课程</h1>
        <button className="btn btn-primary" onClick={() => dialog.current?.showModal()}><Plus/>新建课程</button>
      </div>
      {!!courses.length && <div className="library-tools">
        <label className="search"><Search/>
          <input type="search" aria-label="搜索课程" placeholder="搜索课程" value={query} onChange={e => setQuery(e.target.value)}/>
        </label>
        <div className="segmented">
          {[LayoutGrid,List].map((Icon,i) => <button key={i} aria-pressed={list === !!i}
            aria-label={i ? '列表视图' : '画廊视图'} onClick={() => {
              setList(!!i)
              localStorage.setItem('zhiyi-view', i ? 'list' : 'grid')
            }}><Icon/></button>)}
        </div>
      </div>}
      <dialog aria-label="新建课程" ref={dialog} onClose={() => setError('')}>
        <div className="page-head"><h2 className="panel-title">新建课程</h2>
          <button aria-label="关闭" onClick={() => dialog.current?.close()}><X size={19}/></button>
        </div>
        <form className="form" onSubmit={handleCreate}>
          <label className="field">
            <span>课程名称</span>
            <input
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              maxLength={100}
              autoFocus
              required
            />
          </label>
          <label className="field">
            <span>简介（可选）</span>
            <input
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              maxLength={500}
            />
          </label>
          <button className="btn btn-primary" type="submit" disabled={creating}>
            {creating ? '创建中…' : '创建课程'}
          </button>
        </form>
        {error && <div className="banner banner-error">{error}</div>}
      </dialog>
      {error && !dialog.current?.open && <div role="alert">{error}</div>}
      {loading ? <div className="loading">加载中…</div> :
        <div className={list ? 'course-list' : 'course-grid'}>
          {visible.map(course => (
            <Link className="course-card" key={course.id} to={`/courses/${course.id}`}>
              <div className="cover"><Sculpture variant={course.id % 4} small/></div>
              <div className="card-text"><strong>{course.title}</strong>
                {course.description && <p>{course.description}</p>}
              </div>
              <ArrowUpRight/>
            </Link>
          ))}
          {!courses.length && !error && <button className="first-course" onClick={() => dialog.current?.showModal()}>
            <Sculpture/><span><Plus/>创建第一门课程</span>
          </button>}
          {!!courses.length && !visible.length && <p>没有匹配的课程</p>}
        </div>}
    </div>
  )
}
