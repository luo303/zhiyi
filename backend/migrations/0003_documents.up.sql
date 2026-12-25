-- 文档原文存 MinIO；documents/chunks 是文档事实。
CREATE TABLE documents (
    id BIGSERIAL PRIMARY KEY,
    course_id BIGINT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    object_key TEXT NOT NULL UNIQUE,
    content_type TEXT NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes >= 0),
    status TEXT NOT NULL CHECK (status IN ('processing', 'ready', 'failed')),
    error TEXT,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX documents_course_id_idx ON documents (course_id);
CREATE INDEX documents_status_idx ON documents (status);
COMMENT ON TABLE documents IS '课程文档及其处理状态';
COMMENT ON COLUMN documents.object_key IS 'MinIO 原文对象键';
COMMENT ON COLUMN documents.status IS 'processing/ready/failed';

CREATE TABLE chunks (
    id BIGSERIAL PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    course_id BIGINT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    content TEXT NOT NULL,
    locator TEXT NOT NULL,
    page INTEGER,
    slide INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (document_id, seq)
);
CREATE INDEX chunks_course_id_idx ON chunks (course_id);
CREATE INDEX chunks_document_id_idx ON chunks (document_id);
COMMENT ON TABLE chunks IS '文档切分片段（事实）；向量索引在 Elasticsearch';
COMMENT ON COLUMN chunks.locator IS '引用定位，如 第 3 页 / 第 2 张幻灯片 / 章节：xxx';
