import { Library, Orbit, Settings, LogOut, Sun, Moon } from 'lucide-react'
import { lazy, Suspense, useLayoutEffect, useState } from 'react'
import { Mark, animateIcon, useEntrance } from './Motion'
import type { ReactNode } from 'react'
import { BrowserRouter, Link, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { clearToken, getToken } from './api'
import AuthPage from './pages/AuthPage'
import CoursesPage from './pages/CoursesPage'
import MemoryPage from './pages/MemoryPage'
import SettingsPage from './pages/SettingsPage'

const CoursePage = lazy(() => import('./pages/CoursePage'))

function RequireAuth({ children }: { children: ReactNode }) {
  return getToken() ? <>{children}</> : <Navigate to="/login" replace />
}

const destinations = [['/', '课程', Library], ['/memory', '记忆', Orbit], ['/settings', '模型设置', Settings]] as const

function Shell() {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const [light, setLight] = useState(() => localStorage.getItem('zhiyi-theme') === 'light')
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = light ? 'light' : 'dark'
    localStorage.setItem('zhiyi-theme', light ? 'light' : 'dark')
  }, [light])
  const auth = pathname === '/login' || pathname === '/register'
  const current = pathname.startsWith('/courses/') ? '/' : pathname
  const page = useEntrance('main', pathname, { y: 0 })
  useLayoutEffect(() => {
    window.scrollTo(0, 0)
  }, [pathname])
  return <div ref={page} className={auth ? 'guest' : 'shell'} onMouseOver={animateIcon} onFocus={animateIcon}>
    {!auth && <nav className="rail" aria-label="主导航">
      <Link className="brand" to="/"><Mark/>知忆</Link>
      <div className="destinations">
        {destinations.map(([url, label, Icon]) =>
          <Link key={url} to={url} aria-current={current === url ? 'page' : undefined}>
            <Icon/>{label}
          </Link>)}
      </div>
      <button aria-label="退出登录" title="退出登录" onClick={() => {clearToken(); navigate('/login')}}><LogOut/></button>
    </nav>}
    <button className="theme" aria-label={light ? '切换深色' : '切换浅色'} onClick={() => setLight(!light)}>
      {light ? <Moon/> : <Sun/>}
    </button>
    <main>
        <Routes>
          <Route path="/login" element={<AuthPage mode="login" />} />
          <Route path="/register" element={<AuthPage mode="register" />} />
          <Route path="/" element={<RequireAuth><CoursesPage /></RequireAuth>} />
          <Route path="/courses/:courseId" element={<RequireAuth><Suspense fallback={<div className="loading">加载中…</div>}><CoursePage /></Suspense></RequireAuth>} />
          <Route path="/memory" element={<RequireAuth><MemoryPage /></RequireAuth>} />
          <Route path="/settings" element={<RequireAuth><SettingsPage /></RequireAuth>} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
    </main>
  </div>
}

export default function App() {
  return <BrowserRouter><Shell/></BrowserRouter>
}
