import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { createCourse, errorMessage, getCourses } from '../api'
import { formatDate } from '../format'
import type { Course } from '../types'

export default function CoursesPage() {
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

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">课程</h1>
          <p className="page-subtitle">上传课程资料，开始有依据的问答。</p>
        </div>
      </div>
      <section className="panel create-card">
        <h2 className="panel-title">新建课程</h2>
        <form className="course-form" onSubmit={handleCreate}>
          <label className="field">
            <span>课程名称</span>
            <input
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              maxLength={100}
              placeholder="例如：软件测试"
              required
            />
          </label>
          <label className="field">
            <span>简介（可选）</span>
            <input
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              maxLength={500}
              placeholder="一句话说明这门课"
            />
          </label>
          <button className="btn btn-primary" type="submit" disabled={creating}>
            {creating ? '创建中…' : '创建课程'}
          </button>
        </form>
        {error && <div className="banner banner-error">{error}</div>}
      </section>
      {loading ? (
        <div className="loading">加载中…</div>
      ) : courses.length === 0 ? (
        <div className="empty-state panel">还没有课程。先创建一门课程，再上传课件。</div>
      ) : (
        <div className="course-grid">
          {courses.map((course) => (
            <Link className="course-card" key={course.id} to={`/courses/${course.id}`}>
              <div className="course-card-title">{course.title}</div>
              <div className="course-card-desc">{course.description || '暂无简介'}</div>
              <div className="course-card-meta">创建于 {formatDate(course.created_at)}</div>
            </Link>
          ))}
        </div>
      )}
    </div>
  )
}
