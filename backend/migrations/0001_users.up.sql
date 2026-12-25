-- 用户账号。密码只保存 Argon2id 哈希。
CREATE TABLE users (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
COMMENT ON TABLE users IS '用户账号';
COMMENT ON COLUMN users.email IS '登录邮箱，统一小写';
COMMENT ON COLUMN users.password_hash IS 'Argon2id 密码哈希';
