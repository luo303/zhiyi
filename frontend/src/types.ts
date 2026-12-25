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

export type DocumentItem = {
  id: number
  course_id: number
  filename: string
  content_type: string
  size_bytes: number
  status: "processing" | "ready" | "failed"
  error: string | null
  chunk_count: number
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
  locator: string
  page: number | null
  slide: number | null
  snippet: string
}

export type Message = {
  id: number | string
  role: "user" | "assistant"
  content: string
  citations: Citation[]
  created_at?: string
  pending?: boolean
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
