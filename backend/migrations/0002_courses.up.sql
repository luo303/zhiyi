-- 课程按 owner 隔离，文档与对话都挂在课程下。
CREATE TABLE courses (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX courses_owner_id_idx ON courses (owner_id);
COMMENT ON TABLE courses IS '课程';
COMMENT ON COLUMN courses.owner_id IS '所属用户';
