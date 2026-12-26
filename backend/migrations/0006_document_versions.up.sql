ALTER TABLE documents
    ADD COLUMN series_id UUID NOT NULL DEFAULT gen_random_uuid(),
    ADD COLUMN version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    ADD COLUMN is_current BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN deleting BOOLEAN NOT NULL DEFAULT false,
    ADD UNIQUE (course_id, series_id, version);
UPDATE documents SET is_current = true WHERE status = 'ready';
CREATE UNIQUE INDEX documents_current_idx ON documents(course_id, series_id) WHERE is_current;
