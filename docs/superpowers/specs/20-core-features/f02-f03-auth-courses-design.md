# F02/F03 认证、课程与学习设置技术方案

- 状态：已批准待开发（2026-12-23）；尚未实现
- 日期：2026-12-23
- 前置：F00、F01
- 责任：身份与课程功能负责人

## 1. 范围

学生邮箱注册、登录、退出、会话管理、CSRF 防护、统一资源所有权，以及个人多课程与学习设置。无教师端、组织、公开课程、第三方 OAuth 或共享权限。

## 2. 数据模型

### `users`

| 字段 | 类型/约束 |
| --- | --- |
| `id` | UUID PK |
| `email` | 规范化邮箱，唯一索引 |
| `password_hash` | 成熟自适应密码哈希，不保存明文 |
| `created_at`, `updated_at` | UTC |
| `disabled_at` | 可空；禁用后拒绝新会话 |

### `auth_sessions`

`id, user_id, token_hash UNIQUE, csrf_token_hash, created_at, expires_at, last_seen_at, revoked_at`。浏览器只持有随机原始 session token 和 CSRF token；数据库保存其 SHA-256/HMAC 哈希。Cookie 为 HttpOnly、SameSite=Lax、生产 Secure、Path=/，不设置 Domain。

### `courses`

```text
id UUID PK, owner_id UUID NOT NULL REFERENCES users,
title VARCHAR(120) NOT NULL, description TEXT (max 2000),
active_index_alias VARCHAR(255) UNIQUE NOT NULL,
embedding_profile VARCHAR(128) NOT NULL,
generation_profile_id UUID NULL,
answer_mode VARCHAR(40) DEFAULT 'COURSE_ONLY',
memory_capture_enabled BOOLEAN DEFAULT TRUE,
personalization_enabled BOOLEAN DEFAULT TRUE,
version INTEGER DEFAULT 1, created_at, updated_at, archived_at NULL
```

`generation_profile_id` 只能引用本人有效配置；数据库复合约束/服务验证禁止指向他人配置。活动别名为服务端生成，不接收前端输入。另存 `settings_updated_at` 与 `memory_settings_version`，供 F09 Worker 在关闭开关后拒绝旧候选生效。

## 3. 密码与会话流程

### 注册

1. 限制请求体和邮箱/密码长度；邮箱 trim，邮箱账号部分和域名统一小写，域名按 IDNA 规范化；不接受控制字符或不符合邮箱语法的值。
2. 校验密码为 12–128 个 Unicode 码点，拒绝 NUL/控制字符；允许密码管理器生成的随机密码，不强制无意义组合规则。
3. 使用 Argon2id（首选，锁定库和参数）哈希，参数随库验证并保存于哈希字符串。
4. 插入用户并创建初始会话；邮箱冲突统一提示，避免不必要的信息枚举。
5. 按 IP 和邮箱限流，成功/失败日志不记录密码或令牌。

### 登录/退出

登录验证用户与密码；统一“邮箱或密码错误”。成功轮换 session token，设置过期时间和 Cookie；注销撤销当前会话并清 Cookie。开发默认会话有效期 7 天，可配置；持续使用不无限延长。

认证依赖每次读取 token hash、有效期和 `revoked_at`，加载用户；不把用户权限缓存到长期 JWT。首期不实现邮箱验证/找回密码，界面不放置虚假入口。

## 4. CSRF 与跨域

- 登录/注册使用受控表单路径、SameSite 和 Origin 校验；其余 Cookie 鉴权写接口必须 `X-CSRF-Token`。
- CSRF token 通过 `GET /api/v1/auth/session` 返回给当前会话；数据库仅存 hash。
- 服务端验证 `Origin`/`Referer` 白名单；拒绝反射任意 Origin 和允许凭据的 `*` CORS。
- GET 不修改业务状态。预签名原文 URL 只能短期读取且绑定已授权对象。

## 5. API 契约

以下路径均带 `/api/v1` 前缀。

| 路径 | 请求/响应重点 |
| --- | --- |
| `POST /auth/register` | `{email,password}` → 用户和会话；201 |
| `POST /auth/login` | 同上；成功轮换 Cookie |
| `POST /auth/logout` | CSRF；撤销会话；204 |
| `GET /auth/session` | 当前用户、过期时间、CSRF token；无会话 401 |
| `GET /courses` | 游标分页，默认未归档，只列本人 |
| `POST /courses` | `{title,description?,generation_profile_id?}`；服务端生成别名 |
| `GET /courses/{id}` | 返回课程、文档/待复习计数，可后续拆分统计 |
| `PATCH /courses/{id}` | 标题/描述/配置/回答模式；带 `version` |
| `DELETE /courses/{id}` | 归档课程，禁止新问答和上传，不立即物理删除原文 |
| `GET/PATCH /courses/{id}/memory-settings` | 独立修改 capture/personalization，立即影响下一请求 |

示例：

```json
{
  "id": "uuid",
  "title": "软件测试",
  "description": "",
  "answer_mode": "COURSE_ONLY",
  "generation_profile_id": null,
  "memory_capture_enabled": true,
  "personalization_enabled": true,
  "version": 3,
  "archived_at": null
}
```

课程归档需二次确认，提示资料保留策略。归档不删除历史引用；恢复归档是显式 PATCH 操作，需重新核对活动版本/索引。

## 6. 权限实现

统一 `CourseService.get_owned_course(user_id, course_id, include_archived=False)`，不能由每个路由拼接不受控过滤。所有下游调用传递服务端得到的 `CourseContext`。跨用户课程、文档、模型配置、会话、记忆、复习、评测均返回 404。

权限测试矩阵：本人/另一用户 × 课程/文档/会话/模型/记忆/卡片 × 读取/创建/修改/删除。特别测试 URL ID 替换、请求体 owner 伪造、合法课程配他人 profile、归档后继续上传和问答。

## 7. 设置语义与失败

- `answer_mode` 只接受 `COURSE_ONLY`、`COURSE_WITH_GENERAL_KNOWLEDGE`；默认前者。
- 记忆两个开关独立；关闭 capture 立即使未完成候选失效，关闭 personalization 立即停止读取稳定记忆。
- 未配置生成模型不阻止创建课程、上传文档和 BM25 调试；需要生成的功能返回 `GENERATION_PROFILE_REQUIRED`。
- 删除/归档课程先禁止新操作，再异步清理；不能因 ES/MinIO 清理失败而继续检索已归档资料。

## 8. 验收

1. 注册/登录/退出/过期/撤销/禁用、Cookie 属性与 CSRF 全链路测试。
2. 密码、token、CSRF 不明文入库、不进入日志和响应。
3. 跨用户/跨课程权限矩阵全部通过，不能通过 body 修改 owner。
4. 课程归档/恢复与版本冲突行为正确，活动别名只能服务端生成。
5. 记忆开关和回答模式在下一请求生效；没有模型配置时非生成功能仍可用。
