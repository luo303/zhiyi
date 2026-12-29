CREATE TABLE vision_model_settings (
    user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    base_url TEXT NOT NULL,
    model TEXT NOT NULL,
    api_key_ciphertext TEXT NOT NULL,
    default_mode TEXT NOT NULL CHECK (default_mode IN ('basic','smart','full')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE documents
    ADD COLUMN vision_mode TEXT NOT NULL DEFAULT 'basic' CHECK (vision_mode IN ('basic','smart','full')),
    ADD COLUMN vision_status TEXT NOT NULL DEFAULT 'off'
        CHECK (vision_status IN ('off','running','complete','partial','failed')),
    ADD COLUMN vision_stats JSONB NOT NULL DEFAULT '{}';

CREATE TABLE document_visuals (
    id BIGSERIAL PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    locator TEXT NOT NULL,
    page INTEGER,
    slide INTEGER,
    source_kind TEXT NOT NULL,
    object_key TEXT NOT NULL UNIQUE,
    digest TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    extraction JSONB NOT NULL,
    UNIQUE (document_id, ordinal),
    UNIQUE (document_id, id)
);

ALTER TABLE chunks
    ADD COLUMN kind TEXT NOT NULL DEFAULT 'text',
    ADD COLUMN visual_id BIGINT,
    ADD COLUMN source_span TEXT,
    ADD FOREIGN KEY (document_id, visual_id) REFERENCES document_visuals(document_id, id);
