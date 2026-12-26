CREATE TABLE study_items (
    id BIGSERIAL PRIMARY KEY,
    message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    chunk_id BIGINT NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    options JSONB NOT NULL,
    correct INTEGER,
    mastered BOOLEAN
);
CREATE INDEX study_message_idx ON study_items(message_id);
CREATE INDEX study_chunk_idx ON study_items(chunk_id);
