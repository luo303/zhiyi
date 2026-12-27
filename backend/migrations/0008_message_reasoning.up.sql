-- assistant 消息保存思考快照与完成状态；思考只用于展示，不进入引用、练习或后续对话上下文。
ALTER TABLE messages
    ADD COLUMN reasoning TEXT NOT NULL DEFAULT '',
    ADD COLUMN status TEXT NOT NULL DEFAULT 'completed',
    ADD CONSTRAINT messages_status_check CHECK (status IN ('completed', 'stopped', 'failed'));

COMMENT ON COLUMN messages.reasoning IS '模型推理过程（reasoning_content 或 <think> 段），仅展示用，旧消息为空字符串';
COMMENT ON COLUMN messages.status IS 'assistant 消息完成状态：completed / stopped / failed；user 消息恒为 completed';
