-- assistant 消息保存本轮 Agent 工具调用轨迹快照，仅用于展示，不进入下一轮 prompt、引用映射或记忆提炼。
ALTER TABLE messages
    ADD COLUMN tool_trace JSONB NOT NULL DEFAULT '[]'::jsonb;

COMMENT ON COLUMN messages.tool_trace IS '本轮 Agent 工具查阅轨迹（工具名、中文标签、状态、摘要、耗时），仅展示用';
