import { Plus, X, ArrowUpRight, Search } from 'lucide-react'
import { useEffect, useState, useRef } from 'react'
import type { FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { createCourse, errorMessage, getCourses } from '../api'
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

  const visible = courses.filter(c => (c.title + ' ' + c.description).toLowerCase().includes(query.trim().toLowerCase()))
  return (
    <div className="page">
      <div className="page-head">
        <h1 className="page-title">我的课程</h1>
        <div className="button-row">
          {courses.length > 3 && <label className="search"><Search size={16}/>
            <input type="search" aria-label="搜索课程" placeholder="搜索课程" value={query} onChange={e => setQuery(e.target.value)}/>
          </label>}
          <button className="btn btn-primary" onClick={() => dialog.current?.showModal()}><Plus size={18}/>新建课程</button>
        </div>
      </div>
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
        <div className="course-grid">
          {visible.map(course => (
            <Link className="course-card" key={course.id} to={`/courses/${course.id}`}>
              <div className={'cover tone-' + course.id % 5}><span>{course.title.slice(0, 1)}</span><i/></div>
              <div className="card-text"><strong>{course.title}</strong><ArrowUpRight size={18}/></div>
              {course.description && <p>{course.description}</p>}
            </Link>
          ))}
          {!courses.length && !error && <button className="first-course" onClick={() => dialog.current?.showModal()}>
            <Plus/>创建第一门课程
          </button>}
          {!!courses.length && !visible.length && <p>没有匹配的课程</p>}
        </div>}
    </div>
  )
}
