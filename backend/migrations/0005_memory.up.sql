-- 长期记忆：当前值、版本、来源证据、待确认候选、抽取进度、用户设置和向量。
-- 记忆召回使用 pgvector 与关键词；记忆是用户级跨会话数据。
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE memories (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    category TEXT NOT NULL CHECK (category IN ('profile', 'preference', 'habit', 'goal', 'project', 'rule')),
    value TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX memories_owner_status_idx ON memories (owner_id, status, updated_at DESC, id DESC);
COMMENT ON TABLE memories IS '长期记忆当前值；owner 隔离，跨会话使用';
COMMENT ON COLUMN memories.category IS 'profile/preference/habit/goal/project/rule';
COMMENT ON COLUMN memories.scope IS '空为全局；课程或项目名表示适用范围';
COMMENT ON COLUMN memories.status IS 'active 可被召回，archived 表示用户不再使用';

CREATE TABLE memory_versions (
    owner_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    memory_id BIGINT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    version INTEGER NOT NULL CHECK (version >= 1),
    category TEXT NOT NULL,
    value TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('active', 'archived')),
    source TEXT NOT NULL CHECK (source IN ('manual', 'chat')),
    automatic BOOLEAN NOT NULL DEFAULT false,
    message_id BIGINT REFERENCES messages(id) ON DELETE SET NULL,
    conversation_id BIGINT REFERENCES conversations(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (memory_id, version)
);
CREATE INDEX memory_versions_owner_memory_idx ON memory_versions (owner_id, memory_id, version DESC);
COMMENT ON TABLE memory_versions IS '每次记忆修改的快照；可追溯到来源消息或人工操作';

CREATE TABLE memory_evidence (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    memory_id BIGINT NOT NULL,
    version INTEGER NOT NULL,
    message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    conversation_id BIGINT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    excerpt TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (memory_id, version, message_id),
    FOREIGN KEY (memory_id, version) REFERENCES memory_versions(memory_id, version) ON DELETE CASCADE
);
CREATE INDEX memory_evidence_owner_memory_idx ON memory_evidence (owner_id, memory_id, version DESC, id DESC);
COMMENT ON TABLE memory_evidence IS '记忆来源于用户消息的连续原文证据；不同版本可以有多条证据';

CREATE TABLE memory_candidates (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    conversation_id BIGINT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    category TEXT NOT NULL CHECK (category IN ('profile', 'preference', 'habit', 'goal', 'project', 'rule')),
    value TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('create', 'update', 'reinforce')),
    target_id BIGINT REFERENCES memories(id) ON DELETE CASCADE,
    base_version INTEGER NOT NULL DEFAULT 0 CHECK (base_version >= 0),
    certainty TEXT NOT NULL CHECK (certainty IN ('explicit', 'inferred')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'rejected')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at TIMESTAMPTZ
);
CREATE INDEX memory_candidates_pending_idx ON memory_candidates (owner_id, status, id DESC);
COMMENT ON TABLE memory_candidates IS '模型提出的待确认记忆变更；未确认前不参与问答';

CREATE TABLE memory_settings (
    owner_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    mode TEXT NOT NULL DEFAULT 'auto' CHECK (mode IN ('auto', 'suggest', 'off')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
COMMENT ON TABLE memory_settings IS '长期记忆模式：auto 自动保存明确新信息，suggest 只生成候选，off 关闭';

CREATE TABLE memory_extractions (
    owner_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, message_id)
);
COMMENT ON TABLE memory_extractions IS '已完成记忆提炼的用户消息，防止重复提炼';

CREATE TABLE memory_vectors (
    owner_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    memory_id BIGINT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    model_key TEXT NOT NULL,
    embedding vector(1024) NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, memory_id)
);
CREATE INDEX memory_vectors_model_idx ON memory_vectors (owner_id, model_key);
COMMENT ON TABLE memory_vectors IS '长期记忆当前版本的向量；由平台内置 embedding 生成';
