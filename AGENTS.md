# AGENTS.md — 知忆开发指南

## 项目

知忆是实训/演示项目：以课程资料为事实边界，完成文档入库、混合检索问答和跨会话长期记忆，并按课程组织数据。

当前 MVP 已实现：注册登录、课程、文档上传（MinIO）、PDF/Markdown/PPTX/DOCX 解析、切分、平台内置 Embedding、PG 切片事实 + ES 混合索引、每课程多会话、BYOK 对话模型、SSE 流式回答、后端引用映射和 React 前端。

暂不包含：长期记忆、复习卡/小测、智能组件页面、OCR、文档版本/删除、持久化后台任务。

## 固定技术栈

- 后端：Python 3.12 + FastAPI；数据库访问使用 `psycopg` 原生 SQL。
- 业务数据库与文档事实数据库：PostgreSQL 16。迁移位于 `backend/migrations/`，使用 GoForge 风格的 `0001_name.up.sql` / `down.sql` 与最小迁移执行器；服务启动不自动迁移。
- 文档原文：MinIO。
- 检索：Elasticsearch 8.15 + IK 中文分词插件（`ik_max_word` / `ik_smart`），BM25 + 向量 + RRF 混合召回。
- Embedding：平台内置 SiliconFlow `BAAI/bge-m3`，1024 维，密钥只在 env。
- 对话模型：由用户在页面配置 BYOK，仅支持 OpenAI Chat Completions 协议；API Key 使用 Fernet 加密保存、不回显。
- 文档解析：`pypdf`、`python-pptx`、`python-docx`；扫描版 PDF / OCR 暂不支持。
- 前端：React 19 + TypeScript + Vite 8，位于 `frontend/`；其他技术选型在实现时记录到技术方案。

PostgreSQL 是业务与文档事实来源；Elasticsearch 索引可从 PostgreSQL 切片重建（需要重新调用 Embedding）；MinIO 存不可变原文。当前不做微服务拆分，不引入额外消息队列或向量数据库；不为实训项目提前建设生产级运维设施。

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
- 引用必须由后端映射到本次检索到的真实文档片段，不让模型编造来源。
- 课程证据不足时明确说明，不用通用知识冒充课程答案。
- 写操作必须留在所属用户/课程范围内；BYOK 密钥不写日志、不回显、不进入前端。
- 当前不实现长期记忆；会话消息只作为当前会话的上下文。

## 目录结构

```text
backend/app/main.py      # FastAPI 入口与路由装配
backend/app/api/         # HTTP 路由
backend/app/core/        # 配置、安全、依赖、归属校验
backend/app/clients/     # Embedding、LLM、Elasticsearch、MinIO
backend/app/db/          # 原生 SQL 连接与迁移执行器
backend/app/ingest/      # 解析、切分、入库流水线
backend/migrations/      # 原生 SQL 迁移（up/down）
backend/tests/           # 单元与集成测试
frontend/                # React + TypeScript + Vite
deploy/compose.infra.yml # PostgreSQL + Elasticsearch + MinIO
deploy/elasticsearch/    # 带 IK 的 Elasticsearch 镜像
courseware/              # 经授权的课件数据
docs/                    # 功能技术方案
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

# 测试
PYTHONPATH=backend .venv/bin/python -m pytest -q
ZHIYI_INTEGRATION=1 PYTHONPATH=backend .venv/bin/python -m pytest -q
```
