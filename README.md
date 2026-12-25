# 知忆（ZhiYi）

具备长期学习记忆的课程问答与复习系统。

知忆以高校学生自己上传的课程资料为事实边界，将分散的课件、大纲、实验指导、习题和笔记统一解析与索引，提供带可验证引用的课程问答，并把学习偏好、疑问和复习反馈沉淀为可查看、可纠正、可遗忘的长期记忆。

> **当前状态：T00–T05 已合并并验证；T05 review 修复在 `fix/f05-review-fixes` 功能分支实现并通过受控测试（待 PR 合并），文档解析/切分/索引与真实模型调用为 `NOT_RUN`。** 已提供 FastAPI、共享契约、独立 PG/ES/MinIO、迁移、会话认证、个人课程与学习设置 API、PostgreSQL 持久任务/Outbox/租约 Worker、BYOK 模型配置加密、SSRF 受限出口、模型适配器与无成本模型桩，以及课程文档流式上传、不可变原文对象、版本生命周期、固定版本原文短期下载与清理任务。前端页面、解析/检索/问答、长期记忆与复习尚未实现。

## 设计目标

- **资料统一入库**：PDF、Markdown、PPTX、DOCX 异步解析、结构切分、文本和向量索引，使用 PyMuPDF、python-pptx、python-docx、markdown-it-py 等成熟 Python 库。
- **课程内可溯源问答**：Elasticsearch BM25 + 向量混合召回，回答可定位到原始文档版本和页码/幻灯片。
- **资料不足不乱答**：明确说明知识库未覆盖或需要澄清；通用知识辅助默认关闭，开启后独立标注为“非课程资料”，不能冒充有引用的课程回答。
- **长期学习记忆**：跨会话保存有来源、有状态的偏好、学习目标和复习需求，支持纠正与遗忘。
- **有依据的复习**：从课程证据生成复习卡，通过 FSRS 调度练习，保留完整作答记录。
- **轻量智能界面**：模型输出受 Schema 约束的内容块，前端固定组件渲染回答、对比、小测、复习和文档进度。
- **用数据验收**：固定评测集、检索基线、引用/拒答指标、记忆场景、复习调度测试和消融报告。

## 核心链路

```text
上传文档 → 格式校验 → MinIO 保存原文 → 异步解析/切分/向量化
         → ES 完整索引与校验 → 文档 ACTIVE（就绪）
                                      ↓
学生提问 → 课程过滤 → BM25 + 向量 + RRF → 证据上下文
         → 带引用回答 → 原文核验 → 学习事件 → 长期记忆
                                      ↓
                        有来源复习卡 → 间隔复习 → 更新学习状态
```

设计细节：

- [技术方案审核包](docs/superpowers/specs/REVIEW.md)（架构负责人审核入口）
- [技术规格总索引](docs/superpowers/specs/README.md)（按架构、平台、核心功能、学习体验、评测分类）
- [团队实施计划入口](docs/superpowers/plans/2026-12-23-team-implementation-roadmap.md)（已批准，按任务分支交付）
- [认证、课程与学习设置](docs/superpowers/specs/20-core-features/f02-f03-auth-courses-design.md)（T02 后端验收记录）
- [F04 PostgreSQL 持久任务与恢复](docs/superpowers/specs/10-platform/f04-job-queue-design.md)（T03 实现与验收记录）
- [F11 Embedding 与 BYOK 模型接入](docs/superpowers/specs/20-core-features/f11-model-gateway-design.md)（T04 实现与验证记录）
- [F05 文档上传与版本管理](docs/superpowers/specs/20-core-features/f05-document-upload-design.md)（T05 实现与验证记录）
- [系统总体设计](docs/superpowers/specs/00-overview/system-design.md)
- [团队交付与功能拆分](docs/superpowers/specs/00-overview/team-delivery-design.md)
- [F00 共享工程与 API 契约](docs/superpowers/specs/10-platform/f00-shared-contracts-design.md)
- [长期记忆、复习与智能界面](docs/superpowers/specs/30-learning-experience/learning-experience-design.md)
- [评测设计](docs/superpowers/specs/40-evaluation/evaluation-design.md)
- [开发与 SDD 约束](AGENTS.md)

## 拟定架构

| 层 | 方案 |
| --- | --- |
| 前端 | React + TypeScript + Vite；SSE 流式回答；白名单动态组件 |
| 后端 | Python + FastAPI 模块化单体；独立文档/记忆 Worker |
| 业务数据库 | PostgreSQL 16，保存用户、课程、任务、消息、记忆、复习和评测记录 |
| 检索 | Elasticsearch 8.15.3，BM25 + dense vector + RRF |
| 原文存储 | MinIO，不可变原始文件及必要解析产物 |
| Embedding | SiliconFlow `BAAI/bge-m3`，1024 维，部署环境变量配置密钥，索引启动校验 |
| 生成模型 | 用户 BYOK，前端配置 OpenAI-compatible 接口，后端加密保存密钥并代理调用 |
| 异步任务 | PostgreSQL 持久任务、租约、有限重试和幂等恢复 |

不采用首期微服务、Kafka、Redis 或独立向量数据库。PostgreSQL 是业务事实源，ES 索引可以重建，模型不直接操作数据库或执行前端代码。

## Docker 镜像约束

开发环境使用以下固定镜像，不拉取其他版本：

```text
docker.elastic.co/elasticsearch/elasticsearch:8.15.3@sha256:01c1732062b4a846c5ca687b0094b89bad0bfed00c6d71626db32fb8f3131a78
pgvector/pgvector:pg16
pgsty/minio:RELEASE.2026-08-04T00-00-00Z
docker.elastic.co/kibana/kibana:8.15.3   # 可选检索调试
```

团队默认使用官方 ES 8.15.3。本机若已有预置的 ES 8.15.3 镜像，可在 ignored `.env` 中设置 `ELASTICSEARCH_IMAGE` 覆盖，不把个人镜像名写进仓库文档。

已实测使用 `zhiyi-*` 独立容器、网络、数据卷和端口（默认 19200、15432、19000、19001），不影响已有 `mindos-*` 服务。ES 8.15.3 已实测认证、1024 维向量、bulk、alias 和 kNN；官方镜像切换后的干净环境探测仍需补跑。中文检索方案使用官方镜像内置 `cjk` 分析器，不需要安装插件，待 T07 实测。

## 启动与开发

### 前置要求

团队成员准备 Python 3.12、[`uv`](https://docs.astral.sh/uv/)、Docker 与 Docker Compose。首次需要拉取上述固定镜像；已有预置镜像可跳过拉取。所有命令均从仓库根目录执行，不依赖个人目录或特定操作系统路径。

### 首次准备

仅在首次获取项目或依赖变更后执行安装：

```bash
uv venv .venv --seed
uv pip sync --python .venv/bin/python requirements/base.txt
```

准备开发环境配置：

```bash
cp .env.example .env
```

编辑 `.env`，填写独立随机密钥、PostgreSQL、Elasticsearch 和 MinIO 凭据。开发环境的管理员账号和密码应与 PostgreSQL 初始账号一致。`.env` 已被 Git 忽略，不得提交。已有数据卷不会因修改 `.env` 自动更新凭据；凭据变更需按数据库、ES、MinIO 的账号管理流程同步处理，不能用删除数据卷代替。

### 启动开发环境

先启动基础设施并确认健康，再执行迁移，最后启动 API：

```bash
# 新机器或缺少固定镜像时先显式拉取一次；已有镜像可跳过。
docker compose -p zhiyi-dev \
  -f deploy/compose.infra.yml --env-file .env pull --policy always

# 启动 PostgreSQL、Elasticsearch、MinIO。
docker compose -p zhiyi-dev \
  -f deploy/compose.infra.yml --env-file .env up -d

# 查看状态；三个服务应显示 healthy。
docker compose -p zhiyi-dev \
  -f deploy/compose.infra.yml --env-file .env ps

# 首次启动及数据库结构变更后执行迁移。
.venv/bin/python -m alembic -c migrations/alembic.ini upgrade head

# 启动 FastAPI，支持热重载。
.venv/bin/python -m uvicorn app.main:app --app-dir backend --reload
```

另开终端验证：

```bash
curl --fail http://127.0.0.1:8000/health/ready
```

返回 `"status":"ready"` 且三个依赖均为 `ok` 才算启动成功。日常重启通常只需要启动基础设施和 API；无需重复创建虚拟环境、安装依赖或执行迁移。

### 停止开发环境

在 API 终端按 `Ctrl+C`，然后停止基础设施：

```bash
docker compose -p zhiyi-dev \
  -f deploy/compose.infra.yml --env-file .env stop
```

该命令保留数据卷；不要在日常启动或停止时添加 `--volumes`。

### 认证与课程 API

执行迁移至当前 head（`0006_document_integrity`）后，通过 [OpenAPI 契约](contracts/openapi.json) 查看请求和响应字段。业务路径统一以 `/api/v1` 开头，认证与课程接口的 JSON 请求体上限为 32 KiB。

1. 在 `AUTH_ORIGINS` 中配置允许的完整来源，生产环境仅接受 HTTPS。写请求需携带允许的 Origin，缺失时校验 Referer。前端开发使用同源代理。
2. 向 `POST /auth/register` 或 `POST /auth/login` 提交邮箱和 12–128 个字符的密码。客户端需保留两个 HttpOnly Cookie。会话默认 7 天，使用 `SESSION_DAYS` 调整。
3. 调用 `GET /auth/session` 获取 CSRF 令牌。除注册、登录外，写操作都要发送 `X-CSRF-Token`。切换会话后重新获取，退出使用 `POST /auth/logout`。
4. `POST /courses` 需要随机 `Idempotency-Key`，同一操作重试时复用。使用 `GET /courses` 分页查询，课程默认仅使用课程资料。`generation_profile_id` 可省略或传 null，也可绑定本人未删除的 `chat` 模型配置；他人、`learning`、未知或已删除配置返回 404。`GET/POST /model-profiles`、`GET/PATCH/DELETE /model-profiles/{id}`、`POST /model-profiles/test` 与 `POST /model-profiles/{id}/test` 用于 BYOK 配置；密钥只写不回显，响应仅含不可逆指纹与能力状态。
5. `PATCH /courses/{course_id}` 和 `PATCH /courses/{course_id}/memory-settings` 传入最新 `version` 或带引号的 `If-Match`。版本冲突返回 409，需刷新课程。记忆开关已持久化，记忆采集与读取由后续任务实现。
6. 确认保留资料后，调用 `DELETE /courses/{course_id}?confirm=true` 并携带 `If-Match` 归档。查询时加 `include_archived=true` 可见归档课程，使用课程 PATCH 提交 `restore=true` 和最新版本恢复。

注册和登录共享进程内限流，多进程部署前需要统一限流。密码使用已锁定的 `argon2-cffi` 实现 Argon2id，避免自行实现密码哈希。邮箱使用 `email-validator` 进行语法和 IDNA 校验，替代手写正则，不执行 DNS 查询。

### 持久任务与 Worker（T03）

迁移 `0003_job_outbox` 新增 `job_tasks` 与只允许插入、不可更新/删除的 `outbox_events`。任务唯一键为 `(task_type, aggregate_id, idempotency_key)`；业务写入、任务和 Outbox 事件必须在调用方同一个 PostgreSQL 事务内提交。当前固定注册表包含 `noop` 测试 handler、T05 的 `cleanup_document` 幂等清理 handler 与 `ingest_document` 占位延迟 handler（校验 payload 后归还租约并延后 60 秒，保持 `PENDING` 且不消耗尝试次数；解析能力仍为 `NOT_RUN`），不含记忆或复习业务 handler。

```bash
# 仓库根目录启动独立 Worker（backend 需加入模块搜索路径；Ctrl+C 优雅停止）。
PYTHONPATH=backend .venv/Scripts/python.exe -m app.worker
# Linux/macOS 使用 .venv/bin/python；停止前不领取新任务，未开始的领取会让出并归还尝试次数。

# T03 单元测试（不访问基础设施）。
.venv/Scripts/python.exe -m pytest backend/tests/unit/test_job_retry.py backend/tests/unit/test_job_registry.py -q

# PostgreSQL 健康且已配置 ignored .env 后运行 T03 集成测试。
ZHIYI_INTEGRATION=1 .venv/Scripts/python.exe -m pytest \
  backend/tests/integration/test_outbox_atomicity.py \
  backend/tests/integration/test_job_leases.py \
  backend/tests/integration/test_job_fencing.py \
  backend/tests/integration/test_job_recovery.py \
  backend/tests/integration/test_job_migrations.py -q
```

Worker 通过短事务 `FOR UPDATE SKIP LOCKED` 领取，默认租约 60 秒、心跳 20 秒、最多 5 次尝试，退避为 `min(300, 2 ** (attempts - 1)) + random(0, 5)` 秒，均可在 `.env` 中用 `JOB_*`、`WORKER_POLL_SECONDS` 调整。`commit_if_owner` 在同一事务内条件消费 `(task_id, lease_token, attempts)` 并校验 Outbox generation；租约过期、被接管或任务取消后旧 Worker 无法提交业务结果。超过最大尝试次数的过期租约由恢复标记为 `DEAD_LETTER`（`LEASE_EXHAUSTED`）。任务 payload 在入队和模型校验处拒绝敏感键、动态 import/handler 字段和超限内容；固定注册表拒绝未注册 task type，不从 payload 导入代码。此步骤不改变公开 HTTP API 或 OpenAPI 契约。

### Embedding 与 BYOK 模型接入（T04）

迁移 `0004_model_profiles` 新增用户级 `model_profiles` 与分离的 `model_credentials`（密文与凭据不随普通查询加载）；课程通过复合外键绑定本人未删除的 `chat` 配置。密钥由 `MODEL_CREDENTIAL_MASTER_KEY` 派生 KEK，使用 AES-256-GCM 信封加密（每条凭据随机 DEK/nonce，AAD 绑定 owner/profile/purpose/key_version），接口响应、日志和错误不返回密钥。出站客户端只允许 HTTPS、解析并固定全部已校验 IP、拒绝重定向/私网/元数据/超限响应，并设置连接/读取/总超时与每用户并发/速率限制；开发私网端点仅在 `ALLOW_PRIVATE_MODEL_ENDPOINTS=true` 时开放。

保存配置状态为 `UNVERIFIED`，只有主动测试才调用已注入的 provider；测试连接只发送固定最小 prompt，不读取课程原文或遍历模型列表。删除或替换配置立即清除凭据并使旧版本失效；Worker 通过 `load_active_credential` 与 `verify_active_profile` 重新检查 owner、删除标记、`AVAILABLE` 状态和版本。适配器实现 SiliconFlow `BAAI/bge-m3` 1024 维校验与 L2 归一化、OpenAI-compatible 文本/结构化/SSE 流式解析（白名单 `temperature`/`max_tokens`/`top_p`，非法结构最多一次重试，截断为 `OUTPUT_TRUNCATED`）。模型桩与受控 HTTP 响应测试已通过；真实 SiliconFlow/OpenAI-compatible 调用与真实能力探测为 `NOT_RUN`。

```bash
# T04 测试（使用受控响应/模型桩，不访问真实模型）。
ZHIYI_INTEGRATION=1 .venv/Scripts/python.exe -m pytest \
  backend/tests/unit/test_credential_envelope.py \
  backend/tests/unit/test_egress_url.py \
  backend/tests/unit/test_egress_dns.py \
  backend/tests/unit/test_model_profile_rules.py \
  backend/tests/unit/test_model_provider_selection.py \
  backend/tests/contract/test_model_profiles_api.py \
  backend/tests/contract/test_embedding_adapter.py \
  backend/tests/contract/test_generation_adapter.py \
  backend/tests/contract/test_model_fakes.py \
  backend/tests/integration/test_model_profile_repository.py \
  backend/tests/integration/test_egress_transport.py \
  backend/tests/integration/test_model_profile_ownership.py \
  backend/tests/integration/test_model_profile_revocation.py -q

# 可选真实 Embedding 探测默认不执行；仅在用户明确授权密钥使用、次数和预算后加 --execute。
.venv/Scripts/python.exe scripts/probe_embedding.py
```

已验证（2026-12-25）：全量 `ZHIYI_INTEGRATION=1 .venv/Scripts/python.exe -m pytest -q` 为 `369 passed`；`scripts/check_contracts.py` 通过；`scripts/probe_embedding.py` 默认输出 `NOT_RUN`。真实模型能力、真实流式/结构化能力与预算消耗仍为 `NOT_RUN`；测试探测只声明文本连接成功，不推断流式或结构化能力。

### 文档上传、不可变原文与版本生命周期（T05）

迁移 `0005_documents` 新增 `documents`、`document_versions`、`document_version_events`，通过课程/文档复合外键与触发器约束 owner/course 一致、`current_version_id` 只能指向本文档 `ACTIVE` 版本，并用部分唯一索引保证同一文档最多一个未终结版本（`UPLOADING/QUEUED/PARSING/CHUNKING/EMBEDDING/INDEXING/READY`）。迁移 `0006_document_integrity` 为 `document_versions` 增加状态守卫触发器（阻止把仍被 `current_version_id` 引用的版本从 `ACTIVE` 直接改为其他状态），并为上传幂等记录增加 `attempt_token` 与待处理结果快照。文档版本状态机与上传校验位于纯领域模块，真实文件签名检查覆盖 PDF `%PDF-` 与加密标记、DOCX/PPTX ZIP 必需部件/加密/压缩炸弹以及 Markdown UTF-8/非空约束；上传以受限分块流式写入受控暂存目录并计算 SHA-256/字节数，临时文件在成功和失败路径均清理。

`POST /api/v1/courses/{course_id}/documents` 接收 multipart `files` 1–20 个与可选 `replace_document_id`，要求 `Idempotency-Key`，返回 202 与逐文件结果；单请求多文件是本地对 F05 初稿“单文件”与全局“单批最多 20 个”歧义的明确裁决（超 20 个返回 `TOO_MANY_FILES`）。原文件名只用于展示，对象键固定为 `users/{owner}/courses/{course}/documents/{document}/versions/{version}/source.{ext}`；MinIO 写入后核对大小与 SHA-256 元数据。非法文件、超限、加密、伪造格式均在任何对象/数据库写入前拒绝；对象写入或持久化失败时尽力删除已写对象并记录安全清理日志，删除失败或 DB 事务失败后的对象登记 `cleanup_document` 孤儿清理任务后返回 503。重复内容按同课程未删除文档的 SHA-256 与 parser/chunking/embedding profile 判定（忽略文件名和扩展名别名），同批次内相同内容也去重并指向首个计划，返回 `duplicate=true` 且不写对象/新任务；替换保留旧 ACTIVE 版本并递增 `version_no`/`publication_generation`（从 1 开始），存在未终结版本时返回 `VERSION_CONFLICT`。上传预留事务内提交 pending 幂等快照：处理中相同请求返回 `REPLAY_PENDING` 202 原结果快照，完成后返回原结果；同 key 不同请求返回 409 `IDEMPOTENCY_CONFLICT`；`PENDING` 快照超过 `IDEMPOTENCY_PENDING_TTL_SECONDS`（默认 300 秒）或旧版无快照记录可由同 key 同请求接管，旧尝试不能完成或释放新预留。

读取接口包括课程文档游标分页、文档详情（当前/最近版本）、版本历史分页、`POST /documents/{id}/retry` 幂等重试失败版本，以及 `GET /documents/{id}/content?version_id=` 返回短期 MinIO 预签名下载链接（`Cache-Control: no-store`、`attachment` 安全文件名、仅 ACTIVE/历史归档版本可用）。文档上下文接口仅接受 `ACTIVE/RETIRING/ARCHIVED` 版本，显式请求未发布版本返回 409 `DOCUMENT_NOT_ACTIVE`。`DELETE /documents/{id}?confirm=true` 需 `If-Match` 版本号，先软删除并撤销活动资格、清空当前版本指针、归档版本、取消待处理 ingestion 任务，再登记可重试清理任务；`cleanup_document` Worker handler 幂等删除对象并容忍对象已缺失，`ingest_document` 占位 handler 在归属校验通过后把任务归还租约并延后 60 秒（保持 `PENDING`、不消耗尝试次数），非法 payload 永久失败 `INGEST_PAYLOAD_INVALID`。真实文档解析、切分、Embedding、ES 索引与发布（F06 后续任务）仍为 `NOT_RUN`，上传成功的版本保持 `QUEUED`，不宣称可检索。`python-multipart==0.0.37` 仅用于 multipart 解析并已锁入 `requirements/base.txt`。

```bash
# T05 单元与契约测试（不访问基础设施）。
.venv/Scripts/python.exe -m pytest \
  backend/tests/unit/test_document_states.py \
  backend/tests/unit/test_file_signatures.py \
  backend/tests/unit/test_document_staging.py \
  backend/tests/contract/test_documents_api.py -q

# T05 集成测试（需要健康 PG/MinIO 与 ignored .env）。
ZHIYI_INTEGRATION=1 .venv/Scripts/python.exe -m pytest \
  backend/tests/integration/test_document_upload.py \
  backend/tests/integration/test_document_versions.py \
  backend/tests/integration/test_document_delete.py \
  backend/tests/integration/test_document_idempotency_pending.py \
  backend/tests/integration/test_document_ingest_defer.py -q
```

已验证（2026-12-25，review 修复，Linux `.venv/bin/python`）：全量 `ZHIYI_INTEGRATION=1 .venv/bin/python -m pytest -q` 为 `464 passed`；`scripts/check_contracts.py` 通过；T05 覆盖四格式/20 文件批量/21 文件拒绝、大小边界、MinIO 与 DB 失败补偿及孤儿清理 Worker、幂等重放/待处理快照/过期接管与冲突、同批与跨文件去重、替换单未终结约束、失败重试、删除软删/任务取消/清理重试、预签名固定版本下载、显式未发布版本拒绝、版本状态守卫触发器、`ingest_document` 占位延迟与非法 payload、跨用户与归档课程拒绝，且响应与 OpenAPI 不泄露对象键、失败明细或租约信息。解析库、真实课件解析、ES 索引与真实模型调用仍为 `NOT_RUN`。

### 测试与依赖锁定

```bash
# 单元与契约测试，不访问真实基础设施。
.venv/bin/python -m pytest -q
.venv/bin/python scripts/check_contracts.py

# 基础设施健康且迁移完成后，运行包含真实依赖的完整测试。
ZHIYI_INTEGRATION=1 .venv/bin/python -m pytest -q

# 依赖变更后更新带哈希的锁文件。
uv pip compile --python .venv/bin/python --universal --generate-hashes \
  requirements/base.in -o requirements/base.txt
```

当前 `/health/live` 不访问依赖；`/health/ready` 并行探测 PG/ES/MinIO，成功返回分项状态，任一失败返回安全 503。`/_test/*` 仅存在于 `APP_ENV=test`，不属于公开 API。测试默认跳过真实基础设施；仅在 Compose 已启动且开发环境 `.env` 完整时，设置 `ZHIYI_INTEGRATION=1` 运行集成测试。文档解析/记忆/复习等业务 handler、前端、完整部署、索引恢复与离线评测仍为 `NOT_RUN`。

后续明确区分两种运行方式：

| 模式 | 基础设施 | 前后端与 Worker | 目的 |
| --- | --- | --- | --- |
| 日常开发 | Docker 启动 PostgreSQL、ES、MinIO | 直接在开发环境运行 FastAPI、Worker、Vite，支持热更新和断点 | 修改代码无需重建容器 |
| 部署/完整验收 | Docker Compose | 项目 Dockerfile 构建的前后端与 Worker 镜像统一编排 | 验证完整可部署系统 |

计划分别提供基础设施 Compose 与完整部署 Compose，复用相同锁定基础设施镜像；部署时构建项目自身镜像，不拉取其他版本基础设施镜像。

后续任务按[团队实施计划](docs/superpowers/plans/2026-12-23-team-implementation-roadmap.md)推进，T05 已合并，review 修复在 `fix/f05-review-fixes` 分支通过测试待合并，下一步为 F06 文档解析、切分与索引发布。每个阶段按对应 Spec、测试和文档验收。

## 评测承诺

首个真实课程计划建立 80–120 道问答、20 组跨会话记忆场景和 20–30 张复习卡，具体输入与评分标准需经用户审核。至少比较 BM25、向量和混合召回，并报告：

- 证据 Recall@k、MRR、nDCG（适用时）。
- 回答正确性、完整性、引用有效性/支持率、超纲拒答与错误拒答。
- 记忆写入、纠正、遗忘、课程隔离和有/无记忆消融。
- 复习卡来源质量、FSRS 调度、幂等和失效处理。
- 智能界面 Schema、安全降级和端到端可用性。
- 延迟、token/费用、逐例错误和典型失败案例。

当前没有任何实测指标。未运行的项目将标为 `NOT_RUN`，不会用预设分数或演示效果替代评测。

## Git 开发规范

每个功能使用独立分支，不直接在 `main` 开发或提交：

```bash
git switch main
git switch -c feature/<short-name>
# 开发、测试并检查 diff 后提交到当前功能分支
git push -u origin feature/<short-name>
```

随后由开发者本人在 GitHub 创建 PR，经远程分支保护和检查后合并到 `main`。当前已配置 `origin` 和远程 `main`；T00–T05 均已在独立功能分支开发并合并。

本仓库提供 `.githooks/pre-push`，阻止直接推送 `main`。克隆后执行以下命令启用：

```bash
git config core.hooksPath .githooks
```

该 hook 是开发环境保护措施，不替代 GitHub 的 `main` 分支保护、PR 审查和必需状态检查。它也不能替代开发者遵守“功能提交只在功能分支”的规则。

## 隐私与安全边界

课程资料、对话和学习记忆默认属于个人数据。实现时所有访问都需后端用户/课程授权；上传文件和模型生成内容按不可信输入处理。Embedding 由部署方在启动时配置并校验，课程文本片段会发送到部署方配置的 Embedding 服务；用户只需配置自己的对话模型。

密钥、`.env`、个人对话、数据库/索引/对象存储数据不得提交 Git。私有课件默认不提交；本批资料已获用户确认可公开，已纳入版本化评测目录并记录来源与哈希。后续私人课程资料仍需单独授权，公开报告需脱敏并说明复现限制。界面中的“遗忘”只表示不再用于后续回答，不等于物理删除。

本仓库定位为实训/演示项目：解析在 Worker 进程内执行，备份恢复、监控告警、最小权限、物理删除和生产级安全隔离不作为演示验收项。

## 待提供与实施边界

- 用户已提供并确认本批课件可公开，副本位于 `evaluation/datasets/*/source-documents/v1/`，桌面原件保留，副本哈希已逐一核对。
- 资料分为三个独立集合：六份 PPTX 属于“软件测试”（第一门评测课程候选）；`课件(1).pdf` 按用户说明属于“软件项目管理”；两份 Markdown 属于“EasyV 工程架构笔记”。不得跨集合混用证据。
- 已实现首轮只读盘点，但 PDF 文本、图片/公式、表格和演讲者备注仍需成熟解析库核验；尚未生成或审核评测题，也没有任何真实课程评测分数。
- 学生真实提问与已有错题仍待补充；实现者根据真实课件设计评测集、必要证据和评分 Rubric，交用户审核后才锁定数据集。
- Embedding 使用 SiliconFlow `BAAI/bge-m3`、1024 维；`.env.example` 已提供无密钥的模型配置模板，实际密钥由用户在开发环境 `.env` 填写。T04 已实现适配器的响应校验与模型桩测试，真实模型连接仍为 `NOT_RUN`。
- 生成模型采用用户 BYOK，前端配置页填写兼容接口、模型名和密钥；后端加密保存且不回显，浏览器不直接调用模型。T04 已实现配置 API、加密存储、撤销检查与 OpenAI-compatible 适配器；真实接口能力为 `NOT_RUN`。
- 当前首期范围为个人私有课程、无教师端、无 OCR，支持 DOCX/PPTX/PDF/Markdown。
- 通用知识辅助默认关闭，开启后与课程引用回答明确分区；课程事实、复习卡仍只能来自课程资料。
- F00–F14 功能技术与文件级实施计划已于 2026-12-23 审核通过；T00–T05 已通过测试并合并，T05 review 修复在 `fix/f05-review-fixes` 分支通过测试（待 PR 合并），真实模型调用为 `NOT_RUN`。当前不提供文档解析/索引、检索、问答、记忆或复习功能。
