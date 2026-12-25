# 文档上传、解析与索引发布 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现个人课程四格式上传、可恢复解析/切分/Embedding/ES 索引，以及具备活动版本闸门和崩溃恢复的发布协议。

**Architecture:** MinIO 保存不可变原文，PG 保存文档版本、chunk 原文、任务、Outbox 和发布代次，ES 每文档版本独立物理索引。Worker 以稳定 ID/检查点重入；只有新索引完整校验并通过 PG 活动版本提交后才对检索可见。

**Tech Stack:** FastAPI、SQLAlchemy 2、Alembic、MinIO、Elasticsearch 8.15.3、PyMuPDF、python-pptx、python-docx、markdown-it-py、pytest、T04 模型协议。

**Spec:** `docs/superpowers/specs/20-core-features/f05-document-upload-design.md`、`docs/superpowers/specs/20-core-features/f06-parsing-indexing-design.md`、`docs/superpowers/specs/10-platform/f04-job-queue-design.md`、`docs/superpowers/specs/00-overview/data-model-design.md`。

## Global Constraints

- 只支持 DOCX/PPTX/PDF/Markdown；单文件 50 MiB、单批最多 20 个；无 OCR、分片上传或宏/嵌入对象执行。
- 上传流式 hash/临时文件，不能将 50 MiB 全放内存；对象 key 服务端生成，不使用原始文件名作为路径。
- 对象先写、DB 后提交；失败清理/登记孤儿，不将上传 202 等同于就绪。
- 同一文档最多一个未终结处理版本；替换构建期间旧 ACTIVE 继续服务；新索引先 add alias，再由 PG 短事务切新/旧 RETIRING，不暂停该文档新回答，之后移除并删除旧索引。
- `UPLOADING → QUEUED → PARSING → CHUNKING → EMBEDDING → INDEXING → READY → ACTIVE`；READY 不可直接作为可检索凭据。
- 稳定 `chunk_id = UUIDv5(namespace, document_version_id + chunking_profile + first_block_id + ordinal)`；PG chunk 原文是引用事实源。
- 初始切分 500/800/80 token 是待调默认值，不宣称最优；真实 tokenizer/profile 必须记录。
- ES `_id=chunk_id`，映射固定 1024 维 cosine，禁 dynamic 任意扩张；bulk 逐行错误检查、refresh 后清单/hash 校验。
- 每次检索只使用 PG 当前 `ACTIVE document_version_ids` + owner/course/embedding_profile；alias 不能独立授权。
- 发布/替换/删除都递增/检查 `publication_generation`；提交同时验证租约、attempts 和 generation。
- 旧 Worker 不得覆盖新发布或删除；旧索引从 alias 移除后直接删除，清理可重入且不影响其他课程/项目。
- 真实课件分属软件测试、软件项目管理、EasyV 三个集合，不得混用 fixture 或证据。

## Review Focus

- 看似合法扩展名的损坏/ZIP 炸弹/加密文档可能耗尽资源或丢页：真实签名、库解析和资源上限由 Task 1/2 测试固定。
- PPTX 形状、表格、备注和 PDF 多栏可能顺序错误：不能只测文本非空，由 Task 2 的真实/合成定位断言固定。
- 相同输入重试可能产生新 chunk 或重复 ES 文档：稳定 ID 与清单校验由 Task 3/4 测试固定。
- alias 已添加但 PG 激活失败可能提前暴露版本：PG 活动版本闸门由 Task 5/6 的崩溃测试固定。
- 删除与旧 Worker 发布并发可能恢复已删除资料：generation fencing 由 Task 6 测试固定。

---

## 文件结构

```text
backend/app/domain/documents.py              # 文档状态机和校验规则
backend/app/domain/ingestion/{blocks,chunking}.py
backend/app/adapters/storage/objects.py       # 流式临时文件、不可变对象、hash
backend/app/adapters/parsers/{base,pdf,pptx,docx,markdown}.py
backend/app/adapters/search/{indices,publications}.py
backend/app/repositories/{documents,chunks,ingestion}.py
backend/app/services/{documents,ingestion}.py
backend/app/worker/handlers/{ingest_document,cleanup_document,reconcile_indices}.py
backend/app/api/v1/documents.py
backend/tests/fixtures/{documents,courseware}/
scripts/{verify_courseware,probe_courseware}.py
```

### Task 1: F05 上传、不可变原文与版本生命周期

**Files:**
- Create: `backend/app/domain/documents.py`、`backend/app/schemas/documents.py`
- Create: `backend/app/adapters/storage/objects.py`、`backend/app/repositories/documents.py`
- Create: `backend/app/services/documents.py`、`backend/app/api/v1/documents.py`
- Create: `backend/app/worker/handlers/cleanup_document.py`
- Create: `migrations/versions/0005_documents.py`
- Create: `backend/tests/unit/{test_document_states,test_file_signatures}.py`
- Create: `backend/tests/integration/{test_document_upload,test_document_versions,test_document_delete}.py`
- Create: `backend/tests/contract/test_documents_api.py`
- Modify: `contracts/openapi.json`、`README.md`

**Interfaces:**
- Consumes: T02/T03/T04 的课程权限、幂等、Outbox、MinIO adapter。
- Produces: `DocumentService.upload(owner: AuthenticatedUser, course_id: UUID, upload: UploadFile, replace_document_id: UUID | None, idempotency_key: str) -> DocumentUploadResult`；`get_document_context(user_id: UUID, document_id: UUID, version_id: UUID | None = None) -> DocumentContext`；`DocumentVersionState`；`retry_document(...)`；`delete_document(...)`。

- [ ] **Step 1: 写上传签名、大小与状态机失败测试**

合成合法四格式最小文件与伪造扩展/MIME、空文件、非 UTF8 Markdown、坏 ZIP、缺 Office 必要部件、超限文件、单批 21 个。合法状态转换和非法跳态（QUEUED→ACTIVE、FAILED→ACTIVE）分别断言。测试流式 reader 使用有界 chunk，临时目录和文件描述符在异常后清理。先运行红测。

- [ ] **Step 2: 实现上传校验、流式存储和文档迁移**

按规格创建 documents/document_versions/document_version_events，含 `publication_generation` 和 owner/course 复合约束。流式 SHA-256、字节数和真实签名检查后写 `users/{owner}/courses/{course}/documents/{document}/versions/{version}/source{safe_extension}`。MinIO 完整写入核对大小/checksum，DB 事务创建 QUEUED 版本、ingestion task、Outbox 和事件。

- [ ] **Step 3: 写对象/DB 失败、重复上传和替换失败测试**

故障注入 MinIO 成功/PG 提交失败，断言不返回成功且创建受控孤儿清理；MinIO 失败时无 QUEUED 版本/任务。相同 Idempotency-Key/内容返回原文档任务，不同内容 409；同课程同 hash 不默认付费重处理。并发替换只有 version_no 递增的一行未终结版本，旧 ACTIVE 保留；原始文件名不改变 object key。

- [ ] **Step 4: 实现版本、重试、读取和删除入口**

实现文档分页/详情/版本/固定版本原文短期 URL；所有路径再验证 owner/course/version。失败重试复用稳定幂等键和已完成检查点。删除先 PG 撤销活动资格、递增 generation、创建清理 Outbox，再异步移除索引/对象；历史引用按保留策略显示原文不可用。完成上传契约，不提前实现 parser。

- [ ] **Step 5: 运行上传集成测试并提交**

运行 `.venv/bin/python -m pytest backend/tests/unit/test_document_states.py backend/tests/unit/test_file_signatures.py backend/tests/integration/test_document_upload.py backend/tests/integration/test_document_versions.py backend/tests/integration/test_document_delete.py backend/tests/contract/test_documents_api.py -q`，预期全绿。生成 OpenAPI 并检查响应不含内部 object key、Worker hostname 或 lease token。

```bash
git add backend migrations contracts README.md
git commit -m "feat: persist immutable course document uploads"
```

### Task 2: F06 四格式解析与确定性切分

**Files:**
- Create: `backend/app/domain/ingestion/{blocks,chunking}.py`
- Create: `backend/app/adapters/parsers/{base,pdf,pptx,docx,markdown}.py`
- Create: `backend/tests/fixtures/documents/{valid,invalid}/`
- Create: `backend/tests/unit/{test_pdf_parser,test_pptx_parser,test_docx_parser,test_markdown_parser,test_chunking}.py`
- Create: `scripts/probe_courseware.py`
- Modify: `pyproject.toml`、`requirements/`、`docs/superpowers/specs/20-core-features/f06-parsing-indexing-design.md`

**Interfaces:**
- Consumes: Task 1 固定版本临时原文、T04 profile 概念。
- Produces: `DocumentParser.parse(source: Path, context: ParseContext) -> ParseResult`；`ParsedBlock(block_id,block_type,ordinal,text,heading_path,locator,source_metadata,parser_name,parser_version)`；`chunk_blocks(blocks: Sequence[ParsedBlock], profile: ChunkingProfile) -> list[ChunkDraft]`；`CHUNK_NAMESPACE: UUID`；稳定 `block_id/chunk_id/content_hash`。

- [ ] **Step 1: 为四种格式建立合成 fixture 和失败断言**

用锁定库生成小 DOCX/PPTX/PDF，Markdown 手写 fixture；覆盖中文标题、段落、列表、表格、代码、跨页/跨 slide、备注、空块、不可见图像和 Unicode。每个 fixture 有人工核对的块/定位/文本样本 JSON，不用 parser 自己生成预期再自证。损坏、加密、无文本层 PDF、压缩炸弹/页数/对象数超限必须明确失败。运行红测。

- [ ] **Step 2: 实现四个成熟库适配器**

PDF PyMuPDF 保留页/坐标/阅读顺序；PPTX python-pptx 按标题、形状和表格，组内坐标自上而下、从左到右，保留备注；DOCX python-docx 保留标题/段落/列表/表格；Markdown markdown-it-py token 保留标题/段落/代码/表格与行号，不渲染原始 HTML。禁止手工 Office XML、执行宏/远程资源。不可可靠判定的多栏顺序记录 warning，不宣称坐标等于视觉语义。

- [ ] **Step 3: 写切分确定性失败测试**

固定输入两次产生逐字段相同 chunks；目标 500、硬上限 800、重叠 80，同章节合并、不跨文档/章节；长段落句界/token 切分；表格/代码保持上下文；CJK、emoji、重叠边界和超长不可分块都有明确结果。断言 `block_id = SHA256(document_version_id + parser_profile + ordinal + normalized_text)[:32]` 和规定 UUIDv5 chunk ID；profile 变化生成新清单而不改旧 chunk。

- [ ] **Step 4: 实现纯切分算法与 tokenizer 记录**

选择经验证的轻量 tokenizer，锁定模型/版本并保存于 `chunking_profile`；切分不依赖网络或生成模型。保存原文、起止 block、locator、ordinal、hash、token_count 和 normalization version；空块不进入 chunks。

- [ ] **Step 5: 运行真实课件只读探测与全部解析测试**

先运行 `.venv/bin/python -m pytest backend/tests/unit/test_pdf_parser.py backend/tests/unit/test_pptx_parser.py backend/tests/unit/test_docx_parser.py backend/tests/unit/test_markdown_parser.py backend/tests/unit/test_chunking.py -q`，预期全绿。再执行 `.venv/bin/python scripts/probe_courseware.py --dataset software-testing --dataset software-project-management --dataset easyv-engineering` 只读已授权项目副本，验证六份 PPTX、独立 PDF、两份 Markdown 的页数/文本层/定位样本；结果记录警告和 `NOT_RUN` 图像/OCR 覆盖，不改原始文件、不生成评测金标准。若发现库行为改变设计，先更新 F06 Spec。

- [ ] **Step 6: 提交**

```bash
git add backend pyproject.toml requirements scripts docs/superpowers/specs/20-core-features/f06-parsing-indexing-design.md
git commit -m "feat: parse and chunk supported course documents"
```

### Task 3: 可恢复 Embedding 批次与 PG chunk 清单

**Files:**
- Create: `backend/app/repositories/{chunks,ingestion}.py`、`backend/app/services/ingestion.py`
- Create: `backend/app/worker/handlers/ingest_document.py`
- Create: `migrations/versions/0006_chunks_embedding_publications.py`
- Create: `backend/tests/integration/{test_chunk_persistence,test_embedding_checkpoints,test_ingestion_recovery}.py`
- Modify: `backend/app/worker/registry.py`

**Interfaces:**
- Consumes: Task 1 文档状态/任务、Task 2 parser/chunker、T04 EmbeddingProvider。
- Produces: `IngestionService.run(claim: ClaimedTask) -> None`；`persist_chunk_manifest(tx, version_id, chunks) -> ChunkManifest`；`resume_embedding_batches(version_id, profile) -> list[EmbeddingCheckpoint]`；`ChunkManifest(chunk_ids,manifest_hash,token_count)`。

- [ ] **Step 1: 写 chunk 清单和 Embedding 检查点失败测试**

重复持久化同版本/profile 不产生重复 chunks；不同 profile 不错位复用。固定 fake Embedding 记录调用：第一批成功、第二批失败、Worker 重启后只重试未完成批；已完成批 hash/向量对象校验不符时拒绝复用。向量模型/维度/NaN/条数错误直接阻止 INDEXING。先运行红测。

- [ ] **Step 2: 实现 chunks、embedding_batches、index_publications 迁移和检查点**

按 F06 字段保存 PG chunk 原文、稳定 key、hash、定位、profile；批次保存内容 hashes、向量对象引用、response model/dimensions/usage/status。`index_publications` 独立状态 `NOT_CREATED/BUILDING/VERIFIED/PUBLISHING/PUBLISHED/FAILED`，唯一 `(document_id,generation)`。向量产物放受控 MinIO key，PG 保存引用和校验，不把密钥写入任务。

- [ ] **Step 3: 写阶段崩溃和租约失效恢复测试**

在 PARSING/CHUNKING/EMBEDDING 各检查点中断，重新执行必须沿用稳定 ID；A 租约过期、B 接管后 A 不得推进版本或提交新批。永久解析失败标 FAILED 且无发布；可重试模型/网络错误按 F04 退避；删除/替换 generation 后旧任务 CANCELLED/失败而不写新结果。

- [ ] **Step 4: 实现可重入 ingestion handler**

每个阶段在 PG 短事务校验状态/租约/generation，再执行有界外部工作；每批后检查所有权。解析产物按 `document_version_id+parser_profile+content_hash` 幂等；临时文件最终清理。只有全部 chunks/Embedding 校验通过才允许进入 INDEXING，本任务不切 alias。

- [ ] **Step 5: 运行恢复测试并提交**

运行 `.venv/bin/python -m pytest backend/tests/integration/test_chunk_persistence.py backend/tests/integration/test_embedding_checkpoints.py backend/tests/integration/test_ingestion_recovery.py -q`，预期全绿，并确认 fake provider 的重复调用仅发生于必要外部重试。

```bash
git add backend migrations
git commit -m "feat: checkpoint resumable document ingestion"
```

### Task 4: ES 索引构建与完整校验

**Files:**
- Create: `backend/app/adapters/search/indices.py`
- Create: `backend/app/repositories/search_index.py`
- Create: `backend/tests/integration/{test_es_index_mapping,test_es_bulk_failures,test_index_verification}.py`
- Modify: `backend/app/services/ingestion.py`

**Interfaces:**
- Consumes: Task 3 完整 chunks/Embedding checkpoint；T01 实测 ES 客户端。
- Produces: `build_index_name(course_id: UUID, version_id: UUID, profile_hash: str) -> str`；`index_chunks(version_id: UUID, target_index: str, claim: ClaimedTask) -> IndexVerification`；`IndexVerification(index_name,chunk_count,manifest_hash,embedding_profile)`。

- [ ] **Step 1: 写 ES 映射与 bulk 失败测试**

在知忆测试索引验证固定 keyword/text/integer/object 映射、`dense_vector(dims=1024,index=true,similarity=cosine)` 和禁 dynamic 任意扩张。bulk 一条非法记录、部分 429/5xx、错误 owner/profile、重复 `_id`、refresh 前崩溃均不可进入 VERIFIED。重复执行最终 chunk 数不增加。

- [ ] **Step 2: 实现有界 bulk 写入和逐行错误处理**

索引名 `zhiyi-v1-{course_uuid}-{version_uuid}-{profile_hash}`，`_id=chunk_id`。仅写白名单定位字段，不写密钥/外链请求头/任意 metadata。每批后核对 item status；临时失败重试通过相同 `_id` 覆盖，永久映射错误失败并保留不可检索待清理索引。

- [ ] **Step 3: 写 refresh 后清单校验失败测试**

篡改一条 text/hash/owner/course/version/profile、少/多一条 chunk、Embedding profile 不一致、物理索引已有额外文档，均拒绝校验。通过时 PG 事务将版本置 READY、发布 VERIFIED 并写发布 Outbox；校验失败仍 INDEXING/FAILED，不能 READY/ACTIVE。

- [ ] **Step 4: 实现校验与 READY 提交并运行测试**

refresh 后比较 PG manifest 与 ES 全量 ID/hash 清单（大数据量分批 scroll/search_after，限制单页），抽样 text/定位/profile；完整校验前不发布。运行 `.venv/bin/python -m pytest backend/tests/integration/test_es_index_mapping.py backend/tests/integration/test_es_bulk_failures.py backend/tests/integration/test_index_verification.py -q`，预期全绿。

- [ ] **Step 5: 提交**

```bash
git add backend
git commit -m "feat: verify complete Elasticsearch document indexes"
```

### Task 5: 新增/替换发布与 PG 活动版本读取闸门

**Files:**
- Create: `backend/app/adapters/search/publications.py`
- Create: `backend/app/services/{index_publications,active_versions}.py`
- Create: `backend/app/worker/handlers/publish_index.py`
- Create: `backend/tests/integration/{test_index_activation,test_replacement_publication,test_active_version_gate}.py`
- Modify: `backend/app/worker/registry.py`

**Interfaces:**
- Consumes: Task 3/4 发布记录、READY 索引、T03/T04 fencing。
- Produces: `load_active_version_ids(tx: Session, owner_id: UUID, course_id: UUID) -> list[UUID]`；`publish_verified_index(claim: ClaimedTask, publication_id: UUID) -> None`；`build_course_filter(context: CourseContext, active_version_ids: list[UUID], embedding_profile: str) -> dict`；发布代次和 alias_set_hash。

- [ ] **Step 1: 写新增发布崩溃窗口失败测试**

分别在 READY→PUBLISHING、alias add 成功/PG ACTIVE 失败、PG commit 后 Worker 返回前中断。重放先检查目标 alias，再条件激活；任何中间状态用 `build_course_filter` 查询均不能返回未 ACTIVE chunk。重复 alias/DB 操作最终只有一条发布记录/活动版本，不影响其他健康文档。

- [ ] **Step 2: 实现新增发布和读取闸门**

PG 校验 READY/VERIFIED/generation/课程未归档/文档未删除后 PUBLISHING；原子 alias add；提交前同时验证租约、attempts、generation，再设 ACTIVE/current/PUBLISHED。每次检索从 PG 批量读取活动 IDs；PG ACTIVE 但 ES 缺失返回发布/一致性异常，不能解释为资料不足。

- [ ] **Step 3: 写替换发布与代次竞态失败测试**

新索引构建中旧 ACTIVE 可检索；新索引 add alias 后、PG 切换前，PG 活动过滤仍排除新版本；PG 切换后旧 RETIRING、新 ACTIVE，无检索空窗、不暂停该文档新回答。随后旧索引从 alias 移除并删除。崩溃后按目标 alias_set_hash/generation 收敛；旧 Worker 在替换后恢复不得重新激活旧版本或覆盖新 current。历史引用仍固定旧 document_version_id；旧卡交 F10 标 `SOURCE_SUPERSEDED`。

- [ ] **Step 4: 实现替换协议并运行测试**

旧版本保持 ACTIVE，递增 generation 并记录目标；新索引完整校验后 add alias；PG 短事务设新 ACTIVE/current、旧 RETIRING、发布 PUBLISHED；清理任务 remove 旧 alias、直接删除旧索引、旧版本 ARCHIVED。无法收敛只暂停相关文档并登记修复。运行 `.venv/bin/python -m pytest backend/tests/integration/test_index_activation.py backend/tests/integration/test_replacement_publication.py backend/tests/integration/test_active_version_gate.py -q`，预期全绿。

- [ ] **Step 5: 提交**

```bash
git add backend
git commit -m "feat: publish gated document index versions"
```

### Task 6: 删除、对账与四格式端到端入库验收

**Files:**
- Create: `backend/app/worker/handlers/reconcile_indices.py`
- Create: `backend/app/services/index_reconciliation.py`
- Create: `scripts/{verify_courseware,reconcile_indices}.py`
- Create: `backend/tests/integration/{test_delete_publish_race,test_index_reconciliation,test_ingestion_end_to_end}.py`
- Modify: `README.md`、`AGENTS.md`、`docs/superpowers/specs/20-core-features/f05-document-upload-design.md`

**Interfaces:**
- Consumes: Task 1 删除 Outbox、Task 3–5 索引/发布/活动版本。
- Produces: `reconcile_course(owner_id: UUID, course_id: UUID, repair: bool = False) -> ReconciliationReport`；`cleanup_deleted_document(claim: ClaimedTask) -> None`；真实格式/故障验收结果。

- [ ] **Step 1: 写删除与旧发布者竞态失败测试**

删除事务提交后，旧 Worker 即使 alias add 已发生或网络恢复也不能 ACTIVE；活动版本过滤立即排除。清理重试对不存在的 alias/index/object 视为成功，不删除仍被历史引用保留的对象。归档课程同样阻止新发布。先运行红测。

- [ ] **Step 2: 实现删除清理和选择性对账**

对账比较 PG ACTIVE/目标 alias、ES 实际 index/alias、chunk manifest/hash 和 MinIO 原文；只报告/修复当前 owner/course，发现缺失创建可重放 Outbox 修复任务。不得将 PG 之外额外索引当作可见，也不得随意删除仍被引用原文。

- [ ] **Step 3: 写并运行四格式端到端与故障矩阵**

真实 API 上传 + 开发环境 Worker + 测试 Embedding/ES/MinIO 分别完成 DOCX/PPTX/PDF/Markdown：QUEUED→…→ACTIVE，文本/定位/清单符合 fixture。覆盖重复上传、Worker 中断、批失败、bulk 部分失败、alias/DB 崩溃、无空窗替换、旧索引删除、删除和跨课程隔离；每个失败版本不可检索。再对软件测试 PPTX、项目管理 PDF、EasyV Markdown 使用各自独立课程，断言无跨集合 chunk/alias/filter；真实 Embedding 若未批准，使用测试向量并明确质量指标 `NOT_RUN`。

- [ ] **Step 4: 运行阶段完整验证并更新文档**

运行 `.venv/bin/python -m pytest backend/tests/integration/test_delete_publish_race.py backend/tests/integration/test_index_reconciliation.py backend/tests/integration/test_ingestion_end_to_end.py -q` 与全部后端测试，预期全绿。记录真实命令、格式覆盖、图像/OCR 限制和未运行真实模型；更新 G1 验收证据，不能以页面状态或单份 PPTX 演示代替完整测试。

- [ ] **Step 5: 提交**

```bash
git add backend scripts README.md AGENTS.md docs/superpowers/specs/20-core-features/f05-document-upload-design.md
git commit -m "feat: reconcile document publication and cleanup"
```
