# 知忆 MVP 技术方案

日期：2026-12-25

> 说明：本文记录基础 MVP 链路及其当时的验证状态。跨会话长期记忆已在后续迭代加入，见 [memory.md](memory.md)；涉及长期记忆的数据结构、接口和限制以 memory.md 为准。对话链路已升级为 `CourseAgent` 多工具循环（按需检索、浏览大纲与连续阅读，工具轨迹 `tool_trace` 落库展示），流式与停止恢复最新实现以 [chat-agent.md](chat-agent.md) 和 [chat-streaming.md](chat-streaming.md) 为准。

## 目标与范围

MVP 打通一条可演示的链路：注册登录 → 创建课程 → 上传文档（MinIO）→ 解析/切分/平台 Embedding → PostgreSQL 切片事实 + Elasticsearch 全文/向量索引 → 每个课程多会话问答 → BM25 + 向量混合召回（RRF）→ 用户 BYOK 对话模型 → SSE 流式回答 + 后端映射引用。

后续实现见 [资料版本与删除](document-versions.md)、[课程智能回答与练习](study.md) 和 [长期记忆](memory.md)。下文保留初版设计。

本文记录的基础 MVP 链路不含长期记忆；复习卡/小测、智能组件页面、OCR（扫描版 PDF）、文档删除/版本管理、持久化任务队列不在范围内。

## 总体架构

以下为基础 MVP 链路；长期记忆的提炼与注入链路见 [memory.md](memory.md)。

```mermaid
flowchart LR
    A[上传文档] --> M[(MinIO 原文)]
    A --> PG[(PostgreSQL<br/>文档/切片/会话)]
    M --> P[解析]
    P --> C[切分]
    C --> E[平台内置 Embedding<br/>bge-m3]
    C --> PG
    E --> ES[(Elasticsearch<br/>IK BM25 + 向量)]
    Q[提问] --> R[混合召回 + RRF]
    ES --> R
    R --> L[用户 BYOK 对话模型]
    L --> U[SSE 流式回答 + 引用]
    U --> PG
```

## 文档入库

```mermaid
sequenceDiagram
    participant U as 前端
    participant API as FastAPI
    participant M as MinIO
    participant BG as BackgroundTasks
    participant EM as Embedding
    participant PG as PostgreSQL
    participant ES as Elasticsearch
    U->>API: POST /courses/{id}/documents
    API->>API: 校验项目/课程归属与文件格式
    API->>M: 保存不可变原文
    API->>PG: documents(status=processing)
    API-->>U: 202 Accepted
    API->>BG: ingest_document(document_id)
    BG->>M: 读取原文
    BG->>BG: 解析 → 切分
    BG->>EM: 批量向量化
    BG->>PG: 写入 chunks
    BG->>ES: bulk 索引 content + embedding
    BG->>PG: status=ready, chunk_count
```

- 解析器：`pypdf`（PDF 文本，逐页）、`python-pptx`（逐页）、`python-docx`（按标题分章节，包含表格）、Markdown（按标题分章节）。
- 切分：约 600 字符、80 字符重叠，保留 `locator`（如“第 3 页”“第 2 张幻灯片”“章节：xxx”）。
- 失败时清理已写入的切片和 ES 记录，文档标记 `failed` 并保存可读错误；前端显示失败原因并允许重试。

## 问答与引用

```mermaid
sequenceDiagram
    participant U as 前端
    participant API as FastAPI
    participant PG as PostgreSQL
    participant EM as Embedding
    participant ES as Elasticsearch
    participant LLM as 用户 BYOK 模型
    U->>API: POST /conversations/{id}/messages
    API->>PG: 校验会话归属，读取历史与就绪文档
    API->>EM: 问题向量化
    API->>ES: BM25 检索 ∥ kNN 向量检索
    ES-->>API: 两路命中，按课程/就绪文档过滤
    API->>API: RRF 融合，取 top 8 作为证据
    API->>PG: 保存 user 消息并更新会话标题
    API-->>U: SSE 开始
    API->>LLM: 带编号证据 + 近期会话历史，stream=true
    LLM-->>API: content delta
    API-->>U: event=token
    API->>PG: 保存 assistant 消息与 citations
    API-->>U: event=citations / event=done
```

- 检索过滤：`course_id` + 当前课程 `status=ready` 的 `document_id` 列表。
- 融合：BM25 与向量各自取候选（默认 20），按 `1/(60+rank)` 累加后取前 8。
- 证据编号从 1 开始，通过 system prompt 要求模型用 `[n]` 引用；后端用正则提取编号，只映射到本次检索到的真实切片，越界编号不生成引用。
- 无就绪文档或无检索命中时，不调用对话模型，直接流式返回明确的资料不足提示。
- SSE 事件：当前完整事件表（`status`、`user`、`sources`、`reasoning`、`token`、`citations`、`done`、`error` 与心跳 `: ping`）见 [chat-streaming.md](chat-streaming.md)。
- 会话历史只用于当前会话的上下文，不是长期记忆；长期记忆由独立模块管理，并在回答时与课程证据一起注入，见 [memory.md](memory.md)。

## BYOK 对话模型

- 每个用户一份配置：`base_url`、`model`、API Key。
- 只实现 OpenAI Chat Completions 协议；接口可填 Base URL 或完整 `/chat/completions` 地址，`/responses` 地址会被拒绝。
- API Key 使用以 `APP_SECRET_KEY` 派生的 Fernet 密钥加密存入 `chat_model_settings.api_key_ciphertext`；查询接口只返回 `has_api_key`。
- 修改配置时 API Key 可留空以保留旧值；清除配置会删除 Key。
- 平台 Embedding 不经过 BYOK，始终由部署环境变量 `EMBEDDING_*` 配置。

## 数据模型

| 表 | 作用 | 关键字段 |
| --- | --- | --- |
| `users` | 用户 | `email` 唯一、`password_hash` |
| `courses` | 课程 | `owner_id` 归属 |
| `documents` | 文档与处理状态 | `course_id`、`object_key`、`status(processing/ready/failed)`、`error`、`chunk_count` |
| `chunks` | 切片事实 | `document_id`、`course_id`、`seq`、`content`、`locator`、`page`、`slide` |
| `chat_model_settings` | BYOK 配置 | `user_id`、`base_url`、`model`、`api_key_ciphertext` |
| `conversations` | 课程下的会话（可多个） | `course_id`、`owner_id`、`title` |
| `messages` | 会话消息 | `conversation_id`、`role`、`content`、`reasoning`、`reasoning_ms`、`status`（0008/0009 新增）、`citations(jsonb)` |

基础 MVP 中切片向量不落 PostgreSQL；Elasticsearch 是课程切片向量与全文索引，可从 `chunks` 重新调用 Embedding 重建。长期记忆加入后，记忆向量保存在 PostgreSQL 的 `memory_vectors`（pgvector），课程切片向量仍在 Elasticsearch。

## 数据库迁移

- 位于 `backend/migrations/`，文件命名 `0001_xxx.up.sql` / `0001_xxx.down.sql`，与 GoForge 的设计一致。
- `app.db.migrate` 是最小执行器：加载、排序、版本记录、回滚一步、dirty 中断识别、force 修正。
- `schema_migrations(version, dirty, applied_at)`；执行顺序：写 dirty → 事务执行 SQL → 清除 dirty。失败时 SQL 回滚但 dirty 保留。
- 服务进程不自动迁移，显式执行 `PYTHONPATH=backend .venv/bin/python -m app.db.migrate up`。

## 接口摘要

- `POST /api/v1/auth/register`、`POST /api/v1/auth/login`、`GET /api/v1/auth/me`
- `POST/GET /api/v1/courses`、`GET /api/v1/courses/{id}`
- `POST/GET /api/v1/courses/{id}/documents`、`POST /api/v1/documents/{id}/retry`
- `GET/PUT/DELETE /api/v1/model-settings`
- `POST/GET /api/v1/courses/{id}/conversations`、`GET /api/v1/conversations/{id}`、`POST /api/v1/conversations/{id}/messages`（SSE）
- 长期记忆接口（`memories`、`memory-candidates`、`memory-settings`）见 [memory.md](memory.md)。

## 关键取舍

- PostgreSQL 存业务事实、切片文本与长期记忆；ES 存可重建的课程检索索引（含切片向量）。
- 原生 psycopg SQL，不引入 ORM/Alembic；迁移文件显式可读可回滚。
- 平台 Embedding 只需部署方配置；对话模型用户自行配置，避免平台承担生成模型密钥。
- 背景处理先用 FastAPI BackgroundTasks，避免为 MVP 提前引入持久化任务系统。
- 暂不做 OCR、删除、版本管理和复杂前端组件协议；长期记忆已在后续迭代实现，见 [memory.md](memory.md)。

## 验证

- 基础 MVP 当时：`ZHIYI_INTEGRATION=1 PYTHONPATH=backend .venv/bin/python -m pytest -q`，35 passed。集成测试使用临时数据库/ES 索引/MinIO bucket 和假 Embedding/LLM，不消耗外部模型额度。加入长期记忆后的当前全量测试结果见 [memory.md](memory.md)。
- 真实模型手动 E2E：SiliconFlow BAAI/bge-m3 向量化 + 用户 BYOK 对话模型（OpenAI Chat Completions 兼容）跑通上传、解析、混合检索、SSE 流式回答和引用；样例文档解析入库 25 个切片，问答返回 4 条引用。真实密钥只保存在本地忽略的 `.env`/测试数据库，不进入仓库。
- 前端 `npm run build` 通过；Vite 开发服务器页面与 `/api` 代理冒烟通过。
- 自动化测试使用的临时数据库、ES 索引和 MinIO bucket 会自动清理。

## 已知限制与后续方向

- 背景处理不是持久化任务：API 进程在处理中被重启时，文档可能停留在 `processing`；后续应引入数据库租约/重试恢复。
- 尚未实现扫描版 PDF 的 OCR；解析不到文本会失败。
- 课程检索当前是固定候选的 BM25 + 向量 RRF，没有重排、分数阈值和查询改写；已建立 v1 40 题基线并扩充到 v2 120 题（100 可回答 / 20 不可回答，见 [retrieval-eval.md](retrieval-eval.md) 与 [retrieval-eval-v2.md](retrieval-eval-v2.md)），尚未据此调参。
- 没有文档/课程/会话删除与版本管理；模型配置每个用户仅一份。
- 前端目前通过 Vite 代理访问 API，生产静态托管/反向代理尚未配置。
