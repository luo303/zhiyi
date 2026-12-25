# 知忆技术方案审核包

- 日期：2026-12-23
- 分支：`docs/team-implementation-specifications`
- 状态：已归档。架构负责人已于 2026-12-23 审核通过；设计已合并，T00–T02 已合并。本文是当时的审核记录，后续调整见各功能 Spec 和 README。

## 1. 本次交付范围

已为首期 F00–F14 编写技术方案和实现思路，普通开发者可从功能 Spec 获得目标、依赖、数据、接口、状态、权限、异常恢复和验收要求。规格批准后再生成具体文件级实施计划，不在审核前开发功能。

| 类别 | 文档 | 覆盖 |
| --- | --- | --- |
| 总入口 | [规格总索引](README.md) | 分类、阅读顺序、完成状态 |
| 总体 | [系统总体设计](00-overview/system-design.md) | 范围、架构、镜像、核心业务边界 |
| 团队 | [团队交付设计](00-overview/team-delivery-design.md) | F00–F14、并行边界、集成阶段 |
| 数据 | [共享数据模型](00-overview/data-model-design.md) | 表关系、约束、状态、迁移 |
| 任务 | [实施任务图](00-overview/implementation-task-map.md) | T00–T13、依赖与分发格式 |
| 平台 | [F00](10-platform/f00-shared-contracts-design.md)、[F01/F14](10-platform/f01-f14-infrastructure-deployment-design.md)、[F04](10-platform/f04-job-queue-design.md) | 契约、基础设施、部署、Worker |
| 核心 | [F02/F03](20-core-features/f02-f03-auth-courses-design.md)、[F05](20-core-features/f05-document-upload-design.md)、[F06](20-core-features/f06-parsing-indexing-design.md)、[F07](20-core-features/f07-retrieval-design.md)、[F08](20-core-features/f08-chat-citation-design.md)、[F11](20-core-features/f11-model-gateway-design.md) | 认证、课程、入库、检索、问答、BYOK |
| 学习 | [F09](30-learning-experience/f09-memory-design.md)、[F10](30-learning-experience/f10-review-quiz-design.md)、[F12](30-learning-experience/f12-adaptive-ui-design.md) | 记忆、复习、小测、智能界面 |
| 评测 | [评测协议](40-evaluation/evaluation-design.md)、[F13 实施](40-evaluation/f13-evaluation-implementation-design.md) | 数据、基线、运行器、报告 |

## 2. 建议审核顺序

1. **范围与红线**：总体设计第 2、6、7、9 节，确认产品边界没有改变。
2. **共享契约与数据**：F00 和共享数据模型，确认团队协作的 API、表、状态不会分叉。
3. **关键链路**：F05→F06→F07→F08，检查活动版本、索引发布、引用和断流一致性。
4. **学习闭环**：F09→F10→F12，检查记忆遗忘、卡片证据、FSRS 和答案隔离。
5. **交付与验收**：任务图、F01/F14、F13，确认人员分工、环境验证和评测纪律。

## 3. 已做出的架构决定

- 模块化 FastAPI + 独立 Worker，PG 事务性 Outbox + 租约任务，不引入微服务/Redis/Kafka。
- 每文档版本独立 ES 索引，课程活动别名 + owner/course/活动版本过滤；独立发布代次防止旧 Worker 覆盖。
- 默认 COURSE_ONLY；通用知识独立字段/区域，不进入课程引用和复习卡。
- 引用从 PG chunk/定位验证，模型不能伪造 URL、版本或 quote。
- 记忆分为事件/候选/ACTIVE；关闭开关后旧 Worker 不能生效。
- 小测答案仅在服务端，公开 quiz DTO 不包含正确选项/解释。
- BYOK 后端加密代理，密钥只写不回显；Embedding 固定部署级 BGE-M3/1024。
- 前端固定组件注册表，拒绝任意脚本和 HTML。
- 真实课件按软件测试、软件项目管理、EasyV 三个资料集隔离。

## 4. 审核时需要特别确认的取舍

- 文档替换：当时决定切换窗口暂停该文档新回答；2026-12-25 已改为无空窗顺序，见 F06/F05。
- 上传：完整上传 + 对象先写/DB 后提交 + 孤儿清理，不做分片上传。
- 切分：500/800/80 token 是待调参默认，不是已经测出的最优值。
- 记忆：明确指令自动生效，模型推断默认候选；掌握规则阈值是首版可调值。
- FSRS：库版本和公式必须实施时查官方文档/参考向量，未在本阶段手写或验证算法。
- 质量阈值：真实基线后确定；本阶段没有成绩/延迟/价格承诺。

## 5. 仍需实施验证或另行批准

| 事项 | 当前状态 | 是否阻塞平台/基础开发 |
| --- | --- | --- |
| 官方 ES 8.15.3 启动/认证/向量 API | T01 已在 ES 8.15.3 上探测；官方镜像干净环境待补跑 | 否 |
| 真实 PDF 文本层与定位 | 待 F06 成熟库解析 | 不阻塞软件测试 PPTX 开发 |
| SiliconFlow 实际响应/限流/费用 | 待授权真实联调 | 模型桩和配置模块可先行 |
| BYOK 具体供应商能力 | 用户配置后验证 | 适配器/安全测试可先行 |
| 真实评测题、证据和 Rubric | 待 F06 后标注、用户审核 | 不阻塞核心功能开发 |
| 付费模型调用和完整评测预算 | 未批准、未执行 | 仅阻塞正式质量结论 |
| 文件级开发计划与真实命令 | 计划已批准；T00–T02 已合并并验证 | 按计划推进 |

## 6. 审核通过后的动作

1. 架构负责人在规格中记录批准和必要修改。
2. 检查最终 diff、链接和敏感信息，在设计分支提交。
3. 经用户明确同意后推送 `docs/team-implementation-specifications`，由开发者在 GitHub 创建 PR。
4. 文件级计划位于 [团队实施计划入口](../plans/2026-12-23-team-implementation-roadmap.md)，已获批准；T00–T02 已合并，其余按功能分支推进。

本审核包不表示应用已经实现、基础设施已启动、模型已连接或质量指标已运行。
