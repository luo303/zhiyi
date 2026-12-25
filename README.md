# 知忆（ZhiYi）

以课程资料为事实边界的问答与长期学习记忆系统，实训/演示项目。

> **当前状态：** 项目结构已重置为最小骨架，仅包含 FastAPI 入口、`/health` 以及 PostgreSQL / Elasticsearch / MinIO 的本地 Compose 配置。文档入库、混合检索、问答引用、长期记忆和课程业务尚未开始实现。
>
> 旧的实现、规格/计划文档和评测框架已经删除，需要追溯时可查看 Git 历史。

## 核心范围

- **文档入库**：上传文档 → 解析 → 切分 → 向量化 → 入库，全文与向量进入检索索引。
- **课程问答**：每次提问按课程做混合检索（BM25 + 向量），拼接证据后生成带引用的回答。
- **长期记忆**：跨会话保存学习偏好、目标、疑问等记忆，支持检索、纠正与遗忘。
- **课程**：按课程组织文档、对话与记忆，所有数据按用户/课程隔离。

## 技术栈

| 层 | 技术 |
| --- | --- |
| 后端 | Python 3.12 + FastAPI |
| 业务数据库与文档事实数据库 | PostgreSQL 16（pgvector 镜像） |
| 文档原文存储 | MinIO |
| 检索 | Elasticsearch 8.15（BM25 + 向量混合检索，IK 中文分词） |
| 解析、切分、Embedding、LLM、前端 | 实现时再选型，并写入对应技术方案文档 |

PostgreSQL 是业务和文档事实的来源，保存用户、课程、文档元数据、切分文本、对话与记忆；Elasticsearch 是可重建的派生检索索引；MinIO 保存不可变原文。

## 核心链路

```mermaid
flowchart LR
    subgraph ingest[文档入库]
        A[上传文档] --> B[(MinIO 原文)]
        B --> C[解析]
        C --> D[切分]
        D --> E[(PostgreSQL<br/>文档与切分)]
        D --> F[向量化]
        F --> G[(Elasticsearch<br/>BM25 + 向量索引)]
    end

    subgraph qa[问答与记忆]
        Q[提问] --> R[按课程混合检索]
        G --> R
        R --> CTX[证据与引用上下文]
        MEM[(PostgreSQL<br/>长期记忆)] --> CTX
        CTX --> LLM[LLM 回答]
        LLM --> MEM
    end
```

## 项目结构

```text
.
├── backend/
│   ├── app/
│   │   ├── main.py          # FastAPI 入口
│   │   ├── core/config.py   # 配置加载
│   │   └── api/health.py    # 健康检查
│   └── tests/
├── courseware/              # 经授权随项目保存的真实课件
├── deploy/compose.infra.yml # PostgreSQL + Elasticsearch + MinIO
├── deploy/elasticsearch/    # 带 IK 中文分词的 ES 镜像
├── AGENTS.md                # 开发规范
├── requirements.txt
└── .env.example
```

后续按功能新增 `courses/`、`documents/`、`retrieval/`、`chat/`、`memory/` 等模块；不预先创建空目录。

## 本地启动

前置要求：Python 3.12、[uv](https://docs.astral.sh/uv/)、Docker 与 Docker Compose。以下命令均从仓库根目录执行。

```bash
# 安装后端依赖
uv venv .venv --seed
uv pip install -r requirements.txt

# 准备配置，填写 POSTGRES_PASSWORD、ELASTICSEARCH_PASSWORD、MINIO_ACCESS_KEY / MINIO_SECRET_KEY
cp .env.example .env

# 构建带 IK 中文分词插件的 Elasticsearch 镜像
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env build elasticsearch

# 首次缺少 PostgreSQL / MinIO 镜像时先拉取，然后启动基础设施
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env pull --policy always postgres minio
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env up -d

# 启动 API（开发热更新）
.venv/bin/python -m uvicorn app.main:app --app-dir backend --reload

# 验证
curl --fail http://127.0.0.1:8000/health
```

当前还没有数据库表和迁移；后续实现业务功能时再引入。

停止基础设施（保留数据卷）：

```bash
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env stop
```

运行测试：

```bash
.venv/bin/python -m pytest -q
```

### Elasticsearch 中文分词

`deploy/elasticsearch/Dockerfile` 基于官方 Elasticsearch 8.15.3 镜像，构建时安装 IK 中文分词插件（`analysis-ik`），最终镜像名为 `elasticsearch:8.15.3-IK`。索引 mapping 可使用 `ik_smart` / `ik_max_word` analyzer。修改 Dockerfile 后重新执行 `docker compose ... build elasticsearch` 和 `up -d` 即可重建容器。

## 技术方案文档

每个重要功能实现后，在 `docs/` 下补充一份简短技术方案，说明核心链路、关键取舍并尽量配流程图/时序图（Mermaid 优先），便于人工审核。开发规范见 [AGENTS.md](AGENTS.md)。

## 课件资料

`courseware/` 保存用户授权随项目保存的真实课件，三组资料相互独立，来源、文件清单与哈希见各目录的 `manifest.json`。
