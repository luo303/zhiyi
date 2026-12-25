import type { ReactNode } from 'react'
import { BrowserRouter, Link, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { clearToken, getToken } from './api'
import AuthPage from './pages/AuthPage'
import CoursePage from './pages/CoursePage'
import CoursesPage from './pages/CoursesPage'
import MemoryPage from './pages/MemoryPage'
import SettingsPage from './pages/SettingsPage'

function RequireAuth({ children }: { children: ReactNode }) {
  return getToken() ? <>{children}</> : <Navigate to="/login" replace />
}

function AppNav() {
  const location = useLocation()
  const navigate = useNavigate()
  const onAuthPage = location.pathname === '/login' || location.pathname === '/register'
  if (!getToken() || onAuthPage) return null
  return (
    <nav className="app-nav">
      <Link className="brand" to="/">知忆</Link>
      <div className="nav-links">
        <Link className="nav-link" to="/">课程</Link>
        <Link className="nav-link" to="/memory">记忆</Link>
        <Link className="nav-link" to="/settings">模型设置</Link>
        <button
          className="btn btn-ghost"
          onClick={() => {
            clearToken()
            navigate('/login')
          }}
        >
          退出
        </button>
      </div>
    </nav>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <AppNav />
      <main className="app-main">
        <Routes>
          <Route path="/login" element={<AuthPage mode="login" />} />
          <Route path="/register" element={<AuthPage mode="register" />} />
          <Route path="/" element={<RequireAuth><CoursesPage /></RequireAuth>} />
          <Route path="/courses/:courseId" element={<RequireAuth><CoursePage /></RequireAuth>} />
          <Route path="/memory" element={<RequireAuth><MemoryPage /></RequireAuth>} />
          <Route path="/settings" element={<RequireAuth><SettingsPage /></RequireAuth>} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>
    </BrowserRouter>
  )
}
