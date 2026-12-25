# 共享数据模型与迁移技术方案

- 状态：已批准待开发（2026-12-23）；是字段与关系设计，不是已执行 DDL；2026-12-25 同步记忆唯一约束、卡片失效与引用简化
- 日期：2026-12-23
- 前置：F00–F13 各功能规格

## 1. 目的

统一跨功能实体、所有权、外键和迁移边界。字段详细语义以对应功能 Spec 为准，本文件约束表之间的组合，不允许不同分支各自创建同义表或冲突状态。

## 2. 分组

| 组 | 表 | 权威规格 |
| --- | --- | --- |
| 身份/课程 | users, auth_sessions, courses | F02/F03 |
| 模型 | model_profiles, model_credentials | F11 |
| 文档 | documents, document_versions, document_version_events, index_publications, chunks, embedding_batches | F05/F06 |
| 任务 | job_tasks, outbox_events, idempotency_records | F00/F04 |
| 会话/检索 | conversations, messages, citations, retrieval_traces, ui_blocks | F07/F08/F12 |
| 记忆 | learning_events, memory_candidates, memories, course_topics | F09 |
| 复习 | review_cards, review_card_sources, review_schedules, review_logs, quizzes, quiz_questions, quiz_question_sources, quiz_attempts | F10 |
| 评测 | evaluation_runs | F13 |

## 3. 通用列与约束

- 主键 UUID；所有时间 `TIMESTAMPTZ`，UTC 写入，RFC3339 输出。
- 业务枚举用字符串 + CHECK/共享 Schema，便于迁移和调试；不依赖前端字符串。
- `owner_id/course_id/document_version_id` 组成必要的复合唯一键，子表复合外键防止跨用户/课程错误关联。
- `created_at/updated_at` 非空，状态变更表追加审计；金额/向量等未使用类型不预留无关字段。
- JSONB 仅用于有 Schema 的可变定位、参数、事件 payload 和快照；权限、关联、状态不用无约束 JSON 代替外键。
- 删除默认软删除/归档；物理清理由 F04/F05 按保留策略执行，避免历史引用误指向新版本。

## 4. 关键关系

```text
users 1─* courses 1─* documents 1─* document_versions 1─* chunks
courses 1─* conversations 1─* messages 1─* citations *─1 chunks
users 1─* model_profiles 1─1 model_credentials
courses 1─* learning_events / memories / review_cards / quizzes
review_cards 1─1 review_schedules
review_cards 1─* review_logs / review_card_sources
quizzes 1─* quiz_attempts
job_tasks → aggregate（逻辑引用，不跨多态强外键）
```

`citations` 的 chunk 与 document_version 必须同一版本；`review_card_sources` 同理。`messages` 同时保存 owner/course/conversation，防止跨会话插入。`job_tasks.aggregate` 由 handler 白名单和任务创建服务验证，执行时重新加载。

## 5. 状态定义唯一来源

- 文档版本：F05/F06，ACTIVE 仅完整发布后；`index_publications` 独立记录 VERIFIED/PUBLISHING/PUBLISHED，generation 防止旧 Worker 覆盖新决定。
- 任务：F04，租约状态与业务状态分开。
- 消息：F08，COMPLETED 不包含截断/失败前缀。
- 记忆：F09，只有 ACTIVE 可读取。
- 卡片：F10，SOURCE_UNAVAILABLE / SOURCE_SUPERSEDED 不进入新复习。
- 模型：F11，已保存不等于已验证。

任何功能不得新增 `READY=就绪=可检索` 的歧义；READY 是待激活，ACTIVE 才是当前可用版本。

## 6. 索引与并发

- 所有 owner/course 列表：`(owner_id, course_id, created_at DESC, id)` 或对应稳定排序。
- 活动版本：`document_id/current_version_id` 唯一关系与状态索引，ES 查询前批量加载活动 IDs。
- 幂等：`(owner_id, operation, idempotency_key)` 唯一；任务 `(task_type, aggregate_id, idempotency_key)` 唯一。
- 当前记忆：按类型定义 ACTIVE 部分唯一索引；`MASTERY`/`REVIEW_NEED` 每主题一条，`MISCONCEPTION`/偏好/目标按 `topic_id + assertion_key` 可多条；全局记忆用 `NULLS NOT DISTINCT`。
- 学习事件：`(owner_id, type, dedup_key)` 唯一，不以可空来源列承担唯一性。
- 复习调度 card_id 唯一，提交锁行；日志 `(card_id, reviewed_at, id)`。
- ES 别名/索引名和 MinIO key 全局唯一且服务端生成。
- 发布：`(document_id, generation)` 唯一，业务目标状态与 outbox 同事务写入；提交要求 generation/lease 条件匹配。

## 7. 迁移策略

1. F00/F01 建立 Alembic 基线与身份/课程。
2. F04 任务表、F11 模型表。
3. F05/F06 文档/版本/chunks/Embedding。
4. F07/F08 会话/消息/引用/追踪。
5. F09/F10/F12 记忆、复习、UI 块。
6. F13 评测运行元数据。

迁移只追加，已合并不得重写；跨功能 PR 若修改共享表需架构审核和兼容说明。大数据 JSON/原文有大小上限，MinIO/ES 不是 PG 事务成员，崩溃按各功能补偿协议收敛。

## 8. 数据删除与隐私

- 遗忘记忆：先状态失效并阻止上下文，再按保留策略处理审计。
- 删除文档：先撤销活动检索，卡片 `SOURCE_UNAVAILABLE`；文档替换：旧卡 `SOURCE_SUPERSEDED`，仅支持重新生成，不自动迁移；历史引用显示原文删除/归档状态。
- 删除模型配置：撤销凭据与任务使用权，历史只留配置指纹。
- 账户永久删除非首期自助功能；若实施需独立 Spec，覆盖 PG/ES/MinIO、备份和日志。
- 评测 traces 和个人对话不提交 Git，模型密钥任何情况不提交。
