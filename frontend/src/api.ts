import type {
  AuthResponse,
  VisionSettings,
  VisionInput,
  VisionMode,
  StudyItem,
  Mode,
  Citation,
  Conversation,
  ConversationDetail,
  Course,
  DocumentItem,
  MemoryCandidate,
  MemoryCategory,
  MemoryItem,
  MemoryMode,
  ModelSettings,
  MemoryProfile,
  MemorySettings,
  MemoryVersion,
  ToolTraceItem,
} from "./types"
import { resetLiveStore } from "./chat/live.ts"

const API_BASE = '/api/v1'
const TOKEN_KEY = 'zhiyi_token'

export class ApiError extends Error {
  status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

export function getToken(): string | null {
  return window.localStorage.getItem(TOKEN_KEY)
}

export function setToken(token: string | null): void {
  resetLiveStore()
  if (token) {
    window.localStorage.setItem(TOKEN_KEY, token)
  } else {
    window.localStorage.removeItem(TOKEN_KEY)
  }
}

export function clearToken(): void {
  setToken(null)
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error && error.message) return error.message
  return '请求失败'
}

function parseDetail(detail: unknown, fallback: string): string {
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => (typeof item === 'object' && item && 'msg' in item ? String((item as { msg: unknown }).msg ?? '') : ''))
      .filter(Boolean)
    if (messages.length) return messages.join('；')
  }
  return fallback
}

async function readApiError(response: Response): Promise<ApiError> {
  let message = `请求失败（${response.status}）`
  try {
    const text = await response.text()
    if (text) {
      try {
        const body = JSON.parse(text)
        if (body && typeof body === 'object' && 'detail' in body) {
          message = parseDetail((body as { detail: unknown }).detail, message)
        }
      } catch {
        message = text.slice(0, 200)
      }
    }
  } catch {
    // keep the generic message
  }
  return new ApiError(message, response.status)
}

function handleUnauthorized(response: Response, token: string | null): void {
  if (response.status !== 401 || !token) return
  clearToken()
  if (window.location.pathname !== '/login') {
    window.location.assign('/login')
  }
}

async function fetchOrThrow(path: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(path, init)
  } catch {
    throw new ApiError('网络请求失败，请确认后端服务已启动', 0)
  }
}

async function apiFetch<T>(path: string, init: RequestInit = {}, auth = true): Promise<T> {
  const token = auth ? getToken() : null
  const headers = new Headers(init.headers)
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const response = await fetchOrThrow(`${API_BASE}${path}`, { ...init, headers })
  if (!response.ok) {
    handleUnauthorized(response, token)
    throw await readApiError(response)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export function register(email: string, password: string): Promise<AuthResponse> {
  return apiFetch('/auth/register', {
    method: 'POST',
    body: JSON.stringify({ email, password }),
  }, false)
}

export function login(email: string, password: string): Promise<AuthResponse> {
  return apiFetch('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ email, password }),
  }, false)
}

export function getModelSettings(): Promise<ModelSettings> {
  return apiFetch('/model-settings')
}

export function saveModelSettings(payload: {
  base_url: string
  model: string
  api_key?: string
}): Promise<ModelSettings> {
  return apiFetch('/model-settings', {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function clearModelSettings(): Promise<void> {
  return apiFetch('/model-settings', { method: 'DELETE' })
}

export const getVisionSettings = () => apiFetch<VisionSettings>('/model-settings/vision')
export const saveVisionSettings = (input: VisionInput) => apiFetch<VisionSettings>('/model-settings/vision',
  { method: 'PUT', body: JSON.stringify(input) })
export const testVisionSettings = (input: VisionInput) => apiFetch('/model-settings/vision/test',
  { method: 'POST', body: JSON.stringify(input) })
export const clearVisionSettings = () => apiFetch<void>('/model-settings/vision', { method: 'DELETE' })

export async function fetchVisual(docId: number, id: number, signal: AbortSignal) {
  const token = getToken()
  const response = await fetchOrThrow(`${API_BASE}/documents/${docId}/visuals/${id}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {}, signal,
  })
  if (!response.ok) {
    handleUnauthorized(response, token)
    throw await readApiError(response)
  }
  return response.blob()
}

export function getCourses(): Promise<Course[]> {
  return apiFetch('/courses')
}

export function getCourse(courseId: number): Promise<Course> {
  return apiFetch(`/courses/${courseId}`)
}

export function createCourse(title: string, description: string): Promise<Course> {
  return apiFetch('/courses', {
    method: 'POST',
    body: JSON.stringify({ title, description }),
  })
}

export function getDocuments(courseId: number): Promise<DocumentItem[]> {
  return apiFetch(`/courses/${courseId}/documents`)
}

export function uploadDocument(courseId: number, file: File, previousId?: number, mode?: VisionMode): Promise<DocumentItem> {
  const form = new FormData()
  form.append('file', file)
  const params = new URLSearchParams()
  if (previousId) params.set('previous_id', String(previousId))
  if (mode) params.set('vision_mode', mode)
  return apiFetch(`/courses/${courseId}/documents?${params}`, {
    method: 'POST',
    body: form,
  })
}

export function reparseDocument(id: number, mode: VisionMode): Promise<DocumentItem> {
  return apiFetch(`/documents/${id}/reparse?vision_mode=${mode}`, { method: 'POST' })
}

export function retryDocument(documentId: number): Promise<DocumentItem> {
  return apiFetch(`/documents/${documentId}/retry`, { method: 'POST' })
}

export function getConversations(courseId: number): Promise<Conversation[]> {
  return apiFetch(`/courses/${courseId}/conversations`)
}

export function createConversation(courseId: number): Promise<Conversation> {
  return apiFetch(`/courses/${courseId}/conversations`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
}

export async function getConversation(conversationId: number): Promise<ConversationDetail> {
  type RawMessage = Omit<import('./types').Message, 'reasoningMs' | 'toolTrace'> & {
    reasoning_ms?: number
    tool_trace?: ToolTraceItem[]
  }
  const detail = await apiFetch<Omit<ConversationDetail, 'messages'> & { messages: RawMessage[] }>(`/conversations/${conversationId}`)
  return {
    ...detail,
    messages: detail.messages.map(({ reasoning_ms, tool_trace, ...rest }) => ({
      ...rest,
      reasoningMs: typeof reasoning_ms === 'number' ? reasoning_ms : 0,
      toolTrace: Array.isArray(tool_trace) ? tool_trace : [],
    })),
  }
}

export type DonePayload = {
  conversation_id: number
  message_id: number
  content: string
  reasoning: string
  citations: Citation[]
  items: StudyItem[]
  status: 'completed' | 'stopped' | 'failed'
  elapsed_ms: number
  reasoning_ms: number
  tool_trace?: ToolTraceItem[]
}

export type StreamHandlers = {
  onToken: (delta: string) => void
  onCitations: (citations: Citation[]) => void
  onDone: (payload: DonePayload) => void
  onError: (message: string) => void
  onStatus?: (stage: string) => void
  onUser?: (messageId: number) => void
  onSources?: (citations: Citation[]) => void
  onReasoning?: (delta: string) => void
  onTool?: (item: ToolTraceItem) => void
}

function handleStreamBlock(block: string, handlers: StreamHandlers): boolean {
  let eventName = 'message'
  let data = ''
  for (const line of block.split('\n')) {
    if (line.startsWith('event:')) {
      eventName = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      const piece = line.slice(5)
      data = data ? `${data}\n${piece.replace(/^ /, '')}` : piece.replace(/^ /, '')
    }
  }
  if (!data) return false
  let payload: Record<string, unknown>
  try {
    payload = JSON.parse(data)
  } catch {
    throw new ApiError('对话流数据格式错误', 0)
  }
  if (eventName === 'token') handlers.onToken(String(payload.delta ?? ''))
  else if (eventName === 'reasoning') handlers.onReasoning?.(String(payload.delta ?? ''))
  else if (eventName === 'status') handlers.onStatus?.(String(payload.stage ?? ''))
  else if (eventName === 'user' && typeof payload.message_id === 'number') handlers.onUser?.(payload.message_id)
  else if (eventName === 'sources') handlers.onSources?.((payload.citations as Citation[]) ?? [])
  else if (eventName === 'tool') handlers.onTool?.(payload as unknown as ToolTraceItem)
  else if (eventName === 'citations') handlers.onCitations((payload.citations as Citation[]) ?? [])
  else if (eventName === 'done') {
    handlers.onDone(payload as unknown as DonePayload)
    return true
  } else if (eventName === 'error') {
    const message = String(payload.message ?? '对话处理失败')
    handlers.onError(message)
    throw new ApiError(message, 0)
  }
  return false
}

export async function streamMessage(
  conversationId: number,
  content: string,
  handlers: StreamHandlers,
  mode: Mode,
  signal: AbortSignal,
): Promise<void> {
  const token = getToken()
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  }
  if (token) headers.Authorization = `Bearer ${token}`
  const response = await fetchOrThrow(
    `${API_BASE}/conversations/${conversationId}/messages`,
    {
      method: 'POST',
      headers,
      signal,
      body: JSON.stringify({ content, mode }),
    },
  )
  if (!response.ok) {
    handleUnauthorized(response, token)
    throw await readApiError(response)
  }
  const reader = response.body?.getReader()
  if (!reader) throw new ApiError('浏览器不支持流式读取', 0)
  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    buffer = buffer.replace(/\r\n/g, '\n')
    let boundary = buffer.indexOf('\n\n')
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary)
      buffer = buffer.slice(boundary + 2)
      if (block.trim() && handleStreamBlock(block, handlers)) {
        reader.releaseLock()
        return
      }
      boundary = buffer.indexOf('\n\n')
    }
  }
  buffer += decoder.decode()
  if (buffer.trim() && handleStreamBlock(buffer, handlers)) return
  throw new ApiError('连接中断，回答未完成', 0)
}

export function getMemories(): Promise<MemoryItem[]> {
  return apiFetch<{ items: MemoryItem[] }>("/memories").then((value) => value.items)
}

export function getMemoryProfile(): Promise<MemoryProfile> {
  return apiFetch("/memories/profile")
}

export function createMemory(payload: {
  category: MemoryCategory
  value: string
  scope: string
}): Promise<MemoryItem> {
  return apiFetch("/memories", {
    method: "POST",
    body: JSON.stringify(payload),
  })
}

export function updateMemory(
  memoryId: number,
  payload: {
    expected_version: number
    category?: MemoryCategory
    value?: string
    scope?: string
    status?: "active" | "archived"
  },
): Promise<MemoryItem> {
  return apiFetch(`/memories/${memoryId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  })
}

export function getMemoryVersions(memoryId: number): Promise<MemoryVersion[]> {
  return apiFetch<{ items: MemoryVersion[] }>(`/memories/${memoryId}/versions`).then(
    (value) => value.items,
  )
}

export function getMemoryCandidates(): Promise<MemoryCandidate[]> {
  return apiFetch<{ items: MemoryCandidate[] }>("/memory-candidates").then(
    (value) => value.items,
  )
}

export function decideMemoryCandidate(
  candidateId: number,
  decision: "accept" | "reject",
  value?: string,
): Promise<{ decision: string; memory_id: number | null }> {
  return apiFetch(`/memory-candidates/${candidateId}/decision`, {
    method: "POST",
    body: JSON.stringify({ decision, ...(value ? { value } : {}) }),
  })
}

export function getMemorySettings(): Promise<MemorySettings> {
  return apiFetch("/memory-settings")
}

export function setMemorySettings(mode: MemoryMode): Promise<MemorySettings> {
  return apiFetch("/memory-settings", {
    method: "PATCH",
    body: JSON.stringify({ mode }),
  })
}

export function activateDocument(id: number): Promise<DocumentItem> {
  return apiFetch(`/documents/${id}/activate`, { method: 'POST' })
}

export function deleteDocument(id: number): Promise<void> {
  return apiFetch(`/documents/${id}`, { method: 'DELETE' })
}

export function getStudy(courseId: number): Promise<StudyItem[]> {
  return apiFetch(`/courses/${courseId}/study`)
}

export function attempt(courseId: number, id: number, result: {choice: number} | {remembered: boolean}) {
  return apiFetch<{mastered: boolean}>(`/courses/${courseId}/study/${id}`, {
    method: 'POST', body: JSON.stringify(result),
  })
}
