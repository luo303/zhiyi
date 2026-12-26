import { BookOpen, BookMarked, Brain, Settings2, LogOut } from 'lucide-react'
import type { ReactNode } from 'react'
import { BrowserRouter, Link, NavLink, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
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
      <Link className="brand" to="/"><BookOpen/>知忆</Link>
      <div className="nav-links">
        <NavLink className="nav-link" to="/"><BookMarked size={17}/>课程</NavLink>
        <NavLink className="nav-link" to="/memory"><Brain size={17}/>记忆</NavLink>
        <NavLink className="nav-link" to="/settings"><Settings2 size={17}/>模型设置</NavLink>
        <button aria-label="退出登录" title="退出登录"
          className="btn btn-ghost"
          onClick={() => {
            clearToken()
            navigate('/login')
          }}
        >
          <LogOut size={17}/>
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
