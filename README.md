# 知忆（ZhiYi）

以课程资料为事实边界的课程问答助手，实训/演示项目。

> **当前状态（2026-12-25）：MVP 已实现并验证。** 已打通注册登录、课程、文档上传到 MinIO、PDF/Markdown/PPTX/DOCX 解析、切分、平台内置 Embedding、PostgreSQL 切片事实与 Elasticsearch 混合检索、每课程多会话、BYOK 对话模型、SSE 流式回答、引用映射和 React 前端。
>
> 暂不包含：长期记忆、复习卡/小测、智能组件页面、OCR、文档版本与删除、持久化后台任务。

## 已实现功能

- **账号**：邮箱 + 密码注册/登录，Argon2id 密码哈希，JWT Bearer 会话。
- **课程**：创建、列表、详情，用户之间严格隔离。
- **文档入库**：上传原文到 MinIO → 解析 → 切分 → 平台内置 Embedding（SiliconFlow `BAAI/bge-m3`）→ 切片写入 PostgreSQL、全文与向量写入 Elasticsearch。
- **解析格式**：PDF（文本型，不含 OCR）、Markdown、PPTX、DOCX；失败文档可重试。
- **问答**：每个课程可有多个会话；每次提问按课程做 BM25 + 向量混合召回（RRF 融合），由用户自己配置的 OpenAI 兼容对话模型生成回答。
- **引用与流式输出**：SSE 流式返回 token；回答中的 `[n]` 由后端映射到本次检索到的真实切片；对话页展示引用资料和片段摘要。
- **BYOK 对话模型**：用户在“模型设置”中填写 OpenAI Chat Completions 兼容接口、模型和 API Key；Key 使用 Fernet 加密保存在服务端，接口不回显。
- **前端**：React + TypeScript + Vite；登录/注册、课程列表、课程详情（文档 + 问答）、模型设置。

## 技术栈

| 层 | 选型 |
| --- | --- |
| 后端 | Python 3.12 + FastAPI，`psycopg` 原生 SQL |
| 数据库 | PostgreSQL 16；迁移为手写 SQL（参考 GoForge 的 up/down 迁移设计） |
| 文档原文 | MinIO |
| 检索 | Elasticsearch 8.15 + 官方 IK 中文分词（BM25 + dense vector + RRF） |
| Embedding | 平台内置 SiliconFlow `BAAI/bge-m3`，1024 维 |
| 对话模型 | 用户 BYOK，OpenAI Chat Completions 协议 |
| 文档解析 | `pypdf`、`python-pptx`、`python-docx`；Markdown 按 UTF-8 读取 |
| 前端 | React 19 + TypeScript + Vite 8，无 UI 框架 |
| 异步 | FastAPI `BackgroundTasks`（仅 MVP 演示使用，非持久化队列） |
| 测试 | pytest + FastAPI TestClient；集成测试用假 Embedding/LLM，不消耗外部模型额度 |

PostgreSQL 是业务记录和文档切片的来源；Elasticsearch 是可重建的派生检索索引；MinIO 保存原文。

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
    subgraph qa[课程问答]
        Q[提问] --> R[混合召回<br/>BM25 ∥ 向量 → RRF]
        ESG -->|按课程过滤| R
        R --> CTX[证据与引用映射]
        CTX --> LLM[用户 BYOK<br/>OpenAI 兼容模型]
        LLM --> S[SSE 流式回答 + 引用]
    end
```

## 项目结构

```text
.
├── backend/
│   ├── app/
│   │   ├── api/        # HTTP 路由（auth/courses/documents/model-settings/chat）
│   │   ├── clients/    # Embedding、对话模型、Elasticsearch、MinIO 客户端
│   │   ├── core/       # 配置、JWT/密钥、权限与归属校验
│   │   ├── db/         # PostgreSQL 连接与原生 SQL 迁移执行器
│   │   ├── ingest/     # 解析、切分、入库流水线
│   │   └── main.py
│   ├── migrations/     # 0001_name.up.sql / down.sql
│   └── tests/
├── frontend/
│   └── src/pages/      # 登录注册、课程、课程详情、模型设置
├── deploy/
│   ├── compose.infra.yml
│   └── elasticsearch/  # Elasticsearch + IK Dockerfile
├── courseware/         # 经授权的课件样例
├── docs/               # 功能技术方案（如 mvp.md）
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

# 5. 启动 API
.venv/bin/python -m uvicorn app.main:app --app-dir backend --reload

# 6. 另开终端启动前端
cd frontend && npm install && npm run dev
```

打开 http://localhost:5173。首次使用时：注册 → 创建课程 → 上传文档 → 在“模型设置”配置自己的对话模型 → 回到课程提问。

现有 `.env` 中的旧配置项会被忽略。`APP_SECRET_KEY` 同时用于 JWT 签名和 BYOK 密钥加密；修改它会导致已保存的对话模型 Key 无法解密，需要在页面重新配置。

## BYOK 对话模型

- 平台内置 Embedding，不需要用户配置；对话模型由用户自行填写。
- 支持的协议是 OpenAI **Chat Completions**：接口地址可以填 Base URL（如 `https://host/v2`）或完整 `/chat/completions` 地址。
- MVP 不接受 `/responses` 地址；`/v1/responses` 这类地址会在保存或发送时被拒绝并给出提示。
- API Key 以 Fernet 密文保存在 PostgreSQL，响应、日志和前端页面都不回显。
- 每个用户保留一份当前配置；修改模型/地址时可留空 API Key 以沿用旧 Key。

## 数据库迁移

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

# 前端类型检查和生产构建
cd frontend && npm run build
```

集成测试用假的 Embedding 和 LLM 替身，不会调用真实模型额度。

### Elasticsearch 中文分词

`deploy/elasticsearch/Dockerfile` 基于官方 Elasticsearch 8.15.3 镜像，构建时安装 IK 中文分词插件（`analysis-ik`），最终镜像名为 `elasticsearch:8.15.3-IK`。索引 mapping 使用 `ik_max_word` 索引、`ik_smart` 查询。修改 Dockerfile 后重新执行 `docker compose ... build elasticsearch` 和 `up -d` 即可重建容器。

## 已知限制（MVP）

- 不支持扫描版 PDF / OCR；解析不到文本会标记失败。
- 文档处理在 API 进程的 `BackgroundTasks` 中执行；进程处理中被重启时，文档可能停留在“处理中”，没有自动恢复。
- 每个用户只保存一份对话模型配置，没有多模型 Profile。
- 尚未实现长期记忆、复习卡、智能组件页面、文档删除/版本管理、课程删除、会话删除。
- 前端目前通过 Vite 开发代理访问 API；生产部署所需的静态文件服务/反向代理尚未配置。

## 开发规范

开发规范、提交要求和技术方案文档规则见 [AGENTS.md](AGENTS.md)；MVP 的技术方案见 [docs/mvp.md](docs/mvp.md)。

## 课件资料

`courseware/` 保存用户授权随项目保存的真实课件，三组资料相互独立，来源、文件清单与哈希见各目录的 `manifest.json`。
