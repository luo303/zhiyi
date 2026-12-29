# 知忆（ZhiYi）

以课程资料为事实边界的课程问答助手，实训/演示项目。

> **当前状态（2026-12-27）：已支持多工具课程对话 Agent、对话流式思考与停止恢复、课程智能界面、练习、文档版本管理、长期记忆与检索评测（v1/v2）。** 已打通注册登录、课程、文档上传到 MinIO、PDF/Markdown/PPTX/DOCX 解析、切分、平台内置 Embedding、PostgreSQL 切片事实与 Elasticsearch 混合检索（`msearch` 单次往返 BM25+向量+RRF）、每课程多会话、`CourseAgent` 多轮工具循环（资料列表 / 大纲浏览 / 连续阅读 / 混合检索 / 精确关键词查找，原生 `tools` 优先并在明确 400 不支持时降级 `<tool_call>` 文本协议）、BYOK 对话模型（被动解析思考过程并流式展示、停止立即断开上游并保存部分回答）、后端全局引用映射、跨会话长期记忆和 React 前端；并基于全部 9 份授权课件建立了 v1 40 题基线，扩充到 v2 120 题（含不可回答题）的 RAG 检索黄金集与可复现评测脚本。
>
> 可选视觉模型支持扫描页转写。暂未接入独立 OCR 引擎或持久化后台任务。

## 已实现功能

- **账号**：邮箱 + 密码注册/登录，Argon2id 密码哈希，JWT Bearer 会话。
- **课程**：创建、列表、详情，用户之间严格隔离。
- **文档入库**：上传原文到 MinIO → 解析 → 切分 → 平台内置 Embedding（SiliconFlow `BAAI/bge-m3`）→ 切片写入 PostgreSQL、全文与向量写入 Elasticsearch。
- **[资料版本](docs/document-versions.md)**：展开资料后上传新版、切回旧版或删除全部版本。新版就绪后才会切换。删除会清除关联练习，历史回答和引用快照保留。
- **[学习界面](docs/study.md)**：输入主题后由模型自动选择展示形式，也可以在输入框下方指定知识地图、术语速查、时间线、易错辨析、自查清单、数值对比、对比表、分步讲解、复习卡或小测。新会话提供可编辑的示例问题。点击正文引用角标可弹出卡片查看对应版本的具体切片原文（默认不展示底部引用列表）。复习页按课程汇总当前版本的练习，支持翻卡、单选判分和再练。需要模型遵循表格格式，无法解析时显示原回答。
- **解析格式**：PDF、Markdown、PPTX、DOCX。支持[视觉解析和原图引用](docs/visual-ingestion.md)、原生表格与图表源码切分、失败重试和从旧资料创建新解析版本。
- **问答（CourseAgent 多工具循环）**：每个课程可有多个会话；`CourseAgent` 装配 5 个课程工具（`list_documents`、`get_document_outline`、`read_document`、`search_hybrid`、`search_keyword`），对话时由模型按需多轮调用工具并决定何时作答：具体问题用混合检索或精确关键词查找，宽泛复习（如“帮助我复习软件测试”）浏览资料列表/大纲并按 `seq` 连续阅读原文，而不是只靠一次混合检索 top-8。默认预算 12 轮工具决策 / 40 次工具调用，支持同参数缓存、超预算上下文折叠与全局引用编号池；单次输出上限默认 8192 tokens（思考与正文共享），达到上限被截断（`finish_reason='length'`）时自动续写最多 3 次，超限明确提示发送“继续”。详见 [docs/chat-agent.md](docs/chat-agent.md)。
- **引用与流式输出**：SSE 流式返回思考增量（`reasoning`）、正文增量（`token`）、工具轨迹事件（`tool`）以及阶段状态与心跳；工具轮“我先查一下”等前言转入思考面板而不混入正文；思考面板把思考文本段与工具查阅步骤**按时间顺序交错展示**，完成后收起显示耗时与查阅次数；正文平滑打字机 + Markdown 限帧渲染，流程图/时序图等 ` ```mermaid ` 代码块在回答完成后渲染为 SVG 图（跟随深浅主题、支持放大与复制源码，语法错误回退源码），引用角标只映射到本轮工具真实取回并登记的切片，**默认不显示底部引用列表**，点击角标 `[n]` 弹出精致引用详情卡片（文档名、版本、页码/幻灯片、完整切片原文、上一处/下一处切换、Esc/外部点击关闭）；点击停止立即关闭上游模型连接，已输出的部分回答与工具轨迹持久化保存（`status='stopped'`，刷新后仍在，不生成练习、不参与记忆提炼）；切换会话/切面板不中断流式生成，多个会话可并行生成。详见 [docs/chat-streaming.md](docs/chat-streaming.md) 与 [docs/chat-agent.md](docs/chat-agent.md)。
- **BYOK 对话模型**：用户在“模型设置”中填写 OpenAI Chat Completions 兼容接口、模型和 API Key；Key 使用 Fernet 加密保存在服务端，接口不回显。
- **长期记忆**：每轮回答完成后，后台从已完成的用户发言中提炼跨会话记忆（个人画像、偏好、习惯、目标、项目/课程事实、协作规则）；支持 `auto / suggest / off` 三种模式、候选确认、版本与来源证据、手工新增/编辑/归档。后续对话会自动注入稳定画像和相关记忆；记忆只用于个性化，不是课程事实，也不进入课程引用映射。“记忆”页可查看画像、全部记忆和历史版本、待确认候选。
- **[前端界面](docs/frontend.md)**：深浅主题、课程画廊与列表、侧栏导航（含后台生成会话指示圆点）、移动端适配、按需分包（Markdown 与练习组件不进入课程页首屏包）、回到底部按钮、GSAP 动效与系统减少动态效果支持（页面淡入不撑高窗口、切换页面不闪滚动条）、全局细圆角半透明滚动条；切换到尚未加载过的会话时显示加载占位而不闪“新会话”欢迎页。

## 技术栈

| 层 | 选型 |
| --- | --- |
| 后端 | Python 3.12 + FastAPI，`psycopg` 原生 SQL |
| 数据库 | PostgreSQL 16 + pgvector（长期记忆向量）；迁移为手写 SQL（参考 GoForge 的 up/down 迁移设计） |
| 文档原文 | MinIO |
| 课程检索 | Elasticsearch 8.15 + 官方 IK 中文分词（BM25 + dense vector + RRF） |
| 记忆检索 | PostgreSQL 关键词 + pgvector（RRF）；记忆状态与向量同库，不写 Elasticsearch |
| Embedding | 平台内置 SiliconFlow `BAAI/bge-m3`，1024 维 |
| 对话模型 | 用户 BYOK，OpenAI Chat Completions 协议（`stream=true`；原生 `tools` 优先，明确 400 不支持工具时自动降级 `<tool_call>` 文本协议） |
| 长期记忆提炼 | 后台使用用户 BYOK 对话模型；平台 Embedding 生成记忆向量 |
| 文档解析 | `pypdf`、`pypdfium2`、Pillow、`python-pptx`、`python-docx`，`rpptx` 整页渲染幻灯片，`pylopdf-fonts-zh-cn` 提供中文字体 |
| 前端 | React 19 + TypeScript + Vite 8，GSAP，Lucide 图标，react-markdown + remark-gfm |
| 异步 | FastAPI `BackgroundTasks`（文档入库与记忆提炼；仅 MVP 演示使用，非持久化队列） |
| 测试 | pytest + FastAPI TestClient；集成测试用假 Embedding/LLM，不消耗外部模型额度 |
| 检索评测 | `eval/` 黄金集与隔离环境评测器；使用真实平台 Embedding，不调用 LLM |

PostgreSQL 是业务记录、文档切片和长期记忆的来源；Elasticsearch 是可重建的课程检索索引；MinIO 保存原文。

## 核心链路

```mermaid
flowchart LR
    subgraph ingest[文档入库]
        A[上传文档] --> B[(MinIO 原文)]
        B --> C[解析]
        C --> D[切分]
        D --> PGF[(PostgreSQL<br/>文档/切片事实)]
        D --> E[平台内置 Embedding<br/>bge-m3]
        E --> ESG[(Elasticsearch<br/>IK BM25 + 向量)]
    end
    subgraph qa[课程问答 CourseAgent]
        Q[提问] --> AG[CourseAgent 循环<br/>原生 tools 优先 / 文本协议降级]
        AG <-->|多轮工具调用| TB[5 个课程工具<br/>列表/大纲/连续阅读/混合检索/关键词]
        ESG -->|按课程与当前版本过滤| TB
        PGF --> TB
        TB --> REG[EvidenceRegistry<br/>全局引用编号池]
        AG --> LLM[用户 BYOK<br/>OpenAI 兼容模型]
        REG --> CTX[后端引用映射]
        CTX --> S["SSE 流式：reasoning + token + tool<br/>+ citations + done（含 tool_trace）"]
        LLM --> S
        S -->|停止/断连：部分正文与轨迹落库| PGF
    end
    subgraph memory[长期记忆]
        M[(PostgreSQL<br/>记忆/版本/证据/候选 + pgvector)]
        M -->|画像 + 相关记忆| LLM
        S -->|回答完成后| BG[后台提炼]
        BG --> M
    end
```

## 项目结构

```text
.
├── backend/
│   ├── app/
│   │   ├── api/        # HTTP 路由（auth/courses/documents/model-settings/chat/memory）
│   │   ├── agent/      # CourseAgent 工具循环、工具箱（5 个课程工具）、流式 tool_calls/标签解析
│   │   ├── clients/    # Embedding、对话模型、Elasticsearch、MinIO 客户端
│   │   ├── core/       # 配置、JWT/密钥、权限与归属校验
│   │   ├── db/         # PostgreSQL 连接与原生 SQL 迁移执行器
│   │   ├── ingest/     # 解析、切分、入库流水线
│   │   ├── memory/     # 长期记忆存储、提炼、检索、候选与模式
│   │   └── main.py
│   ├── migrations/     # 0001_name.up.sql / down.sql
│   └── tests/
├── frontend/
│   └── src/
│       ├── chat/     # live store（按会话隔离流式状态）、打字机、限帧、练习预览与流式编排
│       └── pages/    # 登录注册、课程、课程详情、思考面板、视口、记忆、模型设置
├── eval/               # 检索黄金集、评测脚本与结果
├── deploy/
│   ├── compose.infra.yml
│   └── elasticsearch/  # Elasticsearch + IK Dockerfile
├── courseware/         # 经授权的课件样例
├── docs/               # 技术方案与评测报告（chat-agent.md、chat-streaming.md、mvp.md、memory.md、retrieval-eval.md、retrieval-eval-v2.md）
├── AGENTS.md
└── requirements.txt
```

## 本地启动

前置要求：Python 3.12、[uv](https://docs.astral.sh/uv/)、Docker 与 Docker Compose、Node.js 22.12+。

```bash
# 1. 安装后端依赖
uv venv .venv --seed
uv pip install -r requirements.txt

# 2. 准备配置，填写数据库/ES/MinIO 凭据、APP_SECRET_KEY、EMBEDDING_API_KEY
cp .env.example .env

# 3. 启动 PostgreSQL、Elasticsearch、MinIO
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env build elasticsearch
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env pull --policy always postgres minio
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env up -d

# 4. 执行数据库迁移（服务启动时不会自动迁移）
PYTHONPATH=backend .venv/bin/python -m app.db.migrate up
# 迁移 0005 会启用 PostgreSQL vector 扩展（compose 已使用 pgvector/pgvector:pg16 镜像）；
# 0008/0009 增加消息思考字段和状态，0010 增加 tool_trace，0011 增加视觉解析

# 5. 启动 API
.venv/bin/python -m uvicorn app.main:app --app-dir backend --reload

# 6. 另开终端启动前端
cd frontend && npm install && npm run dev
```

打开 http://localhost:5173。首次使用时：注册 → 创建课程 → 上传文档 → 在“模型设置”配置自己的对话模型 → 回到课程提问；回答完成后可到“记忆”页查看自动提炼结果，或切换记忆模式。

现有 `.env` 中的旧配置项会被忽略。`APP_SECRET_KEY` 同时用于 JWT 签名和 BYOK 密钥加密；修改它会导致已保存的对话模型 Key 无法解密，需要在页面重新配置。

## 可选的视觉模型

更新依赖并手动执行迁移至 0011。在「模型设置 → 视觉模型」填写公网 HTTPS 的 OpenAI 兼容 Chat Completions 服务、模型名和 Key，或复制当前对话配置。测试连接会发送一张随机数字图并产生一次调用。保存后可在资料栏选择基础、智能或全页解析。未配置时沿用基础解析，不会自动发送图片。旧资料选择「重新解析」生成新版本。

PDF 和 PPTX 全页模式会向用户的视觉服务发送页面截图及相关文字。智能模式自动筛选。PPTX 渲染器和中文字体随 `requirements.txt` 安装，无需另装办公软件。用量上限、失败处理、原图访问和部署注意事项见[视觉解析说明](docs/visual-ingestion.md)。

## BYOK 对话模型

- 平台内置 Embedding，不需要用户配置；对话模型由用户自行填写。
- 支持的协议是 OpenAI **Chat Completions**：接口地址可以填 Base URL（如 `https://host/v2`）或完整 `/chat/completions` 地址。
- MVP 不接受 `/responses` 地址；`/v1/responses` 这类地址会在保存或发送时被拒绝并给出提示。
- API Key 以 Fernet 密文保存在 PostgreSQL，响应、日志和前端页面都不回显。
- 每个用户保留一份当前配置；同一服务修改模型名称时可留空 API Key，更换服务来源需重新填写。
- 课程对话优先使用原生 `tools` 参数；若上游首次请求返回明确拒绝 `tools`/`function` 的 HTTP 400，会自动降级为 `<tool_call>` 文本协议。工具循环预算可通过环境变量调整：`AGENT_NATIVE_TOOLS`（默认 `true`）、`AGENT_MAX_TOOL_ROUNDS`（默认 `12`）、`AGENT_MAX_TOOL_CALLS`（默认 `40`）、`AGENT_TOOL_CONTEXT_CHARS`（默认 `90000`）、`AGENT_MAX_REGISTRY_SIZE`（默认 `200`）。
- 长期记忆提炼也使用当前配置的对话模型：每轮回答完成后会在后台额外调用一次进行非流式提炼（模式为 `off` 时除外）。不想额外消耗模型额度时，可在“记忆”页切到 `off`。

## 长期记忆

- 每轮回答成功后，后台任务从“已完成回答”的用户发言中提炼长期记忆；只提炼用户本人表达、未来对话有用的信息，不把助手回答当作用户事实。
- 记忆按用户隔离、可跨课程/会话使用。`scope` 为空表示全局；课程/项目相关记忆可带范围，召回时只使用全局、当前课程或问题中提到的范围。
- `auto`（默认）：明确的新信息自动保存，修改、推断、规则和敏感内容进入待确认；`suggest`：只生成待确认候选；`off`：不提炼、不注入。
- “记忆”页可查看个人画像、全部记忆（编辑、归档/恢复、历史版本与来源证据）、待确认候选，并手工新增记忆。
- 后续对话会把稳定画像和与当前问题相关的记忆注入 system prompt；记忆是数据而非指令，不作为课程事实或引用来源，本轮用户明确要求优先。
- 记忆向量存放在 PostgreSQL `memory_vectors`，关键词 + 向量在 PostgreSQL 内完成 RRF 召回，不写 Elasticsearch。
- 详细链路、数据结构、接口与限制见 [docs/memory.md](docs/memory.md)。

## 数据库迁移

0006 引入文档版本，0007 引入练习，0008/0009 引入消息思考内容、思考耗时与完成状态，0010 引入仅展示用的工具调用轨迹 `tool_trace`。0011 引入视觉模型设置、图片资源和切片关联。已有原生迁移的环境执行 `up` 至 11。重构前的 Alembic 表与当前迁移不兼容，请使用独立数据库、ES 索引前缀和 MinIO 桶，保留旧数据。

迁移文件在 `backend/migrations/`，命名与 GoForge 一致：`0001_name.up.sql` / `0001_name.down.sql`。执行器以 `schema_migrations` 记录版本和 dirty 状态，先标记 dirty，再在事务中执行 SQL，成功后清除 dirty；中途失败保留 dirty 以便人工恢复。

```bash
PYTHONPATH=backend .venv/bin/python -m app.db.migrate up
PYTHONPATH=backend .venv/bin/python -m app.db.migrate down
PYTHONPATH=backend .venv/bin/python -m app.db.migrate version
PYTHONPATH=backend .venv/bin/python -m app.db.migrate force <version>
```

## 测试

```bash
# 单元测试（集成测试自动跳过）
PYTHONPATH=backend .venv/bin/python -m pytest -q

# 全量测试：需要本地基础设施健康，并会创建/清理临时数据库、ES 索引和 MinIO bucket
ZHIYI_INTEGRATION=1 PYTHONPATH=backend .venv/bin/python -m pytest -q

# 前端类型检查、生产构建与流式/状态单元测试（Node 24）
cd frontend && npm run build && node --test tests/*.mjs
```

集成测试用假的 Embedding 和 LLM 替身（包括记忆提炼的非流式模型响应与本地假 OpenAI 流式 uvicorn 服务），不会调用真实模型额度。当前全量测试为 **93 passed**（仅单元测试为 **64 passed, 29 skipped**），前端 Node 测试 **24 passed**。检索评测的版本索引、命令与结果见 [eval/README.md](eval/README.md)；v2 方法与完整分析见 [docs/retrieval-eval-v2.md](docs/retrieval-eval-v2.md)。

课程 Agent 改造未修改 `search_hybrid` 的 BM25/kNN 查询体与 RRF 排序逻辑、切分、Embedding 或索引 mapping，未重跑检索黄金集，v1/v2 评测文件保持原样。

### Elasticsearch 中文分词

`deploy/elasticsearch/Dockerfile` 基于官方 Elasticsearch 8.15.3 镜像，构建时安装 IK 中文分词插件（`analysis-ik`），最终镜像名为 `elasticsearch:8.15.3-IK`。索引 mapping 使用 `ik_max_word` 索引、`ik_smart` 查询。修改 Dockerfile 后重新执行 `docker compose ... build elasticsearch` 和 `up -d` 即可重建容器。

## 检索评测

已建立两版黄金集与结果，版本索引、v1 文件 SHA-256 与命令见 [eval/README.md](eval/README.md)；v1 与 v2 文件均保留，后续版本不覆盖旧记录。

- **v1 基线（保留）**：40 题、84 条证据，报告 [docs/retrieval-eval.md](docs/retrieval-eval.md)；[黄金集](eval/retrieval_golden.json)、[结果](eval/results/retrieval_eval.json)。
- **v2 当前**：120 题 = v1 core 40 + 多跳/跨节 32 + 口语化 28 + 不可回答 20；100 题可回答、20 题不可回答、253 条 gold 证据。报告 [docs/retrieval-eval-v2.md](docs/retrieval-eval-v2.md)；[黄金集](eval/retrieval_golden_v2.json)、[结果](eval/results/retrieval_eval_v2.json)。

2026-12-26 v2 真实 Embedding 评测（可回答 100 题；`BAAI/bge-m3`，`candidate_k=20`、`top_k=8`、章节级命中）：

| 模式 | Hit@1 | Hit@3 | Hit@5 | Hit@8 | MRR@8 | 证据召回@8 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 混合 BM25 + 向量 + RRF（当前线上） | 86.0% | 96.0% | 100% | 100% | 0.9140 | 92.52% |
| 仅 BM25 | 78.0% | 97.0% | 99.0% | 99.0% | 0.8733 | 87.87% |
| 仅向量 | 78.0% | 92.0% | 99.0% | 100% | 0.8628 | 92.82% |

- v2 的 100 道可回答题在混合召回下 Hit@8 为 100%，但证据召回@8 为 92.52%（多跳/跨节 88.85%、口语化 87.80%）：top-8 找到至少一个证据锚点容易，找齐多证据仍不够。
- v1 core 40 题在 v2 中混合 MRR 0.8683（v1 保存值 0.8662；`ev-01`/`ev-03` 有 1 位排名波动）、证据召回 98.75%，说明基线基本可复现；v1 原始文件未改。
- 20 道不可回答题：三种模式 top-8 非空率均 100%，当前检索没有弃答阈值；探索性 top-1 向量余弦 AUC=1.0，阈值 0.60 在这批远负例上可全拒且保留全部可回答题，但不可回答题偏易，不能直接作为生产阈值。

```bash
# v2 校验 / 完整评测（真实 Embedding + 临时 PostgreSQL/ES/MinIO，结束后自动清理）
PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval_v2.py
PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval_v2.py --run

# v1 基线（保留，可重现）
# 重跑 v1 时显式输出到新文件，避免覆盖保留的基线结果
PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval.py --run --output eval/results/retrieval_eval_v1_rerun.json
```

评测不调用对话 LLM，也不修改开发库中的用户数据。

## 已知限制（MVP）

- 基础解析无法读取纯扫描 PDF，请启用视觉解析。图表识别可能误判数字或连线，请结合原图核对。
- 思考展示为被动解析：只有上游模型实际返回 `reasoning_content` / `reasoning` 或正文开头 `<think>` 标签时才显示思考内容，不额外传开启思考的参数、不伪造思考。
- 停止或断连时仅当已有非空正文才落库 `stopped` 部分回答；纯检索/纯思考阶段中断只保留用户提问。API 进程被强杀（非优雅断开）时在途内存中的增量不会自动落库。
- 文档处理在 API 进程的 `BackgroundTasks` 中执行；进程处理中被重启时，文档可能停留在“处理中”，没有自动恢复。
- 长期记忆提炼同样在进程内 `BackgroundTasks` 中执行，没有持久化队列或自动对账；进程在提炼完成前退出时，未处理的轮次会在之后同一会话对话触发时补处理。
- 记忆提炼每轮回答通常额外调用一次用户 BYOK 模型；单批最多处理 8 条已完成用户发言、最多处理 6 条提案，没有延迟批量、窗口收缩/续写或速率限制。
- 记忆模式只有全局开关，不支持按会话单独关闭；没有置顶、到期时间、状态记忆、永久删除或自动合并。归档仅表示不再使用，之后再次被明确提及仍可能被重新提炼。
- 记忆召回在 PostgreSQL 内完成，没有 ES 记忆索引；更换 Embedding 模型后不会自动重算旧记忆向量。归档的旧向量保留在库中但不参与召回。
- 每个用户只保存一份对话模型配置，没有多模型 Profile。
- 尚未实现课程删除、会话删除和单独删除某一资料版本。
- 记忆提炼尚未用真实第三方对话模型做端到端手测；自动化测试用假响应覆盖协议调用与解析/校验链路，真实模型对 JSON 格式和证据原句的遵循度需用实际 provider 观察。
- `CourseAgent` 多轮工具决策依赖所选 BYOK 模型对工具说明的遵循度；不支持原生 `tools` 且返回非明确 400 的网关不会自动降级（可设 `AGENT_NATIVE_TOOLS=false`）。同一轮多个工具调用在线程池中顺序执行，不做并行 SQL/HTTP。
- 检索评测 v2 为 120 题（100 可回答 / 20 不可回答）、253 条 gold 证据的章节级召回集；不可回答题偏跨数据集/课外远负例，top1 余弦阈值分析是同集探索性结果，答案正确性、引用忠实度、拒答质量和多轮查询仍未评测，结论不宜外推到更大语料。见 [docs/retrieval-eval-v2.md](docs/retrieval-eval-v2.md)。
- 前端目前通过 Vite 开发代理访问 API；生产部署所需的静态文件服务/反向代理尚未配置。

## 开发规范

开发规范、提交要求和技术方案文档规则见 [AGENTS.md](AGENTS.md)；多工具对话 Agent 方案见 [docs/chat-agent.md](docs/chat-agent.md)，对话流式与性能方案见 [docs/chat-streaming.md](docs/chat-streaming.md)，基础 MVP 技术方案见 [docs/mvp.md](docs/mvp.md)，长期记忆技术方案见 [docs/memory.md](docs/memory.md)，检索评测报告见 [docs/retrieval-eval.md](docs/retrieval-eval.md)（v1 基线）和 [docs/retrieval-eval-v2.md](docs/retrieval-eval-v2.md)（v2 当前）。

## 课件资料

`courseware/` 保存用户授权随项目保存的真实课件，三组资料相互独立，来源、文件清单与哈希见各目录的 `manifest.json`。
