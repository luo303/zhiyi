ALTER TABLE messages
    ADD COLUMN reasoning_ms INTEGER NOT NULL DEFAULT 0 CHECK (reasoning_ms >= 0);

COMMENT ON COLUMN messages.reasoning_ms IS '思考耗时（毫秒），从首次思考增量到首个正文增量；无思考或历史消息为 0';
