# 知忆技术规格总索引

> 规格已获批准；T00–T04 已合并并验证，T05 文档上传已在 `feature/f05-document-upload` 功能分支实现并通过受控测试（待 PR 合并；文档解析/索引与真实模型调用 `NOT_RUN`），其余功能尚未实现。每份规格经架构负责人审核后方可作为对应功能开发依据；当前状态以 [README](../../../README.md) 为准。

**架构审核入口：[REVIEW.md](REVIEW.md)**。

**文件级实施计划：[团队实施计划入口](../plans/2026-12-23-team-implementation-roadmap.md)**。

## 阅读顺序

1. 项目负责人先读 `00-overview/` 的范围、架构与交付阶段。
2. 所有开发者先读 `10-platform/f00-shared-contracts-design.md`，再读所负责的功能规格。
3. 实施前阅读对应验收方案；若发现冲突，先修改并审核 Spec，不自行选择一种解释。
4. 实施任务与文件级步骤在规格审核后另建，不与架构规格混放。

## 目录约定

| 目录 | 内容 | 主要读者 |
| --- | --- | --- |
| `00-overview/` | 总体架构、范围、团队功能地图和交付阶段 | 架构师、负责人、全员 |
| `10-platform/` | 共享契约、基础设施、持久任务、部署 | 平台、后端、Worker |
| `20-core-features/` | 认证、课程、文档、检索、问答、模型接入 | 后端、前端、检索 |
| `30-learning-experience/` | 记忆、复习、小测、智能界面 | 学习功能、前端 |
| `40-evaluation/` | 数据集、基线、评测运行器、报告 | 评测、架构、全员 |

文档使用稳定的功能编号 `F00–F14`，文件路径可调整，编号与权威契约不得随意改变。

## 00 总体与团队交付

- [系统总体设计](00-overview/system-design.md)：产品范围、核心架构、镜像约束与跨模块原则。
- [团队交付设计](00-overview/team-delivery-design.md)：功能地图、依赖、并行边界与 G0–G4 交付门。
- [共享数据模型与迁移](00-overview/data-model-design.md)：实体关系、所有权、状态唯一来源与迁移顺序。
- [实施任务图](00-overview/implementation-task-map.md)：任务依赖、团队并行拆分与统一交付格式。

## 10 平台与共享能力

- [F00 共享工程与 API 契约](10-platform/f00-shared-contracts-design.md)
- [F01/F14 基础设施、运行与部署](10-platform/f01-f14-infrastructure-deployment-design.md)
- [F04 PostgreSQL 持久任务与恢复](10-platform/f04-job-queue-design.md)

## 20 核心功能

- [F02/F03 认证、课程与学习设置](20-core-features/f02-f03-auth-courses-design.md)
- [F05 文档上传与版本管理](20-core-features/f05-document-upload-design.md)
- [F06 解析、切分与索引发布](20-core-features/f06-parsing-indexing-design.md)
- [F07 混合检索与证据选择](20-core-features/f07-retrieval-design.md)
- [F08 会话、问答、引用与 SSE](20-core-features/f08-chat-citation-design.md)
- [F11 Embedding 与 BYOK](20-core-features/f11-model-gateway-design.md)

## 30 学习体验

- [长期记忆、复习与智能界面总体设计](30-learning-experience/learning-experience-design.md)
- [F09 长期学习记忆与滚动摘要](30-learning-experience/f09-memory-design.md)
- [F10 复习卡、小测与 FSRS](30-learning-experience/f10-review-quiz-design.md)
- [F12 智能界面与固定组件协议](30-learning-experience/f12-adaptive-ui-design.md)

## 40 评测与验收

- [评测设计](40-evaluation/evaluation-design.md)：指标、基线、评分纪律与运行器。
- [F13 评测数据、运行器与报告实施](40-evaluation/f13-evaluation-implementation-design.md)：标注 Schema、真实课件覆盖与运行器契约。

## 文档变更要求

- 修改路径时同步修正本索引、README、AGENTS 和互相引用的链接。
- 功能规格只保留一份权威定义，不复制另一份“简版”造成漂移。
- 状态区分：`待架构审核`、`已批准待开发`、`开发中`、`已验证`、`暂缓`。
- 规格存在不代表功能已实现；未运行的测试和指标必须标为 `NOT_RUN`。
