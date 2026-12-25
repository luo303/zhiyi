# F05 文档上传与版本管理技术方案

- 状态：T05 已合并 `main`（PR #8）；review 修复在 `fix/f05-review-fixes` 分支实现并通过受控测试（待 PR 合并）；解析/索引仍为 `NOT_RUN`
- 日期：2026-12-23（2026-12-25 记录实现与验收）
- 前置：F00–F04
- 下游：F06 解析/索引、F08 引用、F10 卡片失效

## 1. 范围

个人课程中上传 DOCX/PPTX/PDF/Markdown，保存不可变原文，追踪每次版本、替换、失败、重试、停用和删除。上传 API 不自行解析文档，不将“上传成功”当作“可检索”。

不支持 OCR、分片/断点上传、共享课程、在线编辑 Office、执行宏或远程资源。首期单文件 50 MiB，单批最多 20 个，超限拒绝；前端展示后端配置的实际限制。

## 2. 数据模型

### `documents`

```text
id UUID PK, course_id UUID NOT NULL, owner_id UUID NOT NULL,
title VARCHAR(255) NOT NULL,
current_version_id UUID NULL,
status VARCHAR(24) NOT NULL,
created_at TIMESTAMPTZ, updated_at TIMESTAMPTZ,
deleted_at TIMESTAMPTZ NULL, version INTEGER NOT NULL DEFAULT 1,
publication_generation INTEGER NOT NULL DEFAULT 1
```

`publication_generation` 与 Outbox `generation` 一致从 1 开始（迁移默认值 1，约束 `>= 1`；2026-12-25 统一此前草稿中的 `DEFAULT 0`）。

### `document_versions`

```text
id UUID PK, document_id UUID NOT NULL,
course_id UUID NOT NULL, owner_id UUID NOT NULL,
version_no INTEGER NOT NULL,
object_key VARCHAR(512) UNIQUE NOT NULL,
original_filename VARCHAR(255) NOT NULL,
sha256 CHAR(64) NOT NULL, size_bytes BIGINT NOT NULL,
media_type VARCHAR(150) NOT NULL, file_extension VARCHAR(12) NOT NULL,
parser_profile VARCHAR(80) NULL, chunking_profile VARCHAR(80) NULL,
embedding_profile VARCHAR(128) NULL,
index_name VARCHAR(255) NULL,
status VARCHAR(24) NOT NULL,
failure_code VARCHAR(80) NULL, failure_detail TEXT NULL,
created_at, activated_at, archived_at TIMESTAMPTZ,
UNIQUE(document_id, version_no)
```

### `document_version_events`

`id, document_version_id, from_status, to_status, task_id?, error_code?, created_at`。追加记录转换原因，供状态恢复和审计；用户界面不暴露内部堆栈。

约束：文档、版本、课程 owner 一致；`documents.current_version_id` 只能是本文档 ACTIVE 版本；`document_versions.status` 从 `ACTIVE` 改为其他状态时，如果仍被 `documents.current_version_id` 引用则触发器拒绝（`0006_document_integrity`），调用方必须先切换或清空 `current_version_id`（F06 发布先激活新版本并把文档指针切到新版本，再退休旧版本；T05 删除先清空文档指针再归档版本）。版本状态 `UPLOADING/QUEUED/PARSING/CHUNKING/EMBEDDING/INDEXING/READY/ACTIVE/RETIRING/ARCHIVED/FAILED`。聚合状态从当前/最近版本派生，不允许任意设置 ACTIVE。

## 3. 上传事务与对象顺序

1. 验证会话、CSRF、课程归属、未归档、文件数量/大小/扩展名/声明 MIME。
2. 流式读取上传内容，同时计算 SHA-256 和字节数；临时文件落受控目录，不在内存保存 50 MiB 全部内容。
3. 校验真实文件签名：PDF `%PDF-`、DOCX/PPTX ZIP 容器与必要内容类型、Markdown 的 UTF-8/文本约束。容器内部结构由 F06 成熟库进一步解析。
4. 生成 `document_id/version_id/object_key`。对象键：`users/{owner_id}/courses/{course_id}/documents/{document_id}/versions/{version_id}/source{safe_extension}`，不使用原始文件名作为路径。
5. MinIO 完整写入并核对大小/ETag 或服务端 checksum；创建 DB 文档/版本 `QUEUED` 与 ingestion 任务，事务提交后返回 `202`。
6. 失败清理临时文件。DB 提交失败则创建/记录孤儿对象清理；API 不返回入库成功。
7. 前端以文档 ID 轮询真实状态，文档列表显示“上传中/解析中/索引中/就绪/失败”，无虚假百分比。

建议采用“对象先写、事务后提交”以保留可重试原文，同时通过受控暂存 key 或短期上传记录限制未授权孤儿对象；对象创建、事务提交的异常路径均需集成测试。

## 4. 重复上传与版本替换

- 同课程相同 SHA-256 且 parser/chunking/Embedding 配置相同（T05 中 parser/chunking profile 为 NULL，按 `IS NOT DISTINCT FROM` 空值安全比较；原始文件名、扩展名别名与对象键不参与判定）：提示已有资料并复用现有文档/版本（`duplicate=true`，不写对象、不新建任务），不默认启动付费重处理；同一批次的相同内容文件也按同规则去重并指向首个计划。
- 同一 `document_id` 替换：锁文档后创建递增 `version_no`，同一文档最多一个未终结处理版本；旧 ACTIVE 继续用于新问答。新版本 READY 后，F06 先将新索引加入 alias，再由 PG 短事务切换（新 ACTIVE、旧 RETIRING），不暂停该文档新回答；旧索引随后异步移除并删除。
- 不允许直接覆盖旧对象或原地改 chunks；历史回答始终固定旧 `document_version_id`。
- 重复 `Idempotency-Key` 相同请求返回原文档/任务状态；同 key 不同请求返回 409。上传请求指纹至少包含课程、替换目标、文件 SHA-256 和声明类型，不能直接套用 JSON 请求体哈希。上传处理中的同 key 同请求返回 `REPLAY_PENDING`（202 与原计划结果快照）；完成后返回 `REPLAY_TERMINAL` 原结果。已提交的 `PENDING` 快照超过 `IDEMPOTENCY_PENDING_TTL_SECONDS`（默认 300 秒），或旧版无快照 `PENDING` 记录，可由同 key 同请求接管并生成新计划；旧尝试通过 `attempt_token` fencing，不能完成或释放新预留。

## 5. 状态与失败

| 场景 | 行为 |
| --- | --- |
| 上传校验失败 | 无活动版本，无 ingestion 任务，明确错误码 |
| Worker 解析失败 | 版本 `FAILED`；旧版本继续服务；新版本不可检索 |
| 无旧版本且处理中 | 文档显示真实阶段，不能问答/制卡 |
| 重试 | 失败版本创建新任务或新版本（由内容是否变化决定），复用已完成批次 |
| 替换发布 | 新 `ACTIVE`、旧 `RETIRING`；旧索引从 alias 移除并删除后旧 `ARCHIVED`；异常按 F06 收敛 |
| 停用/删除 | 先撤销活动资格，再移除并删除检索索引；卡片标 `SOURCE_UNAVAILABLE`；原文按保留策略清理 |

错误码至少：`UNSUPPORTED_MEDIA_TYPE, FILE_TOO_LARGE, TOO_MANY_FILES, INVALID_FILE_SIGNATURE, EMPTY_DOCUMENT, ENCRYPTED_DOCUMENT, NO_TEXT_LAYER, DOCUMENT_NOT_ACTIVE, DOCUMENT_ARCHIVED, INGESTION_FAILED, VERSION_CONFLICT`。

## 6. API

以下路径均带 `/api/v1` 前缀。

| 路径 | 行为 |
| --- | --- |
| `GET /courses/{id}/documents` | 本人课程、游标分页；返回聚合和当前/最近版本状态 |
| `POST /courses/{id}/documents` | multipart `files` 1–20 个（单请求可多文件，已确认裁决），202；可选 `replace_document_id` |
| `GET /documents/{id}` | 详情、版本、阶段、失败码、chunk 数，不泄露对象 key |
| `GET /documents/{id}/versions` | 历史版本列表，按课程/用户校验 |
| `POST /documents/{id}/retry` | 幂等重试失败版本；202 |
| `DELETE /documents/{id}` | 显式停用/删除，返回处理状态 |
| `GET /documents/{id}/content?version_id=` | 授权原文下载或短期预签名 URL，固定版本 |

历史引用可访问归档版本，直到用户明确永久删除；普通文档列表默认只显示当前活动版本。原文响应设置安全 `Content-Disposition` 和正确 MIME，不把 Office/PDF 当 HTML 执行。

## 7. 删除与下游联动

删除事务将 current 版本活动资格撤销，文档标 `deleted_at`，阻止新检索/问答/制卡；随后任务将索引从 alias 移除并直接删除、标记依赖卡片 `SOURCE_UNAVAILABLE`、按保留策略删 MinIO 原文。清理失败不恢复检索。历史回答保留有限审计，但原文不可再取时界面明确“原始资料已删除”。

替换提交后，F06/F10 的清理任务将依赖旧版本的 ACTIVE/DRAFT 卡片标记为 `SOURCE_SUPERSEDED` 并暂停新复习；仅支持用户重新生成卡片，不做自动映射迁移，历史作答记录保留。

## 8. 验收

1. 四格式合法上传、MIME/扩展名伪造、空/加密/损坏、超限、批量数量验证。
2. 对象/DB 任一步失败均可恢复，不返回虚假成功，不产生可检索半成品。
3. 替换处理期间旧版本继续服务；切换不暂停该文档新回答、不出现检索空窗；旧索引在 alias 移除后删除；历史回答仍定位旧原文。
4. 重试/重复上传/Worker 接管不重复文档或副作用。
5. 跨用户上传、读取、替换、删除均拒绝；归档课程不能上传。
6. 删除立即不可检索，卡片失效，清理任务可重入；替换后旧卡停用并可重新生成。

## 9. 实现与验证记录（T05，2026-12-25，功能分支；review 修复见 `fix/f05-review-fixes`）

- 迁移 `0005_documents` 创建 `documents`、`document_versions`、`document_version_events`；owner/course 通过 `courses(id, owner_id)`、`documents(id, course_id, owner_id)` 复合外键校验，`documents_validate_current_version` 触发器保证 `current_version_id` 仅指向本文档 `ACTIVE` 版本，部分唯一索引 `uq_document_versions_one_unfinished` 保证同文档最多一个未终结版本。`idempotency_records` 的 operation 约束通过追加迁移扩展 `DOCUMENT_MUTATION`，未改写 0002。
- 迁移 `0006_document_integrity`：`idempotency_records` 增加 `attempt_token` 并允许 `PENDING` 保存结果快照；新增 `document_versions_guard_status` 触发器阻止把仍被 `documents.current_version_id` 引用的版本从 `ACTIVE` 改为其他状态，减少绕过发布流程直接退休当前版本的可能。
- 实现 `app/domain/documents.py`（状态机、文件数量、文件名清洗、扩展名/MIME 归类、PDF/Office/Markdown 真实签名与加密/压缩炸弹检查、对象键生成与匹配）、`app/adapters/storage/objects.py`（受限分块流式暂存与 SHA-256、MinIO 写入后大小/metadata 校验、幂等删除、短期预签名）、`app/schemas/documents.py`、`app/repositories/documents.py`、`app/services/documents.py`、`app/api/v1/documents.py`、`app/worker/handlers/cleanup_document.py` 与 `app/worker/handlers/ingest_document.py`（均注册进固定 `HANDLERS`）。`ingest_document` 目前为占位：校验 payload 归属/版本/generation 后将任务归还租约并延后 60 秒（保持 `PENDING`、attempts 不消耗），非法 payload 永久失败 `INGEST_PAYLOAD_INVALID`，等 F06 替换为真实解析 handler。
- 明确裁决：`POST /courses/{id}/documents` 接受 multipart `files` 1–20 个，202 返回逐文件结果；超过 20 个返回 `TOO_MANY_FILES`；替换只能单文件，多文件替换返回 422 `VALIDATION_ERROR`。
- 重复内容判定使用同课程 owner 未删除文档中 `sha256` 相同、`parser_profile/chunking_profile/embedding_profile` 空值安全相同（T05 中前两者为 `NULL`）且状态非 `FAILED/ARCHIVED` 的版本；原始文件名和扩展名别名不参与判定；同一批次内相同内容也去重并指向首个计划，返回 `duplicate=true` 且不写对象/新任务。同 key 不同请求（含不同替换目标、不同操作）返回 409 `IDEMPOTENCY_CONFLICT`。
- 幂等：上传预留事务内完成 `begin`、课程/替换校验、计划生成、结果快照（计划 ID 与 `QUEUED` 状态）和 `record_pending`；处理中相同请求返回 `REPLAY_PENDING` 202 快照，不再写对象；完成后 `REPLAY_TERMINAL` 返回原结果。`PENDING` 成功提交后可重放，失败会释放预留；超过 `IDEMPOTENCY_PENDING_TTL_SECONDS`（默认 300 秒）或旧版无快照 `PENDING` 记录可被同 key 同请求接管并生成新 `attempt_token`，旧尝试无法 `complete` 或释放新预留（409 `IDEMPOTENCY_CONFLICT`）且其已写对象被清理。
- 失败路径：预留阶段 `_plan` 等异常返回 503 并回滚，无文档/幂等残留；对象写入或持久化失败时尽力删除已写对象（包括写入前登记的当前计划），记录安全日志 `artifact_cleanup_failed`（不含密钥/对象内容）；删除失败的对象与 DB 事务失败后的对象登记 `cleanup_document` 孤儿任务（payload 含 `object_key`、`document_id`、`version_id`），返回 503；释放预留失败记录 `idempotency_release_failed` 并保留 `PENDING` 记录等待 TTL 接管；删除任务与孤儿清理均由 Worker 重试，`CLEANUP_FAILED` 可退避重试且缺失对象视为成功。`migrations/env.py` 使用 `disable_existing_loggers=False`，避免进程内迁移禁用应用 logger。
- 文档上下文接口 `get_document_context` 仅接受 `ACTIVE/RETIRING/ARCHIVED` 版本；显式指定 `QUEUED/FAILED` 等未发布版本返回 409 `DOCUMENT_NOT_ACTIVE`，默认仍取当前版本。
- 已执行验证：`ZHIYI_INTEGRATION=1 .venv/bin/python -m pytest -q` 为 `464 passed`（Windows 虚拟环境对应 `.venv/Scripts/python.exe`；T05 初次合并时基线为 `450 passed`）；`scripts/check_contracts.py` 通过且 OpenAPI 契约未变化；OpenAPI 响应不含 `object_key`、`failure_detail`、租约/内部密钥字段。新增覆盖：`ingest_document` 注册与恢复后延后/非法 payload/删除取消、pending 幂等重放与过期接管、同批去重、补偿失败日志与孤儿回退、版本状态触发器、显式未发布版本拒绝。测试使用合成最小 PDF/DOCX/PPTX/Markdown 文件与本机 PG/MinIO，不访问真实课件或模型。
- 未执行：真实文档解析/切分/Embedding/ES 索引与发布、真实课件探测、真实模型调用均为 `NOT_RUN`（属于 F06 后续任务）；上传成功仅表示版本 `QUEUED` 且原文已不可变保存，不表示可检索。
