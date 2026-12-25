# F05 文档上传与版本管理技术方案

- 状态：已批准待开发（2026-12-23）；尚未实现；2026-12-25 调整替换为无空窗流程，旧卡替换后只停用不迁移
- 日期：2026-12-23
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
publication_generation INTEGER NOT NULL DEFAULT 0
```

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

约束：文档、版本、课程 owner 一致；`documents.current_version_id` 只能是本文档 ACTIVE 版本。版本状态 `UPLOADING/QUEUED/PARSING/CHUNKING/EMBEDDING/INDEXING/READY/ACTIVE/RETIRING/ARCHIVED/FAILED`。聚合状态从当前/最近版本派生，不允许任意设置 ACTIVE。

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

- 同课程相同 SHA-256 且内容/解析/切分/Embedding 配置相同：提示已有资料，可选择复用现有文档或创建新版本，不默认启动付费重处理。
- 同一 `document_id` 替换：锁文档后创建递增 `version_no`，同一文档最多一个未终结处理版本；旧 ACTIVE 继续用于新问答。新版本 READY 后，F06 先将新索引加入 alias，再由 PG 短事务切换（新 ACTIVE、旧 RETIRING），不暂停该文档新回答；旧索引随后异步移除并删除。
- 不允许直接覆盖旧对象或原地改 chunks；历史回答始终固定旧 `document_version_id`。
- 重复 `Idempotency-Key` 相同请求返回原文档/任务状态；同 key 不同请求返回 409。上传请求指纹至少包含课程、替换目标、文件 SHA-256 和声明类型，不能直接套用 JSON 请求体哈希。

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
| `POST /courses/{id}/documents` | multipart 单文件，202；可选 `replace_document_id` |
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
