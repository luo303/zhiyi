export type User = {
  id: number
  email: string
}

export type AuthResponse = {
  access_token: string
  token_type: string
  user: User
}

export type Course = {
  id: number
  title: string
  description: string
  created_at: string
  updated_at: string
}

export type VisionMode = 'basic' | 'smart' | 'full'
export type VisionSettings = ModelSettings & { enabled: boolean; default_mode: VisionMode }
export type VisionInput = {
  base_url?: string
  model?: string
  api_key?: string
  default_mode: VisionMode
  reuse_chat: boolean
}

export type DocumentItem = {
  id: number
  course_id: number
  series_id: string
  is_current: boolean
  deleting: boolean
  version: number
  filename: string
  content_type: string
  size_bytes: number
  status: "processing" | "ready" | "failed"
  error: string | null
  chunk_count: number
  vision_mode: VisionMode
  vision_status: 'off' | 'running' | 'complete' | 'partial' | 'failed'
  vision_stats: { calls?: number; recognized?: number; reused?: number; failed?: number; issues?: string[]; warning?: string }
  created_at: string
  updated_at: string
}

export type ModelSettings = {
  configured: boolean
  base_url: string | null
  model: string | null
  has_api_key: boolean
  updated_at?: string
}

export type Citation = {
  index: number
  chunk_id: number
  document_id: number
  document_title: string
  document_version?: number
  locator: string
  page: number | null
  slide: number | null
  snippet: string
  visual_id?: number | null
  kind?: string
  source_span?: string | null
}

export type MessageStatus = "completed" | "stopped" | "failed"

export type ToolTraceItem = {
  call_id: string
  round: number
  name: string
  label: string
  status: 'running' | 'done' | 'error' | 'skipped' | string
  detail: string
  duration_ms: number
  /** Offset into message reasoning (characters) where this tool call started. */
  reasoning_chars?: number
}

export type Message = {
  id: number | string
  role: "user" | "assistant"
  content: string
  reasoning?: string
  status?: MessageStatus
  citations: Citation[]
  toolTrace?: ToolTraceItem[]
  created_at?: string
  items?: StudyItem[]
  /** Live-turn-only rendering hints; absent on persisted messages. */
  streaming?: boolean
  error?: string
  phase?: string
  citationsVerified?: boolean
  mode?: Mode
  reasoningMs?: number
  reasoningStartedAt?: number
  elapsedMs?: number
}

export type Conversation = {
  id: number
  course_id: number
  title: string
  created_at: string
  updated_at: string
}

export type ConversationDetail = Conversation & {
  messages: Message[]
}

export type MemoryCategory = "profile" | "preference" | "habit" | "goal" | "project" | "rule"
export type MemoryMode = "auto" | "suggest" | "off"

export type MemoryItem = {
  id: number
  category: MemoryCategory
  value: string
  scope: string
  status: "active" | "archived"
  version: number
  created_at: string
  updated_at: string
  source: "manual" | "chat" | null
  automatic: boolean
  evidence: string | null
  message_id: number | null
  conversation_id: number | null
}

export type MemoryProfile = {
  facts: { id: number; text: string }[]
  behavior: { id: number; text: string }[]
}

export type MemoryCandidate = {
  id: number
  conversation_id: number
  message_id: number
  category: MemoryCategory
  value: string
  scope: string
  evidence: string
  action: "create" | "update" | "reinforce"
  target_id: number | null
  base_version: number
  certainty: "explicit" | "inferred"
  status: "pending" | "accepted" | "rejected"
  created_at: string
  target_value: string | null
  target_version: number | null
  target_status: "active" | "archived" | null
}

export type MemoryVersion = {
  version: number
  category: MemoryCategory
  value: string
  scope: string
  status: "active" | "archived"
  source: "manual" | "chat"
  automatic: boolean
  message_id: number | null
  conversation_id: number | null
  created_at: string
  evidence: string | null
}

export type MemorySettings = {
  mode: MemoryMode
}

export type StudyItem = {
  id: number
  question: string
  answer: string
  options: string[]
  correct: number | null
  mastered: boolean | null
  source: Citation
}

export type Mode = 'auto' | 'cards' | 'quiz' | 'compare' | 'steps' | 'map' | 'glossary' | 'timeline' | 'pitfalls' | 'checklist' | 'chart'
