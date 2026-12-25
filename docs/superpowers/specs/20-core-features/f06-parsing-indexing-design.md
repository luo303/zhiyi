# F06 解析、切分、向量化与索引发布技术方案

- 状态：已批准待开发（2026-12-23）；尚未实现；2026-12-25 调整替换为无空窗发布、旧索引直接删除，解析暂按进程内执行
- 日期：2026-12-23
- 前置：F04/F05/F11
- 责任：文档 Worker、检索负责人

## 1. 目标与输入

将不可变 DOCX/PPTX/PDF/Markdown 原文转换为可重建的解析块、chunks 和 ES 索引，只有完整校验后才激活。真实软件测试 PPTX、软件项目管理 PDF 和 EasyV Markdown 分属不同课程，不得混合 fixture 或检索结果。

## 2. 处理阶段

```text
QUEUED
  → 下载/校验原文 → PARSING
  → 统一块与解析产物 → CHUNKING
  → PG chunks 固定清单 → EMBEDDING
  → 新索引映射/bulk/refresh 校验 → INDEXING
  → READY
  → 别名发布/DB 激活 → ACTIVE
```

任何阶段失败：版本 FAILED、任务按可恢复性重试、未发布索引不影响旧 ACTIVE。新问答只使用 DB 活动版本集合，不只看 ES 是否存在文档。

## 3. 解析器契约

```python
class DocumentParser(Protocol):
    def parse(self, source: Path, context: ParseContext) -> ParseResult: ...

class ParseResult(TypedDict):
    blocks: list[ParsedBlock]
    warnings: list[ParseWarning]
    parser_name: str
    parser_version: str
```

```text
ParsedBlock
  block_id, block_type, ordinal, text,
  heading_path: list[str],
  page_number | slide_number | paragraph_range | table_position,
  source_metadata: object,
  parser_name, parser_version
```

`block_id = SHA256(document_version_id + parser_profile + ordinal + normalized_text)[:32]`，数据库 UUID 关联该稳定字符串。`block_type ∈ heading/paragraph/list/table/code/speaker_note`，不将图形图片误标为文字。空块不进入 chunks；警告显式记录，不能静默丢页。

### 格式映射

| 格式 | 库 | 必须保留 | 限制 |
| --- | --- | --- | --- |
| PDF | PyMuPDF | 页码、文本块、阅读顺序、定位 | 无文本层/扫描件失败；不执行链接 |
| PPTX | python-pptx | 幻灯片号、标题、形状顺序、表格、备注 | 不读宏、不执行嵌入对象 |
| DOCX | python-docx | 标题层级、段落、列表、表格 | 不解析手工 XML、不执行嵌入对象 |
| Markdown | markdown-it-py | token 标题/段落/代码/表格、行号 | 不渲染原始 HTML 或执行链接 |

具体版本由 F00 依赖任务锁定。以真实课件验证标题、表格、伪代码、备注和定位，不能只验证普通英文段落。PPTX 先标题、再正文/表格，组内形状按坐标阅读顺序（自上而下、从左到右）排序；解析器无法可靠判断的多栏顺序记录 warning，交人工 fixture 校验，不宣称坐标永远等同视觉语义。图像、手写公式和 OCR 不在首期文本覆盖承诺内。

首版解析在 Worker 进程内执行，不单独做子进程/资源沙箱；保留解压大小、页数、对象数、文件大小和墙钟超时限制，解析失败按稳定错误码进入 `FAILED`，不得拖垮 Worker 或发布半成品。

## 4. 切分算法

1. 依据 heading_path 和段落边界聚合，不跨文档/章节拼接。
2. 目标 500 tokens、硬上限 800、相邻 chunk 重叠 80；tokenizer 与模型输入策略记录于 `chunking_profile`。
3. 表格/代码尽量整块，超限时保留表头/代码上下文并按固定规则切分。
4. 超长段落按句界再按 token 切分；短块仅在同章节合并。
5. 每个 chunk 保存原文、起止 block、页码/幻灯片范围、ordinal、内容哈希、token 数、规范化版本。

```text
chunk_stable_key = document_version_id + chunking_profile + first_block_id + ordinal
chunk_id = UUIDv5(namespace, chunk_stable_key)
content_hash = SHA256(normalized_chunk_text)
```

相同输入/配置产生相同 chunks；改变解析、切分或 Embedding 必须产生新 profile/版本索引，不污染旧结果。

## 5. 持久化与 Embedding 批次

`chunks` 表：`id, document_version_id, course_id, owner_id, stable_key UNIQUE, ordinal, text, content_hash, start_block_id, end_block_id, locator_json, token_count, embedding_status, embedding_profile`。PG 原文是引用校验事实源，ES 只是副本。

Embedding 按 content hash 分组，单批有 token/条数限制。每批结果持久化于 `embedding_batches(batch_id, embedding_profile, content_hashes, vectors_object_key?, status, response_model, dimensions, usage, timestamps)`；向量大结果可存 MinIO 受控产物，PG 保存引用与校验。重启后跳过已校验批次，不依赖进程缓存。

验证：返回数量、顺序、模型、1024 维、有限浮点数、L2 归一化结果；失败不进入下一状态。密钥只在 adapter 短暂使用。

## 6. ES 映射与写入

每文档版本独立索引：`zhiyi-v1-{course_uuid}-{version_uuid}-{profile_hash}`；课程别名 `course-{course_uuid}-active`。

```text
chunk_id/document_id/document_version_id/course_id/owner_id: keyword
ordinal/page_number/slide_number: integer
text/heading_path: text（heading_path 同时 keyword 子字段）
content_hash/parser_version/embedding_profile/chunking_profile: keyword
embedding: dense_vector(dims=1024, index=true, similarity=cosine)
source_metadata: object（只存白名单定位字段）
```

禁止 dynamic mapping 任意扩张；source_metadata 不保存密钥、外链请求头或任意对象。ES bulk 每行检查错误，refresh 后核对文档数、抽样 chunk_id/text/hash、profile、owner/course/version。失败索引保留为不可检索待清理对象，不切别名。

## 7. 发布与崩溃一致性

### 7.1 独立发布记录与代次

文档处理状态和索引发布状态分离。`index_publications` 保存：

```text
id, owner_id, course_id, document_id,
target_version_id, target_index_name, target_alias_set_hash,
generation, state NOT_CREATED/BUILDING/VERIFIED/PUBLISHING/PUBLISHED/FAILED,
job_task_id, last_error_code, created_at, updated_at
```

`documents.publication_generation` 每次新发布、替换、删除或归档递增；Worker 发布前、提交前均比较目标 generation。旧 Worker 即使恢复了网络，也不能覆盖新一代发布或删除决定。

### 7.2 读取闸门

每次检索先从 PG 读取 `owner_id + course_id + ACTIVE document_version_ids`，ES 再同时过滤这些条件和 embedding_profile。ES alias 只限定物理候选范围，不能单独授权版本可见性。

- ES 已出现、PG 未 ACTIVE：活动版本过滤排除，不暴露半成品。
- PG 已 ACTIVE、ES 未发布：正常发布不应出现；若出现，不能解释为资料不足，标一致性异常并暂停受影响文档。
- 发布失败：只暂停相关文档，其他健康版本继续服务。

### 7.3 新增文档

1. 索引完整校验后，PG 事务写版本 READY、发布记录 VERIFIED 和 outbox 任务。
2. 事务将发布记录置 PUBLISHING，检查 generation、课程未归档和文档未删除。
3. 原子 ES alias add；PG 短事务再次确认版本、代次和租约，设 ACTIVE/current、发布 PUBLISHED、任务完成。
4. alias 成功而 DB 失败时，重试先检查目标 alias 是否已存在，再重放 DB 激活；活动版本过滤保证未激活时不可见。无法收敛则暂停该文档。

### 7.4 替换文档

1. 解析/索引期间旧 ACTIVE 继续服务；新索引完整校验并记为 READY 后，旧版本仍保持 ACTIVE。
2. 将新索引加入课程 alias（可重入核对）；此时新索引会被 PG 活动版本过滤排除，旧版本仍可检索。
3. 一个 PG 短事务中同时：新版本 ACTIVE/current、旧版本 RETIRING、发布记录 PUBLISHED；递增发布代次。提交后旧版本不再满足活动过滤，新版本已经在 alias 中，因此无检索空窗。
4. 清理任务将旧索引从 alias 移除并直接删除，再将旧版本标记 ARCHIVED；历史引用继续读 PG chunk 和 MinIO 原文。受影响复习卡交 F10 标记 `SOURCE_SUPERSEDED`，只支持重新生成，不做迁移。
5. 崩溃修复比较 PG 目标 generation/alias_set_hash 与实际 alias；在收敛前暂停受影响文档问答，健康文档继续使用。数据库 fencing 不能撤回旧 Worker 已发出的 ES 请求，因此清理与对账仍需可重入。

### 7.5 删除与对账

删除先在 PG 事务撤销活动资格、递增 generation、创建清理 outbox；提交后清理任务将旧索引从 alias 移除并直接删除。旧发布者提交因代次不匹配失败；即使其 alias add 已发生，活动版本过滤仍排除，清理任务最终移除索引。

周期对账：PG ACTIVE/目标 alias ↔ ES 实际索引/alias ↔ chunk 清单/hash ↔ MinIO 原文。异常创建可重放修复任务，不随意删除仍被引用的原文。

## 8. 验收

- 四格式真实/合成 fixture 的块数、页码、标题、表格、代码、文本覆盖与稳定 chunk ID。
- PPT 形状/备注不乱序，PDF 项目管理资料不误入软件测试。
- 分批失败/Worker 重启可恢复，向量模型/维度错误拒绝发布。
- bulk 部分失败、refresh/alias/DB 崩溃路径有测试；失败版本不可检索。
- 新旧版本、删除、课程隔离、索引重建均符合活动版本边界；替换过程中不暂停该文档新问答、不出现检索空窗；旧索引直接删除且清理可重入。
