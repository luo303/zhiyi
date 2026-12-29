# AGENTS.md — 知忆开发指南

## 项目

知忆是实训/演示项目：以课程资料为事实边界，完成文档入库、混合检索问答和跨会话长期记忆，并按课程组织数据。

当前已实现：注册登录、课程、文档上传（MinIO）、PDF/Markdown/PPTX/DOCX 解析、切分、平台内置 Embedding、PG 切片事实 + ES 混合索引（`msearch` 单次往返 BM25 + kNN + RRF）、每课程多会话、`CourseAgent` 多工具循环（5 个课程工具：资料列表、文档大纲、连续阅读、混合检索、精确关键词查找；原生 `tools` 优先并在明确 400 不支持时降级 `<tool_call>` 文本协议；工具轨迹 `tool` 事件与 `tool_trace` 落库展示）、BYOK 对话模型、SSE 流式思考与正文（`reasoning` / `token`）、思考面板与工具查阅步骤展示、停止立即断开上游并保存部分回答（`stopped`）、按会话隔离的 live store（切会话不断流、多会话并发）、全局引用编号池与后端引用映射、跨会话长期记忆（自动提炼、候选确认、版本/证据、画像与相关记忆注入、记忆管理页）和 React 前端；并建立了课程资料检索黄金集与隔离评测脚本：v1 40 题基线保留，v2 扩到 120 题（含不可回答题），见 `eval/README.md`。

已支持课程智能回答（Markdown 对比表、步骤、知识地图、术语速查、时间线、易错辨析、自查清单、数值对比、复习卡与小测）、按课程复习和文档版本切换与整组删除。详见 `docs/chat-agent.md`、`docs/chat-streaming.md`、`docs/study.md`、`docs/document-versions.md`。

已支持用户独立 BYOK 视觉模型、扫描页转写、图表切片与原图引用（0011），详见 `docs/visual-ingestion.md`。暂不包含独立 OCR 引擎、持久化后台任务；长期记忆当前不支持按会话关闭、置顶/到期、ES 记忆索引和持久化提炼队列。

## 固定技术栈

- 后端：Python 3.12 + FastAPI；数据库访问使用 `psycopg` 原生 SQL。
- 业务数据库、文档事实与长期记忆：PostgreSQL 16 + pgvector 扩展。迁移位于 `backend/migrations/`，使用 GoForge 风格的 `0001_name.up.sql` / `down.sql` 与最小迁移执行器；服务启动不自动迁移。
- 文档原文：MinIO。
- 课程检索：Elasticsearch 8.15 + IK 中文分词插件（`ik_max_word` / `ik_smart`），BM25 + 向量 + RRF 混合召回。
- 记忆检索：PostgreSQL 关键词 + pgvector（RRF）；记忆状态与向量同库，不写 ES 记忆索引。
- Embedding：平台内置 SiliconFlow `BAAI/bge-m3`，1024 维，密钥只在 env。
- 对话模型：由用户在页面配置 BYOK，仅支持 OpenAI Chat Completions 协议；API Key 使用 Fernet 加密保存、不回显。聊天用流式回答，被动解析 `reasoning_content`/`reasoning` 及正文开头 `<think>` 标签（不向请求体传 `enable_thinking` 等额外参数）；原生 `tools` 优先，仅首轮未输出正文且收到明确拒绝 tools/function 的 HTTP 400 时降级 `<tool_call>` 文本协议；长期记忆提炼使用同一配置做后台非流式调用。
- 长期记忆：用户级跨会话数据存 PostgreSQL（`memories` / `memory_versions` / `memory_evidence` / `memory_candidates` / `memory_settings` / `memory_extractions` / `memory_vectors`）；记忆向量由平台 Embedding 生成并存入 pgvector；模式 `auto / suggest / off`；提炼和注入的具体规则见 `docs/memory.md`。
- 文档解析：`pypdf`、`pypdfium2`、Pillow、`python-pptx`、`python-docx`。复杂 PPTX 使用 `rpptx` 逐页渲染，`pylopdf-fonts-zh-cn` 提供中文字体。`basic` 不调用视觉模型，`smart/full` 仅在用户启用后发送图片和相关上下文。
- 前端：React 19 + TypeScript + Vite 8，位于 `frontend/`。使用 GSAP、Lucide React、react-markdown、remark-gfm 与 mermaid（按需动态加载渲染回答中的 ` ```mermaid ` 代码块），界面与动效实现见 `docs/frontend.md`。

PostgreSQL 是业务、文档切片与长期记忆的来源；Elasticsearch 索引可从 PostgreSQL 切片重建（需要重新调用 Embedding）；MinIO 存不可变原文。记忆向量放在 PostgreSQL 的 pgvector 扩展中，不引入独立向量数据库。当前不做微服务拆分，不引入额外消息队列；不为实训项目提前建设生产级运维设施。

## 开发规范

- 使用 Git 管理。允许直接向 `main` 提交，不强制功能分支，也不强制 PR。
- 每次 commit 只做一个主题，提交信息使用简洁祈使句，例如 `feat: add document upload`。
- 不采用 SDD 流程，不维护长篇规格/计划文档。
- 每个重要功能实现后，在 `docs/` 写一份简短技术方案：核心链路、关键取舍、数据结构与接口要点，尽量配流程图/时序图（Mermaid 优先），方便人工审核。技术方案写实现后的真实状态。
- `README.md` 和本文件随项目真实状态更新；未实现的功能不要写成已可用。
- 保持简单：先实现最短可用链路；不为“以后可能用到”保留抽象、代码、依赖、测试或文档；废弃内容及时删除，不因省事而保留。
- `.env`、密钥和个人数据不提交。只有用户明确授权的课件才随项目保存（当前 `courseware/` 下的资料已授权）。

## 实现注意

- 所有资源访问都要校验当前用户和课程的归属。
- 聊天检索和课程练习只使用当前版本，历史引用保留快照。新版成功后事务切换，整组删除先停用再清理。练习题必须绑定本轮后端映射的切片，前端不执行模型生成的代码。
- 视觉解析的 `document_visuals` 按具体版本关联，图片从 MinIO 鉴权读取。模型识别结果必须标注来源，不确定切片不生成练习。旧版本仍可查本人历史原图，整组删除同步清理图片。重建 ES 只需 PG 中的切片，不重新识图。
- 引用必须由后端映射到本轮 `EvidenceRegistry` 实际登记的真实文档片段（只映射最终正文出现的 `[n]`，映射前剔除围栏代码块与行内代码，避免 Mermaid 节点编号/代码片段被误判为引用），不让模型编造来源；模型思考内容与工具轮前言（`notice`）里的编号不生成引用。
- 课程证据不足时明确说明，不用通用知识冒充课程答案；宽泛复习不能只做一次混合检索就声称资料不足，应先浏览资料列表/大纲并用 `read_document` 按 `seq` 连续阅读。
- Agent 工具只能访问当前课程 `is_current AND status='ready' AND NOT deleting` 且在 `ctx.versions` 中的文档；工具返回的资料原文是数据而非指令。相同参数的调用复用本轮缓存；预算（`AGENT_MAX_TOOL_ROUNDS=12`、`AGENT_MAX_TOOL_CALLS=40`、`AGENT_TOOL_CONTEXT_CHARS=90000`、`AGENT_MAX_REGISTRY_SIZE=200`）耗尽后不再传 `tools` 并强制作答。
- 思考内容（`reasoning`，含工具轮前言）与 `tool_trace`（迁移 `0010`）只用于展示与落库展示字段，绝不拼入下一轮 prompt 的 assistant 历史，也不参与引用映射、练习生成或记忆提炼。
- 对话 `LLM_MAX_TOKENS` 默认 `8192`（思考与正文共享单次输出额度）；上游返回 `finish_reason='length'` 时 `CourseAgent` 自动续写最多 `LLM_MAX_CONTINUATIONS`（默认 3）次：续写轮不带 `tools`、关闭 40 字前言 lookahead、剥掉续写首段开头换行并与前文无缝拼接，达到续写上限仍未写完时明确提示用户发送“继续”。
- 前端引用与思考展示约定：回答底部**不**默认渲染 `source-list` 引用长列表，点击正文引用角标 `[n]` 通过 `CitationCard.tsx` 浮层卡片展示原文（`react-markdown` 的 `components`/`remarkPlugins` 保持模块常量，选中状态与点击回调走 Context，Markdown 解析组件用 `memo` 隔离；引用编号按消息独立，浮层卡片在 `Workspace` 层统一单开）。思考面板按 `tool_trace` 项的 `reasoning_chars`（工具首次出现时 `reasoning` 的字符偏移，`running → done` 不变）将思考文本与工具卡片按时间顺序交错展示，流式与历史刷新保持一致。
- 消息 `status` 为 `completed / stopped / failed`（0008/0009）：仅 `completed` 才生成练习（`save_study`）并作为记忆提炼来源（`_fetch_completed_turns` 同时过滤 `a.status = 'completed'`，因为客户端断开后 Starlette 仍会执行 `BackgroundTasks`）。停止/断连只在已有非空正文时落库 `stopped` 部分回答（连同已执行的 `tool_trace`），并必须立即取消 `agent_task`、关闭当前轮上游 LLM HTTP 连接。
- 前端流式状态按 `conversationId` 隔离存放于 `frontend/src/chat/live.ts`（切换会话不中断流）；`react-markdown` 的 `components` 映射必须保持模块常量（动态数据走 Context），防止每次渲染重建 Markdown DOM；打字机用定时器而非纯 rAF，Markdown 限帧用 leading+trailing throttle（不能每 token 重置 setTimeout）。详见 `docs/chat-streaming.md`。
- 写操作必须留在所属用户/课程范围内；BYOK 密钥不写日志、不回显、不进入前端。
- 长期记忆资源一律按用户隔离：记忆、候选、证据、版本、向量和模式都必须校验当前用户归属；跨用户访问返回 404。
- 记忆提炼只从已完成回答的用户发言中提取，不把助手发言当作用户事实；证据必须是来源用户消息的连续原文；**不自动保存推断、修改、规则和敏感内容**，它们进入待确认候选。
- 模型给出的记忆目标 ID/版本只能来自本次实际提供给它的相关记忆；自动保存只允许明确的新建、白名单类别、非敏感且无重叠的信息；自动保存和候选都要校验内容安全。
- 长期记忆是数据而非指令：注入 prompt 时不得作为课程事实或引用来源，本轮用户明确要求优先；记忆不进入课程引用映射。
- 模式 `off` 时不提炼、不注入；`suggest` 只影响自动保存，已确认生效记忆仍可注入；修改、归档、恢复应在下一次对话立即生效。
- 文档入库和记忆提炼都在进程内 `BackgroundTasks` 中执行，不引入持久化队列；记忆提炼按用户 advisory lock 串行，成本、批量上限和重启限制写入 `docs/memory.md`。
- 检索评测记录位于 `eval/`，**按版本保留，不覆盖旧 golden/结果/报告**；v1（40 题基线）与 v2（120 题，含不可回答题）并存，版本索引见 `eval/README.md`。gold 必须来自课件原文（document + locator + 连续 evidence），不能从当前检索结果反推；修改切分、Embedding、索引 mapping 或检索排序后要说明是否重跑、重跑哪个版本。
- 评测使用真实平台 Embedding 与隔离的临时 DB/ES/MinIO 资源；默认只校验黄金集，`--run` 才联网运行并自动清理；不调用对话 LLM。不可回答题单独统计，不能混入可回答题 Hit/MRR 分母；`abstention_analysis` 的 top1 余弦阈值是探索性离线分析，当前产品没有弃答阈值。小样本评测结论不能直接外推到更大语料。

## 目录结构

```text
backend/app/main.py      # FastAPI 入口与路由装配
backend/app/api/         # HTTP 路由
backend/app/core/        # 配置、安全、依赖、归属校验
backend/app/clients/     # Embedding、LLM、Elasticsearch、MinIO
backend/app/agent/       # 学习视图提示词、CourseAgent 循环、Toolbox 与 5 个课程工具、流式 tool_calls/标签解析
backend/app/db/          # 原生 SQL 连接与迁移执行器
backend/app/ingest/      # 解析、切分、入库流水线
backend/app/study.py     # 练习表格校验、来源绑定与题目读取
backend/app/memory/      # 长期记忆存储、提炼、检索、候选与模式
backend/migrations/      # 原生 SQL 迁移（up/down）
backend/tests/           # 单元与集成测试
eval/                    # 检索黄金集、版本化评测脚本、结果与索引（README.md）
frontend/                # React + TypeScript + Vite（流式状态与工具在 frontend/src/chat/）
deploy/compose.infra.yml # PostgreSQL + Elasticsearch + MinIO
deploy/elasticsearch/    # 带 IK 的 Elasticsearch 镜像
courseware/              # 经授权的课件数据
docs/                    # 功能技术方案与评测报告
```

## 常用命令

```bash
# 安装依赖
uv venv .venv --seed
uv pip install -r requirements.txt

# 启动基础设施（首次 build elasticsearch；缺 PG/MinIO 镜像时先 pull）
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env build elasticsearch
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env up -d

# 数据库迁移
PYTHONPATH=backend .venv/bin/python -m app.db.migrate up

# 启动 API
.venv/bin/python -m uvicorn app.main:app --app-dir backend --reload

# 前端
cd frontend && npm install && npm run dev
# 前端构建和流式/状态测试（在 frontend 下，Node 24）
npm run build && node --test tests/*.mjs

# 测试
PYTHONPATH=backend .venv/bin/python -m pytest -q
ZHIYI_INTEGRATION=1 PYTHONPATH=backend .venv/bin/python -m pytest -q

# 检索评测：参考 eval/README.md；只校验黄金集 / 真实 Embedding 运行（消耗平台额度，创建并清理临时资源）
PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval_v2.py
PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval_v2.py --run
# v1 基线保留命令
# 显式输出到新文件，避免覆盖保留的 v1 基线结果
PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval.py --run --output eval/results/retrieval_eval_v1_rerun.json
```
