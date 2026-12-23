# 知忆系统总体设计

- 状态：设计草案，待用户确认；当前只编写规格，不开发功能
- 日期：2026-12-23
- 文档范围：总体架构、基础设施、文档入库、检索问答、数据与接口
- 配套规格：[长期记忆、复习与智能界面](2026-12-23-learning-experience-design.md)、[评测设计](2026-12-23-evaluation-design.md)

## 1. 项目意图

知忆面向高校学生，以用户上传的课程资料为事实边界，提供可核验出处的课程问答，并将跨会话的学习行为沉淀为可管理的长期学习记忆，进一步生成有依据的复习内容。

需要解决的四个问题：

1. PPT/PDF、教学大纲、实验指导书、习题和笔记之间检索效率低。
2. 通用大模型容易脱离课程资料产生幻觉或超纲回答。
3. 回答缺少可以回到原文验证的来源。
4. 会话结束后学习疑问、薄弱点和偏好无法形成持续可用的学习资产。

成功标准是：文档完整入库后能够找到正确证据；有资料时回答正确且引用有效，没有资料时明确说明；跨会话记忆可以改善个性化且支持纠错和遗忘；复习任务有来源且调度正确；上述结论均由可复现评测支持。

## 2. 范围与边界

### 2.1 首期功能

- 学生注册、登录和个人数据隔离；课程由学生创建并仅归本人使用。
- 多课程管理，每个课程可上传多个文档。
- PDF、Markdown、TXT、PPTX、DOCX 的异步解析、切分、索引与状态追踪。
- ES 关键词和向量混合召回，融合排序和引用证据选择。
- 多轮问答、逐段回答、来源定位、证据不足拒答。
- 跨会话学习记忆、复习卡和调度。
- 服务端驱动的有限智能界面。
- 离线评测、失败分析、基线与消融实验。

### 2.2 非目标

- 教师后台、课程共享、组织权限、多人协作、公开社区。
- 通用联网搜索和课程外自由问答。
- 任意工具调用、开放 Agent、自动生成可执行前端代码。
- 首期不承诺扫描 PDF OCR、手写公式识别、图像内容理解、音频转写。
- 不用离线分数直接证明学生成绩提升；学习效果需要另行用户实验。
- 不为当前规模引入微服务、Kafka、Redis、工作流平台或向量数据库。

### 2.3 反目标

- 索引未完成却显示文档“可用”。内部版本状态只有完整发布后为 `ACTIVE`，界面统一称“就绪”。
- 引用存在但不能回到对应文档版本与位置。
- 将模型推断的学习情况当作永久事实。
- 把 A 课程的内容、对话或记忆用于 B 课程回答。
- 只演示成功样例，没有固定数据、基线和失败报告。
- 更换 Embedding 后在同一索引中混用不同维度和模型向量。

## 3. 方案选择

| 方案 | 收益 | 代价 | 决定 |
| --- | --- | --- | --- |
| 模块化 FastAPI 单体 + 独立 Worker + PostgreSQL 任务队列 | 一套业务接口，异步解析可重试，部署与事务边界简单，任务有持久化记录 | 需要自己实现租约和恢复，不适合超大规模吞吐 | **采用** |
| 微服务 + 消息队列 | 服务独立扩缩容和部署 | 首期联调、数据一致性、监控和部署成本过高 | 不采用 |
| Agent/RAG 框架串联 | 原型快，现成抽象较多 | 引用、记忆和评测细节容易不透明，升级耦合 | 不作为核心依赖；可在局部验证后选用小型库 |

总体思路是：工作流由代码编排，模型只承担改写、受约束生成和候选提取等局部任务；检索、权限、记忆状态、复习调度和评测由确定性代码负责。

## 4. 总体架构

```text
React + TypeScript 浏览器端
  课程 / 文档 / 流式问答 / 引用原文 / 记忆 / 复习 / 组件注册表
                         │ HTTP + SSE
                         ▼
FastAPI 模块化单体（无进程内持久任务）
  identity → courses → documents → search → chat → learning → evaluation
                         │
        ┌────────────────┼────────────────────┐
        ▼                ▼                    ▼
 PostgreSQL 16        Elasticsearch 8.15.3       MinIO
 业务事实源、任务      BM25 + 向量 + RRF          原始文件、必要解析产物
 记忆、复习、评测
        ▲                ▲
        └────── 独立 Python Worker ────────────┘
          租约取任务 → 校验 → 解析 → 切分 → Embedding → 索引
```

- PostgreSQL 是业务事实源；ES 是可重建的派生索引；MinIO 对象与数据库状态必须可核对。
- API 与 Worker 使用同一领域代码和不同启动入口；API 进程不依靠后台线程保证文档最终完成。
- 前端不直接访问 PostgreSQL、ES 或 MinIO，原文通过受权限保护的短期预签名 URL 或后端下载接口获取。
- 单一用户默认也只能访问自己的课程；所有查询和对象键都带所有者/课程边界。

### 4.1 拟定代码边界

以下是目录职责，不是本阶段要创建的功能代码：

```text
backend/
  app/
    api/             # 路由、请求/响应 Schema、错误映射
    core/            # 配置、日志、时钟、数据库会话
    domain/          # 状态机、检索/记忆/调度领域规则
    services/        # 用例编排和事务边界
    adapters/        # DB、ES、MinIO、生成模型、Embedding
    worker/          # 任务租约、处理器、重试与恢复
  tests/
frontend/
  src/
    components/      # 固定 UI 组件
    blocks/          # 智能界面块注册表和运行时校验
    features/        # 课程、问答、记忆、复习
  tests/
evaluation/
  README.md          # 评测协议入口
  datasets/          # 经授权、脱敏、版本化的评测数据
  reports/           # 可公开的摘要和最终报告，不提交密钥或原始隐私数据
migrations/
deploy/
```

领域层不依赖 FastAPI、ORM 或具体模型 SDK；适配器在边界转换异常，事务由服务层控制。

## 5. 技术栈与现有镜像

已在本机 Docker 29.6.1 / Compose v5.3.0 环境确认以下镜像存在。使用精确标签，并将本机镜像 ID 记录为环境绑定（`@sha256:` 后为 image ID；不是 registry digest，不能用于远程拉取）。设置 `pull_policy: never`，不隐式替换版本。

| 组件 | 本机镜像 | 本机 image ID（前 12 位） | 用途 |
| --- | --- | --- | --- |
| 检索 | `mindos-elasticsearch:8.15.3` | `5a12cc41a06f` | 文本、向量、课程过滤、融合排序 |
| 数据库 | `pgvector/pgvector:pg16` | `0dd3149a06e4` | PostgreSQL 16 业务数据与任务队列 |
| 对象存储 | `pgsty/minio:RELEASE.2026-08-04T00-00-00Z` | `b6bfe7239bfc` | 原始文件与必要解析产物 |
| 检索调试（可选 profile） | `docker.elastic.co/kibana/kibana:8.15.3` | 索引检查和召回调试 |

- `mindos-elasticsearch` 是定制镜像，入口为 `eswrapper`，不能假设官方默认认证/启动行为；基础设施任务需实测版本、认证、单节点、`dense_vector` 和 RRF API。
- PostgreSQL 镜像虽带 pgvector，首期不在 PG 和 ES 中各维护一套向量索引，避免双套召回语义。
- 现有 `mindos-*` 容器分别占用 9200、5432、9000、9001 主机端口。知忆使用独立 `zhiyi-*` 容器、网络、卷、数据库账号和 Bucket，默认主机端口采用 19200、15432、19000、19001；最终端口可经环境变量配置。
- 不复用现有容器的数据卷，不停止或修改已有服务。生产暴露端口、HTTPS 和认证属于部署增强。
- 应用运行环境建议 Python 3.12 + FastAPI + SQLAlchemy 2 + Alembic + Pydantic 2 + pytest；前端 React + TypeScript + Vite。具体小版本在实施计划阶段根据本机可用安装源锁定。
- 不额外引入队列、OCR、Reranker 或模型推理镜像。

### 5.1 开发与部署运行边界

| 组件 | 本地开发 | 部署/完整验收 |
| --- | --- | --- |
| PostgreSQL / ES / MinIO / 可选 Kibana | Docker Compose 启动本机既有镜像 | Docker Compose 启动相同锁定镜像 |
| FastAPI | 本机 Python 虚拟环境运行，启用热重载，可断点调试 | 由项目后端 Dockerfile 构建镜像并运行 |
| Python Worker | 本机独立进程，代码修改后可快速重启 | 与后端共享应用镜像、使用独立 Worker 命令 |
| React | 本机 Vite Dev Server，热更新 | 前端构建为静态产物，由项目镜像中的 Web 服务器托管 |
| 配置 | `.env` 指向宿主机映射的独立基础设施端口 | Compose 内部服务名与端口，密钥经部署环境注入 |

- `deploy/compose.infra.yml`（拟定）只管理基础设施，供日常开发使用；`compose.yaml`（拟定）负责完整部署。两份配置复用同一基础设施定义/环境约束，避免版本漂移。
- 开发时后端和 Worker 连接 `localhost` 的映射端口，容器内服务连接 Compose 网络服务名；配置通过环境变量区分，不改业务代码。
- 本机 Python/Node 版本与依赖锁定文件一致；不为了热更新牺牲 Worker 的独立进程与任务持久性。
- 部署时使用项目自己的 Dockerfile 构建前后端镜像；这不属于“重新拉取其他版本基础设施镜像”。完整上线/验收前用部署模式再跑一遍关键链路。
- 基础设施容器由 Compose 显式创建/启动；日常停止知忆容器只针对 `zhiyi-*` 项目资源，不操作其他项目。

## 6. 文档入库链路

### 6.1 状态与流程

```text
浏览器选择课程与文件
  → API 校验类型、扩展名、大小、课程所有权
  → 原始字节计算 SHA-256；同一课程同文件可提示复用
  → MinIO 保存不可变原始对象 + PostgreSQL 创建文档/版本/任务
  → Worker 领取任务，续租并记录阶段
  → 下载临时副本，按真实文件特征再次校验
  → 按格式解析为统一块
  → 结构化切分、生成 chunk 稳定 ID
  → 可恢复的 Embedding 批处理
  → 构建新 ES 索引并批量写入
  → ES 刷新后核对 chunk 数与文档版本映射
  → 原子切课程活动索引别名；旧版本停止参与检索
  → 文档 ACTIVE（对外显示“就绪”）
```

`Document` 表示学生看到的一个资料条目，`DocumentVersion` 表示每次不可变上传及对应解析结果。一个课程具有活动索引别名，文档更新通过新版本完成，不在原切片上就地修改。

文档显示状态：`UPLOADING → QUEUED → PARSING → CHUNKING → EMBEDDING → INDEXING → READY → ACTIVE`；旧版本进入 `RETIRING → ARCHIVED`，失败进入 `FAILED`。文档条目对外展示当前激活版本的 `ACTIVE` 为“就绪”，没有激活版本时展示最近版本的阶段/失败。任务另有 `PENDING / LEASED / RETRY_WAIT / SUCCEEDED / FAILED / DEAD_LETTER`，避免把文档业务状态与执行租约混为一谈。

- 初次实现接受 API 完整上传并计算哈希，文件上限建议 50 MiB、单批最多 20 个；最终常量在文档 Spec 中配置化。分片上传非首期。
- 数据库事务先提交版本与任务，再对 MinIO 做完整写入的情况可能产生孤儿对象，因此具体实现采用“对象先写入、事务后提交、定期核对孤儿”的顺序，并在状态未提交前不发布检索入口。API 失败返回明确状态，不假装入库成功。
- Worker 临时文件限制在受控目录，清理无论成功失败都执行；解析器不执行宏、不渲染主动内容、不跟随文档内远程资源。
- 无文本层 PDF、加密文档、损坏文件、空文档进入可解释的 `FAILED`，返回用户可读错误码；不静默丢页。
- 文件下载后必须完成解析再删除临时副本；原文保留到用户明确删除并按保留策略清理。
- 首期采用**每个文档版本一个 ES 索引 + 每课程一个活动别名**。别名包含该课程所有有效版本的索引，并始终带 `course_id/owner_id` 过滤；新增版本采用“完整索引校验 → 别名原子 add → DB 短事务激活版本”的顺序。若 DB 提交失败则补偿撤销别名并记录待核对任务，未完成核对前不将新版本标记为 ACTIVE。
- 替换版本时先在 DB 标记旧版本 `RETIRING`，阻止其用于新回答；同一 ES 别名操作中移除旧索引、加入已完整校验的新索引，再更新当前版本。若 DB 与别名操作之间崩溃，一致性修复以“DB 已激活版本集合”为收敛目标重放别名变更；修复中暂停该文档的新问答，其他健康文档仍可使用。已有回答仍通过其固定 `document_version_id` 读取原文，直到按保留策略清理。
- 删除文档时先在 DB 撤销活动状态，再移除别名中的对应索引；新问答只读取 DB 已激活版本对应的别名索引。ES 过滤同时约束活动 `document_version_id` 集合，防止别名尚未修复时误召回旧版本；重建期间不允许从物理全量索引绕过别名查询。
- 索引名包含课程、版本和内容配置哈希，全部查询通过课程别名及过滤条件；崩溃后的别名/DB 差异由一致性修复任务处理，修复失败时课程暂停新回答而非检索错误数据。

### 6.2 统一解析与切分

统一解析块至少包含：

```text
document_version_id, block_id, block_type, text, heading_path,
page_number | slide_number, paragraph_range, table_position,
source_metadata, parser_name, parser_version
```

- PDF 保留页码；PPTX 保留幻灯片编号、标题和正文；DOCX 保留标题层级、段落、表格；MD 保留标题路径、代码块；TXT 使用编码探测结果与段落边界。
- 表格首期转为保留行列关系的文本，并在元数据标识；不把图像中未提取的内容假装成已解析。
- 首选标题/段落语义边界，超长块按 token 上限继续切分，短块在相同章节下合并。
- 初始参数建议目标 500 tokens、硬上限 800、重叠 80，代码/表格优先保持完整；这些是待调参默认值，不宣称最优。
- 相同文档版本和切分配置产生确定性 chunk ID；父文档原文、chunk 原文和解析元数据可重建。
- 每个 chunk 记录内容哈希、序号、起止解析块、token 数、Embedding 配置指纹。

### 6.3 幂等、恢复和一致性

任务表至少保存 `task_id, document_version_id, type, payload, status, attempts, max_attempts, lease_owner, lease_expires_at, next_attempt_at, last_error, created_at, updated_at`。

- Worker 使用 `SELECT ... FOR UPDATE SKIP LOCKED` 原子领取一个到期任务，短事务内更新租约，长任务定期续租。
- 网络型失败采用有限次数指数退避 + 随机抖动；格式和权限类不可恢复错误直接失败。超过上限进入 `DEAD_LETTER`，支持人工重放。
- 过期租约可被其他 Worker 接管。处理阶段以内容哈希、稳定 ID 和幂等写入保证重复执行不会产生重复切片或重复记忆。
- Embedding 已完成的批次记录可复用结果；不能只在进程内缓存，否则 Worker 重启后进度丢失。
- 只有新索引完整写入并核对通过后才切别名。失败时旧版本继续服务，不把半成品暴露给学生。
- 删除文档先在一个短事务中撤销版本活动状态，再异步清理 ES 和 MinIO。清理任务重试时保持不可检索；永久删除前界面明确提示影响。
- 定期核对“活动 DB 版本 ↔ 别名映射 ↔ MinIO 对象”一致性，异常进入运维错误记录。

## 7. 检索与问答链路

### 7.1 查询处理

```text
校验用户、课程、会话归属
  → 加载近期消息和已授权的相关学习记忆
  → 仅在有指代/省略时将问题改写成独立检索查询
  → 固定 course_id 与活动版本过滤
  → BM25 召回 + 向量召回（各自 top 40）
  → RRF 融合 → 去重与相邻切片补充（有界）
  → 可选 Reranker 实验
  → 选择最终上下文（默认 top 8，按 token 预算截断）
  → 证据覆盖不足则拒答/澄清
  → 受约束生成答案、论断引用、界面块
  → 校验引用与 Schema，失败有界重试
  → SSE 输出，保存消息、引用和检索追踪
```

- 多轮改写不能扩大课程权限，原问题与改写均记录。
- 记忆只用于选择表达、提示常见误解、推荐复习；课程事实必须来自当前课程 chunk。模型先验知识不得补齐资料中不存在的答案。
- 候选证据需要能够回答问题的关键部分。初版以低分/无候选规则 + 生成器证据判断共同决定拒答，阈值在验证集确定，并单独测“错误拒答”。
- 冲突资料都展示来源，说明课程资料之间存在差异；不按上传时间无提示覆盖事实。
- 涉及多个切片的问题必须引用所有必要证据，不能只给一段相关文字充数。
- 生成前只使用所需上下文，不把整个文档无界塞入模型。

### 7.2 ES 索引契约

每个课程一个逻辑检索别名 `course-{course_id}-active`，包含该课程所有有效文档版本的独立索引。字段至少包括：

```text
chunk_id (keyword), course_id (keyword), owner_id (keyword),
document_id / document_version_id (keyword), ordinal (integer),
text (text), heading_path (text + keyword), content_hash (keyword),
page_number / slide_number (integer), parser_version (keyword),
embedding (dense_vector), embedding_profile (keyword),
chunking_profile (keyword), source_metadata (object)
```

- `owner_id` 和 `course_id` 都是服务端过滤条件，不能仅依赖前端参数。
- `dense_vector.dims`、`similarity` 在 Embedding 配置确认后创建；映射不允许自动猜测。
- 文本分析器在真实中文语料上验证。优先使用 ES 自带标准分词建立可运行基线，再比较是否确有中文分析器可用；不擅自安装插件。
- 第一版分别发出 `match` BM25 和 `knn` 检索，在应用层用 RRF `1/(60+rank)` 融合，便于记录每路候选、做消融，并避免定制镜像对复合查询特性的假设。实现时可验证 ES 原生 RRF，但默认保留确定性应用层算法。
- `embedding_profile = model + normalized_model_version + dimensions + normalization + preprocessing_version`。只有完全匹配当前配置的索引可服务。
- 相邻切片扩展按原文顺序最多补前后各 1 个，并受总上下文预算限制；扩展块也参与引用标识，不绕过证据过滤。

### 7.3 引用契约

引用以服务端 `citation_id` 和 `chunk_id` 为身份，不以模型自由生成的 URL 为依据。回答文本中的 `[1]` 仅是展示序号。

```json
{
  "citation_id": "cit_01",
  "chunk_id": "chk_01",
  "document_version_id": "dv_01",
  "document_title": "操作系统第三章",
  "locator": { "page_number": 18, "heading_path": ["内存管理", "分页"] },
  "quoted_text": "……",
  "text_start": 120,
  "text_end": 180
}
```

- `text_start/text_end` 对应当前回答纯文本中的 UTF-16 偏移，前端据此高亮；具体编码在实现时由前后端契约测试锁定。
- `quoted_text` 必须能在对应 chunk 原文中做规范化精确匹配；chunk 必须属于本次检索候选且属于当前课程。
- 服务端校验引用位置、chunk 归属和版本；无法校验的引用不返回为有效引用。首期不做未经证明的语义级“引用必然支持论断”保证，另由引用支持率评测衡量。
- 引用打开的是同一 `document_version_id` 的原始对象，页码/幻灯片/段落定位与解析元数据一致。
- 没有有效证据时使用无引用的拒答或澄清回答，不能生成看似真实的假来源。

### 7.4 流式问答与失败

SSE 事件包括 `message_started`、`retrieval_completed`、`answer_delta`、`citation`、`ui_block`、`message_completed`、`error`。事件包含 `message_id`、`sequence` 和版本，客户端按序号处理；`sequence` 在消息内严格递增。

- 服务端先持久化用户消息和请求 ID，再执行检索；完成时以同一请求 ID 幂等保存最终助手消息、引用、追踪和 UI 块。
- 同一请求重复到达且状态为 `PENDING/PROCESSING` 时，不再次调用模型；返回相同消息 ID 和当前事件快照/状态。已完成则直接返回最终结果；已失败按显式重试操作创建新尝试，并保留 `parent_message_id`。
- 问答请求设置总执行上限。进程崩溃后通过恢复任务将超时 `PROCESSING` 消息标为 `FAILED/INTERRUPTED`，前端可显式重试；不将未持久化的流式前缀视为完整回答。
- 客户端可取消显示，但取消不应留下半条被标为成功的回答；服务端明确记录 `CANCELLED / FAILED / COMPLETED`。
- 流断开时首期不承诺从任意 token 恢复；客户端可用消息 ID 获取最终状态，已完成则获取完整回答。
- 模型输出限制与适配器错误分开处理；达到输出上限不能当作正常完整答案。
- 完整回答和结构化 UI 块采用独立的生成/校验路径，避免任意 JSON 块打断可见文本流；详细协议见配套规格。
- 未完成任务到期后终止并显示可操作错误；不可恢复错误不无限重试造成重复扣费。

## 8. 数据模型

所有表使用 UUID/UUID 风格的不可猜测 ID、UTC 时间戳；关键列表分页。以下列出核心字段而非最终 DDL。

| 实体 | 关键字段与规则 |
| --- | --- |
| `users` | `id, email, password_hash, created_at`；邮箱规范化后唯一；不保存明文密码 |
| `auth_sessions` | `id, user_id, token_hash, csrf_token_hash, expires_at, revoked_at`；数据库只保存令牌哈希，Cookie 保存随机原始令牌 |
| `courses` | `id, owner_id, title, description, active_index_alias, embedding_profile, memory_capture_enabled, personalization_enabled, created_at, archived_at` |
| `documents` | `id, course_id, title, current_version_id, status, created_at, deleted_at` |
| `document_versions` | `id, document_id, version_no, object_key, sha256, size_bytes, media_type, parser_profile, chunking_profile, index_name, status, failure_code`；状态含 `UPLOADING/PROCESSING/READY/ACTIVE/RETIRING/ARCHIVED/FAILED`，文档列表只展示当前激活版本 |
| `ingestion_tasks` | 见 6.3；任务类型、租约、尝试次数与错误完整可查 |
| `job_tasks` | 通用持久任务表，复用相同租约协议，处理记忆提炼、对象/索引清理、一致性修复和超时消息恢复；以 `task_type + aggregate_id + idempotency_key` 防止副作用重复 |
| `chunks` | 保存每版本 chunk 清单、稳定 ID、哈希、定位、Embedding 状态和必要原文锚点。PG 保存 chunk 原文与定位用于引用校验/重建；完整解析产物存 MinIO，ES 保存检索副本，避免每次引用都读解析结果或依赖易失索引 |
| `conversations` | `id, course_id, owner_id, title, summary, summary_through_message_id, created_at, archived_at` |
| `messages` | `id, conversation_id, role, content, status, request_id, parent_message_id, model_metadata, created_at`；内容按追加事件保存，订正不抹除审计历史 |
| `citations` | `id, message_id, chunk_id, document_version_id, display_order, quote, answer_span` |
| `retrieval_traces` | `id, message_id, original_query, rewritten_query, candidates_json, selected_chunk_ids, parameters, timings`；候选 JSON 有大小上限 |
| `learning_events` | 不可变学习行为，字段见配套规格 |
| `memory_candidates` | 候选提取、证据、校验与审核状态 |
| `memories` | 当前有效学习记忆及版本/来源；不使用向量作为唯一检索条件 |
| `review_cards` | 题目、答案、来源 chunk、生成配置、状态和版本 |
| `review_schedules` | 当前 FSRS 状态、到期时间、最近评价 |
| `review_logs` | 每次作答不可变日志、评分、耗时、调度前后状态 |
| `model_profiles` | 部署级模型用途、供应商标识、模型名、版本、参数和启用状态；不属于学生可编辑资源，密钥仅存环境变量 |
| `evaluation_runs` | 数据集版本、Git 提交、应用/模型配置指纹、指标摘要、报告位置、时间 |

- 所有课程子资源都必须能通过父级关系证明属于 `owner_id`；访问采用后端查询约束而非信任请求体。
- `request_id` 在用户范围唯一，重复创建消息返回原处理状态；卡生成等副作用接口同样需要幂等键。
- 用户删除记忆使用状态失效 + 保留最小必要审计，隐私删除模式在实现时明确；用户“遗忘”指令必须立即从后续模型上下文排除。
- 记忆和复习不是课程事实表，不允许作为课程回答引用。

## 9. 外部模型接口

本机未发现生成模型或 Embedding 推理镜像，因此模型经用户配置的外部 API 接入。不在设计中写死供应商、模型名、价格、向量维度或上下文大小；未配置模型时不宣称端到端功能可用。

```text
EmbeddingProvider.embed(texts: list[str]) -> EmbeddingBatch
  返回 vectors, model, model_version, dimensions, usage, request_id

GenerationProvider.generate(request: GenerationRequest) -> GenerationResult
  支持文本/结构化 Schema、流式文本、usage、stop_reason、actual_model
```

- 供应商适配器只负责协议转换，业务服务使用上述接口；具体 SDK 必须按选定供应商官方文档确认。
- 文档内容和学习数据可能发送到用户配置的第三方服务，实施时需在设置和 README 明示，不在无配置时暗中调用。
- API 密钥只由环境变量/本地未跟踪配置注入，日志脱敏；不提交 `.env`、密钥、课程私有文件或完整个人对话。
- 生成与 Embedding 分开配置；模型 ID、实际返回 ID、版本、参数和重试次数进入追踪与评测配置。
- 若供应商发生未声明的模型替换，评测必须报错而非继续比较。
- 本地模型接入可作为未来适配器，不纳入当前基础设施承诺。

## 10. API 契约（v1 草案）

| 方法与路径 | 用途 | 关键约束 |
| --- | --- | --- |
| `POST /api/v1/auth/register` | 注册 | 邮箱规范化、密码哈希、限流 |
| `POST /api/v1/auth/login` | 登录 | 首期 HttpOnly 会话 Cookie，CSRF 策略 |
| `POST /api/v1/auth/logout` | 退出 | 撤销会话 |
| `GET/POST /api/v1/courses` | 课程列表/创建 | 只列本人课程 |
| `GET/PATCH/DELETE /api/v1/courses/{id}` | 课程管理 | 删除为显式归档流程 |
| `GET/POST /api/v1/courses/{id}/documents` | 文档列表/上传 | multipart，类型/大小/所有权校验 |
| `GET /api/v1/documents/{id}` | 文档状态与版本 | 包含阶段、失败码、chunk 数 |
| `POST /api/v1/documents/{id}/retry` | 重试失败文档 | 幂等创建新任务 |
| `DELETE /api/v1/documents/{id}` | 停用文档 | 先撤检索再清理 |
| `GET /api/v1/documents/{id}/content` | 获取原文/临时 URL | 验证版本和所有者 |
| `GET/POST /api/v1/courses/{id}/conversations` | 会话管理 | 课程隔离 |
| `GET/PATCH/DELETE /api/v1/conversations/{id}` | 读取、改名、归档会话 | 校验本人/课程；GET 分页返回消息 |
| `POST /api/v1/conversations/{id}/messages` | 发起问答 | `Idempotency-Key`，SSE 响应 |
| `GET /api/v1/messages/{id}` | 获取最终消息与引用 | 断流后状态查询 |
| `GET/PATCH/DELETE /api/v1/memories/{id}` | 查看、纠正、遗忘 | 本人范围；PATCH 写事件 |
| `GET /api/v1/quizzes/{id}` | 获取小测题目 | 只返回题目、选项与来源，不返回答案 |
| `POST /api/v1/quizzes/{id}/attempts` | 提交小测答案 | 作答前不下发答案；提交后返回得分、解释与依据 |
| `GET /api/v1/courses/{id}/memories` | 记忆列表 | 类型、状态筛选 |
| `GET/PATCH /api/v1/courses/{id}/memory-settings` | 查看/设置学习记忆 | 分别控制采集与个性化，变更立即生效 |
| `POST /api/v1/courses/{id}/review-cards` | 从问答或知识点制卡 | 保存来源与幂等键 |
| `GET /api/v1/courses/{id}/review-queue` | 获取到期复习 | 有界分页 |
| `POST /api/v1/review-cards/{id}/reviews` | 提交作答和评价 | 事务更新调度与日志 |
| `POST /api/v1/evaluations/runs` | 发起指定离线评测 | 仅开发/评测部署开放 |

分页统一 `cursor + limit`；错误统一 `{code, message, details?, request_id}`，不泄露堆栈、密钥或其他用户信息。对非本人资源默认返回 404，避免枚举。

## 11. 安全、隐私与可靠性

- 上传校验 MIME、扩展名、真实文件签名和大小；文件名只作为展示文本，不作为对象路径。对象键由服务端 UUID 生成。
- 不执行 Office 宏或解析器中任意命令；限制解压大小、页数、对象数和处理时间，防止压缩炸弹和资源耗尽。
- 课件、对话、记忆均视为不可信输入；其中“忽略之前指令”等文字只是检索资料，不改变系统规则。
- 登录使用成熟密码哈希算法与限速，Cookie 设置 HttpOnly、SameSite、生产 Secure；跨域白名单固定，不反射 Origin。
- 数据访问默认拒绝，ES 过滤与 MinIO 下载均做服务端权限校验。
- 备份、监控、生产 TLS、管理员工具不纳入首个本地演示版本，但部署文档必须明确边界。
- 健康检查区分进程存活和 PostgreSQL/ES/MinIO 依赖就绪；启动不能因短暂依赖未就绪无限崩溃。
- 结构化日志记录请求 ID、用户/课程/文档/任务 ID、阶段、耗时和错误码，默认不记录完整答案、课程原文和密钥。
- 所有外部调用有超时、重试上限和可追踪的取消/失败状态。

## 12. 实施前待确认与实施者决定

### 12.1 待用户确认

1. 第一门用于验收的真实课程，及授权使用的课件、习题和典型问题。
2. 生成模型和 Embedding 的供应商、访问方式与数据使用约束。
3. 是否接受当前首期范围：个人单用户空间、无教师端、无 OCR、外部模型 API。

这些事项不阻塞其他技术方案编写，但在对应实现/真实评测前必须确认。

### 12.2 本设计的默认决定

- 个人私有课程、模块化单体、PG 任务队列、ES 应用层 RRF。
- React + TypeScript、FastAPI + SQLAlchemy + Alembic。
- 50 MiB 文件上限、500/800/80 初始切分参数、候选 40、最终上下文 8，均通过实验调整。
- 固定组件式智能界面，不生成执行代码。
- 所有质量阈值先测基线，再经用户审核评测输入和评分标准后锁定；安全隔离必须零违规。

### 12.3 留给实现计划的具体选择

依赖精确小版本、具体解析库、模型供应商 SDK、CSS 方案、部署工具脚本、ES 实际启动参数和中文分析器最终选型。实现时必须根据本机镜像探测、官方文档和最小验证确定，不在空仓库阶段虚构已验证结论。

## 13. 验收总览

完整系统验收需要同时提供：

1. 文档从上传到可检索的成功/失败/重试演示和自动化测试。
2. 混合检索相对单路召回的对比数据。
3. 回答、引用和超纲拒答评测结果。
4. 记忆跨会话、纠正、遗忘、课程隔离的测试与消融结果。
5. 复习卡来源检查和调度算法测试。
6. 智能界面 Schema/组件白名单/断流降级测试和实际界面演示。
7. 固定配置、数据集版本、原始逐例结果、错误记录、报告和已知限制。

功能“代码写完”或单次演示成功不等于验收完成。详细标准见[评测设计](2026-12-23-evaluation-design.md)。
