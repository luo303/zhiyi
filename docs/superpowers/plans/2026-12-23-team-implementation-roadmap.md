# 知忆团队实施计划入口

- 状态：文件级计划；T00–T04 已合并，T05 文档上传在 `feature/f05-document-upload` 功能分支实现并验证待合并（解析/索引与真实模型调用 `NOT_RUN`），其余功能尚未开始
- 日期：2026-12-23
- 设计分支（已合并）：`docs/team-implementation-specifications`
- 实施方法：各计划由执行者使用 `superpowers:subagent-driven-development`（推荐）或 `superpowers:executing-plans` 执行，不在本阶段执行

## 1. 使用边界

本目录把已批准的 F00–F14 规格展开为任务、文件、接口、测试和验收证据。它不等于功能已实现，也不批准启动真实模型调用、付费评测、课程数据外传或修改已有 `mindos-*` 资源。

**设计分支和 T00–T02 已合并；后续从最新 `main` 创建功能分支。** 计划批准后按顺序实施，不表示允许直接在 `main` 提交代码。

所有任务统一遵守：

- Python 3.12、FastAPI、SQLAlchemy 2、Alembic、Pydantic 2；React、TypeScript、Vite。
- 后端模块化单体 + 独立 Worker；PostgreSQL 为事实源，ES 为可重建派生索引，MinIO 保存原文。
- 基础设施仅使用规格锁定镜像/官方 digest 并设置 `pull_policy: never`；新环境首次显式 `docker compose pull --policy always`，不拉取或替换其他版本。本机已有预置 ES 镜像可用 ignored `.env` 覆盖。
- 开发仅容器化基础设施；FastAPI、Worker、Vite 在开发环境运行。完整部署另行验收。
- 不引入 Redis、Kafka、微服务、另一向量数据库、OCR 或模型推理镜像。
- 所有写操作服务端鉴权、CSRF、幂等和归属验证；非本人资源默认 404。
- 默认 `COURSE_ONLY`；通用补充独立保存/展示，不能作为课程引用或复习依据。
- 文档只有完整发布后才 `ACTIVE`；PG 活动版本集合是 ES 查询的强制闸门。
- 业务记录、Outbox/任务和审计在同一 PG 数据库事务；Worker 至少一次执行，提交前验证租约与 generation。
- 密钥只写不回显，不进入日志、trace、任务 payload、localStorage 或 Git。
- 测试使用独立知忆资源；清理前验证 Compose project、数据库、Bucket 和索引前缀，禁止操作 `mindos-*`。
- 设计偏离必须先更新对应 Spec 并交架构审核；实施选择不得反向改写已确认业务规则。
- 每个任务先写失败测试并运行，再实现最小代码，再运行通过测试；保留红绿结果。
- 每个独立任务一个功能分支；本分支检查 diff、测试、提交、推送，由开发者本人创建 PR 和合并。
- README 和 AGENTS 只记录实际存在的功能、实际执行过的命令和真实结果；未运行标 `NOT_RUN`。
- 付费模型调用、正式评测、真实数据使用范围与预算仍须单独批准。

## 2. 计划索引与依赖

| 阶段 | 计划 | 任务 | 前置 | 集成结果 |
| --- | --- | --- | --- | --- |
| 平台启动 | [平台骨架与基础设施](2026-12-23-platform-foundation.md) | T00–T03 | T00–T02 已合并 | G0：配置、认证课程、PG/ES/MinIO、迁移和持久任务可测试 |
| 模型接入 | [Embedding 与 BYOK 网关](2026-12-23-model-gateway.md) | T04 | T00、T02；Worker 集成需 T03 | 安全加密配置、模型桩和受控真实能力探测入口 |
| 资料入库 | [文档上传、解析与索引发布](2026-12-23-document-ingestion.md) | T05–T06 | T02–T04 | G1：四格式入库、崩溃恢复、活动版本和删除一致 |
| 检索问答 | [混合检索、问答、引用与 SSE](2026-12-23-retrieval-chat.md) | T07–T08 | T04、T06 | G2：课程内检索、可验证引用、拒答与断流恢复 |
| 学习体验 | [记忆、复习与受约束界面](2026-12-23-learning-experience.md) | T09–T11 | T03、T08 | G3：记忆可纠正遗忘、复习可追溯、组件安全降级 |
| 评测验收 | [离线评测与完整部署](2026-12-23-evaluation-deployment.md) | T12–T13 | T06 起按层接入；完整验收需 T00–T11 | G4：可审计基线/消融、完整部署和限制报告 |

T04 可与 T03 按已冻结的 Worker 接口并行开发，最终集成测试必须在 T03 合并后运行。T12 的无模型 Schema、校验器和 oracle/null 工具可提前开发，但真实课程标注必须等待真实解析和稳定 chunk，不得先凭印象生成金标准。

## 3. 共享文件所有权

| 所有者 | 文件/目录 | 协调规则 |
| --- | --- | --- |
| 平台负责人 | `migrations/`、`backend/app/core/`、`backend/app/db/`、`backend/tests/conftest.py` | 单一 Alembic 历史；功能只追加迁移，不改已合并基线 |
| 契约负责人 | `backend/app/schemas/`、`contracts/`、`frontend/src/api/generated/` | OpenAPI/JSON Schema 单一来源；改动需同步生成与契约测试 |
| 身份负责人 | `backend/app/{domain,services,repositories,api/v1}/{identity,courses}` | 统一 `AuthenticatedUser`、`CourseContext` 和所有权加载 |
| Worker 负责人 | `backend/app/worker/`、`backend/app/services/jobs.py` | handler 白名单、租约、提交闸门和恢复协议 |
| 文档负责人 | `backend/app/{domain,services,adapters,api/v1}/{documents,ingestion}` | 稳定 chunk ID、文档状态、索引发布和清理 |
| 模型负责人 | `backend/app/{adapters,services,schemas}/models/` | 密钥边界、适配器协议、SSRF 和异常映射 |
| 检索问答负责人 | `backend/app/{domain,services,repositories,api/v1}/{retrieval,chat}` | RRF、引用、SSE 和消息完成事务 |
| 学习负责人 | `backend/app/{domain,services,api/v1}/{memory,review}` | 记忆准入、FSRS 事务和答案隔离 |
| 前端负责人 | `frontend/src/{features,blocks,components}` | 只使用生成客户端和固定注册表，不复制后端权限判断 |
| 评测负责人 | `evaluation/{runners,schemas,fixtures,reports}` | 通过真实业务入口；数据、配置、逐例结果可审计 |

不同 PR 必须修改同一共享文件时，由架构负责人指定串行顺序。不得通过复制一份近似模型、在路由中绕过服务层或手工修改生成文件来规避协调。

## 4. 功能分支与提交

每个 `Task` 是默认功能分支/PR 边界。一个任务内的多个提交按“测试与最小实现”逻辑拆分；不可独立验收的文档、脚手架和配置不另开 PR。

```text
T00 feature/f00-app-skeleton
T01 feature/f01-infrastructure
T02 feature/f02-auth-courses
T03 feature/f04-job-queue
T04 feature/f11-model-gateway
T05 feature/f05-document-upload
T06 feature/f06-ingestion
T07 feature/f07-retrieval
T08 feature/f08-chat-citations
T09 feature/f09-memory
T10 feature/f10-review
T11 feature/f12-adaptive-ui
T12 feature/f13-evaluation
T13 feature/f14-deployment-acceptance
```

分支从最新 `main` 创建。若因并行需要尚未合并的依赖，只能在架构负责人明确批准后基于指定依赖分支临时开发，合并前 rebase 到最新 `main` 并重跑集成测试；不能把临时依赖分支状态冒充已集成。

每个 PR 附：Spec/计划版本、实现摘要、测试命令和真实输出、红绿/故障注入证据、数据与模型调用范围、配置/迁移变更、未覆盖项、README/Spec 更新。助手不代开发者创建 PR、合并或推送 `main`，除非用户另行明确授权。

## 5. 统一验收流程

每个任务在提交前执行自身列出的聚焦测试；每个阶段合并后执行以下完整门禁，具体命令必须来自当时 README 已验证命令，不预先虚构通过结果：

1. 后端全量单元、契约和集成测试，前端全量测试与构建。
2. 空知忆环境迁移、基础依赖健康、重复启动与资源隔离。
3. 本阶段异常/并发/故障注入矩阵，而非仅成功样例。
4. OpenAPI、JSON Schema、SSE 与生成客户端一致；非法 Schema 拒绝。
5. 秘密扫描、Git diff、临时文件和原始课件哈希检查。
6. README/AGENTS 的真实命令、当前状态和未覆盖项更新。
7. 将结果链接到 G0–G4 验收记录；测试没运行写 `NOT_RUN`，没通过不得标完成。

## 6. 审核重点

1. 任务接口是否足以让不同成员并行而不重新解释共享契约。
2. 所有 PG/ES/MinIO/模型外部副作用是否有失败、重复和恢复测试。
3. 前端是否使用同一份 OpenAPI/UI Schema，小测答案和密钥是否绝不提前下发。
4. 真实课件是否仅在解析后标注，软件测试、软件项目管理和 EasyV 是否严格隔离。
5. 付费模型、全量评测和完整部署是否仍有独立批准与验收门。
