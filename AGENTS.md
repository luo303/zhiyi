# AGENTS.md — 知忆开发指南

## 项目

知忆是实训/演示项目：以课程资料为事实边界，完成文档入库、混合检索问答和跨会话长期记忆，并按课程组织数据。

核心链路只有四条：

1. 上传文档 → 解析 → 切分 → 向量化 → 入库（PostgreSQL / Elasticsearch）。
2. 提问 → 按课程做 BM25 + 向量混合检索 → 证据 → 带引用回答。
3. 跨会话长期记忆：保存、检索、纠正、遗忘。
4. 课程：课程内管理文档、对话和记忆。

## 固定技术栈

- 后端：Python 3.12 + FastAPI。
- 业务数据库与文档事实数据库：PostgreSQL 16（pgvector 镜像）。
- 文档原文：MinIO。
- 检索：Elasticsearch 8.15（BM25 + 向量），中文分词使用 IK 插件（`analysis-ik`）；镜像由 `deploy/elasticsearch/Dockerfile` 构建。
- 本地基础设施由 `deploy/compose.infra.yml` 启动，应用直接运行在宿主机。
- 解析、切分、Embedding、LLM、前端等其他技术在实际开发时选型，并把结论写进对应技术方案文档。

PostgreSQL 是业务与文档事实来源；Elasticsearch 索引可重建；MinIO 存不可变原文。当前不做微服务拆分，不引入额外消息队列或向量数据库；不为实训项目提前建设生产级运维设施。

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
- 记忆要有类型、来源和状态；用户纠正或遗忘后，下一次上下文立即生效。

## 目录结构

```text
backend/app/main.py      # FastAPI 入口
backend/app/core/        # 配置与共享基础设施
backend/app/api/         # HTTP 路由
backend/tests/           # 必要测试
deploy/compose.infra.yml # PostgreSQL + Elasticsearch + MinIO
deploy/elasticsearch/    # 带 IK 中文分词的 Elasticsearch 镜像
courseware/              # 经授权的课件数据
docs/                    # 功能技术方案（实现后添加）
```

功能模块按业务创建（如 `courses/`、`documents/`、`retrieval/`、`chat/`、`memory/`），不预先创建空目录。

## 常用命令

```bash
# 安装依赖
uv venv .venv --seed
uv pip install -r requirements.txt

# 启动基础设施
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env build elasticsearch
docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env up -d

# 启动 API
.venv/bin/python -m uvicorn app.main:app --app-dir backend --reload

# 测试
.venv/bin/python -m pytest -q
```
