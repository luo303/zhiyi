# 记忆、复习与受约束智能界面 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现可查看/纠正/遗忘的长期学习记忆、有课程证据的复习卡/小测/FSRS 调度，以及固定组件注册表的完整学习界面。

**Architecture:** 学习事件不可变，模型候选经过服务端准入和开关/版本复核才成为 ACTIVE 记忆；复习日志、调度与学习事件在 PG 单事务中提交。前端只使用生成的 API 客户端和版本化白名单组件，业务实体通过授权 API 按 ID 获取。

**Tech Stack:** FastAPI、SQLAlchemy 2、Pydantic 2、pytest、维护中的 Python `fsrs` 库、React、TypeScript、Vite、Zod、Vitest、Testing Library、Playwright。

**Spec:** `docs/superpowers/specs/30-learning-experience/f09-memory-design.md`、`docs/superpowers/specs/30-learning-experience/f10-review-quiz-design.md`、`docs/superpowers/specs/30-learning-experience/f12-adaptive-ui-design.md`、`docs/superpowers/specs/30-learning-experience/learning-experience-design.md`。

## Global Constraints

- 只有 ACTIVE 记忆进入新上下文；课程事实仍只能来自活动 chunk，记忆/摘要/通用补充不是事实引用。
- capture 与 personalization 独立；关闭/纠正/遗忘必须立即影响下一次实际上下文，旧 Worker 不得重新生效。
- `REVIEW_NEED` 初版需同主题至少 2 道不同卡错误；`MASTERY` 至少 3 道不同卡正确且跨 2 个复习日；HARD 不作客观正确证据。
- 复习卡必须有合法 chunk/版本/quote；DRAFT 经用户确认才 ACTIVE；文档删除后 SOURCE_UNAVAILABLE，文档替换后 SOURCE_SUPERSEDED，只停用/重新生成，不做自动迁移。
- 小测公开 DTO/SSE/HTML/store 不包含 `correct_choice_id` 或 explanation；提交后才返回判分/解释。
- 写操作使用 CSRF 和 Header `Idempotency-Key`；复习提交锁 schedule，日志+调度+学习事件同一 PG 事务。
- FSRS 使用锁定维护中 Python 库并依据官方参考向量；不凭记忆手写未验证公式，不做小样本参数训练。
- 内容实质变化创建新卡并归档旧卡，不改写历史作答；仅错字修正可保留调度且 UI 明示。
- 智能界面固定 `type@version` 注册表，未知/非法/恶意块纯文本降级，不执行 HTML/JS/React/事件代码。
- 课程/通用回答分区域；通用区固定标注、无课程引用、不能制卡。
- 开发环境使用 Vite Dev Server，部署另行验收；密钥不进入前端 store/localStorage。
- 具体视觉方案在前端实施时先评审；页面美观不能代替业务正确性、键盘/移动和可访问性。

## Review Focus

- 已关闭记忆后旧 Worker 恢复可能重新激活候选：Task 1 必须在生效事务中复核设置版本和遗忘时间。
- 同一主题同名但不同课程不能被错误聚类：Task 1/2 的所有证据和规则必须带 owner/course。
- 复习幂等重试与真实新评价不同：Task 3 必须比较 key、请求体、日志数量和调度版本。
- 小测答案可能经序列化、OpenAPI 示例或 store 意外泄漏：Task 3/5 必须扫描网络与客户端初始状态。
- 恶意 UI data 可能通过危险 URL/raw HTML/伪造 ID 绕过白名单：Task 4/5 必须有注入与降级测试。

---

## 文件结构

```text
backend/app/domain/memory/{rules,context,summary}.py
backend/app/domain/review/{cards,scheduling}.py
backend/app/repositories/{memory,review}.py
backend/app/services/{memory,review,quizzes}.py
backend/app/api/v1/{memories,review,quizzes}.py
backend/app/worker/handlers/{extract_memory,summarize_conversation}.py
contracts/ui-blocks/v1/                 # 版本化 JSON Schema 与合法/非法示例
scripts/check_ui_contracts.py
frontend/src/api/generated/            # 只由 OpenAPI 生成
frontend/src/features/{auth,courses,documents,chat,memory,review,settings}/
frontend/src/blocks/{registry,schemas,fallback,components}/
frontend/tests/{unit,contract,e2e}/
```

### Task 1: F09 学习事件、记忆准入与滚动摘要

**Files:**
- Create: `backend/app/domain/memory/{rules,context,summary}.py`、`backend/app/schemas/memory.py`
- Create: `backend/app/repositories/memory.py`、`backend/app/services/memory.py`
- Create: `backend/app/api/v1/memories.py`
- Create: `backend/app/worker/handlers/{extract_memory,summarize_conversation}.py`
- Create: `migrations/versions/0009_learning_memory.py`
- Create: `backend/tests/unit/{test_memory_admission,test_memory_context,test_summary_coverage}.py`
- Create: `backend/tests/integration/{test_memory_correction,test_memory_worker_race,test_memory_isolation}.py`
- Create: `backend/tests/contract/test_memory_api.py`
- Modify: `backend/app/domain/chat/context.py`、`contracts/openapi.json`

**Interfaces:**
- Consumes: T03/T08 的 learning event 事务、消息完成状态、T04 learning profile。
- Produces: `append_learning_event(tx, event: NewLearningEvent) -> LearningEvent`；`MemoryService.correct/forget/list/get_settings/update_settings`；`load_personalization_context(user_id: UUID, course_id: UUID, evidence: RetrievalResult) -> PersonalizationContext`；`activate_candidate(claim: ClaimedTask, candidate_id: UUID) -> bool`；`update_summary(claim: ClaimedTask, conversation_id: UUID, previous_version: int) -> bool`。

- [ ] **Step 1: 写记忆类型、准入与读取失败测试**

明确偏好/目标可同步生效，闲聊/模型猜测不能成为 ACTIVE；来源事件归属、敏感信息、课程边界和 Schema 均校验。全局表达偏好仅在用户明确声明时跨课程；其他记忆按 owner/course/ACTIVE/主题过滤，关闭 personalization 后结果为空。测试重复事件、同主题多条误解、掌握单条、全局偏好 NULL 唯一和跨课程隔离。掌握阈值在 Task 2 与客观复习事件集成，本任务先定义规则输入。运行红测。

- [ ] **Step 2: 实现学习事件、候选、记忆迁移和服务**

按 F09 字段/状态/来源/版本创建表：`learning_events.dedup_key` 唯一；`memories` 使用稳定 `topic_id + assertion_key`，`MASTERY/REVIEW_NEED` 每主题一条，`MISCONCEPTION/偏好/目标` 按主题+断言唯一，全局记忆用 `NULLS NOT DISTINCT`；更新锁目标主题/断言。模型提炼使用固定任务幂等键 `source_event_id+extractor_profile`，候选只含白名单证据和有限 payload；非法 JSON/配置失效不阻塞回答。消息完成事务只追加事件，不让模型直接写记忆。

- [ ] **Step 3: 写纠正、遗忘和 Worker 竞态失败测试**

纠正创建新 ACTIVE、旧 SUPERSEDED，下一实际 `ModelContext` 使用新值；遗忘立即排除，旧 Worker 不能恢复。capture off 将 PENDING 候选 CANCELLED；在 Worker 已生成候选但未提交时关闭 capture/遗忘/纠正，生效事务检查 `memory_settings_version/settings_updated_at` 和来源状态，拒绝旧写入。跨用户/课程/同名主题零泄漏。

- [ ] **Step 4: 实现生效复核、API 和摘要**

`GET /courses/{id}/memories`、`GET/PATCH/DELETE /memories/{id}`、`GET/PATCH /courses/{id}/memory-settings` 均走服务权限/CSRF/幂等。摘要只覆盖连续完整消息，保存 through ID/version；提交要求会话未归档、连续性和前一 summary version 未变，否则重算/丢弃。摘要失败保留旧值且不阻塞问答，不作为课程事实。

- [ ] **Step 5: 运行真实状态/下一请求测试并提交**

运行 `.venv/bin/python -m pytest backend/tests/unit/test_memory_admission.py backend/tests/unit/test_memory_context.py backend/tests/unit/test_summary_coverage.py backend/tests/integration/test_memory_correction.py backend/tests/integration/test_memory_worker_race.py backend/tests/integration/test_memory_isolation.py backend/tests/contract/test_memory_api.py -q`，预期全绿。断言检查 PG 最终状态和下一请求 context，不只问模型“记得吗”。

```bash
git add backend migrations contracts
git commit -m "feat: manage evidence-based learning memory"
```

### Task 2: F10 有来源复习卡、小测与答案隔离

**Files:**
- Create: `backend/app/domain/review/cards.py`、`backend/app/schemas/review.py`
- Create: `backend/app/repositories/review.py`、`backend/app/services/{review,quizzes}.py`
- Create: `backend/app/api/v1/{review,quizzes}.py`
- Create: `migrations/versions/0010_review_cards_quizzes.py`
- Create: `backend/tests/unit/{test_card_validation,test_quiz_grading,test_review_memory_rules}.py`
- Create: `backend/tests/integration/{test_card_sources,test_quiz_attempts,test_card_editing}.py`
- Create: `backend/tests/contract/{test_quiz_public_dto,test_review_api}.py`
- Modify: `contracts/openapi.json`

**Interfaces:**
- Consumes: T07/T08/T09 的证据、课程回答分区、学习事件/记忆规则、T04 profile。
- Produces: `ReviewService.create_from_message/batch_drafts/activate/edit/archive/list`；`QuizService.get_public(quiz_id: UUID, user_id: UUID) -> PublicQuiz`；`QuizService.submit_attempt(quiz_id: UUID, user_id: UUID, answers: dict[str,str], idempotency_key: str) -> QuizAttemptResult`；`validate_sources(tx, owner_id, course_id, sources) -> list[ValidatedSource]`。

- [ ] **Step 1: 写卡片来源和草稿失败测试**

无引用、跨课程/用户、非活动版本、quote 不符、general_content、记忆/摘要来源、依赖不可见图像均拒绝。合法概念/对比/填空/单选保存 DRAFT；只有 activate 后才可到期，批量最多 20，部分失败逐项记录。同内容 hash 去重，不覆盖历史作答。先运行红测。

- [ ] **Step 2: 实现卡片、独立来源表和生成校验**

生成只读取 course_answer 和已验证引用，结构化输出检查题答一致、选项唯一正确答案、来源与解释支持；保存 generator 指纹而非密钥。`review_card_sources` 复合约束 card/chunk/version/quote；文档删除 Worker 将卡片 SOURCE_UNAVAILABLE，文档替换 Worker 将依赖旧版本的卡片 SOURCE_SUPERSEDED；仅支持重新生成，不做来源迁移。实质编辑创建新卡/归档旧卡，错字修正保留调度但 UI 明确。

- [ ] **Step 3: 写小测答案隔离和幂等失败测试**

`GET /quizzes/{id}` 只含 `id,ordinal,question_type,prompt,choices_json,source_citations`；扫描 OpenAPI/JSON/HTML/SSE/客户端 fixture，禁止 `correct_choice_id` 和 explanation。提交 Body `{answers}`、Header `Idempotency-Key`；服务端判分后返回分数/反馈/解释，同 key 同答案返回原结果，同 key 不同答案 409，不同尝试保留历史。先运行红测。

- [ ] **Step 4: 实现 quizzes/questions/sources/attempts 和规则反馈**

正确选项/解释只在 `quiz_questions` 服务端实体，公开 mapper 不使用通用 ORM dump。单选服务端判分，概念/填空仅自评；每次提交追加学习事件。按同主题不同卡阈值更新 REVIEW_NEED/MASTERY：2 道不同卡错误、3 道不同卡正确且跨 2 UTC 日；HARD 不算独立正确，非客观模型判分不改 MASTERY。

- [ ] **Step 5: 运行卡片/小测验证并提交**

运行 `.venv/bin/python -m pytest backend/tests/unit/test_card_validation.py backend/tests/unit/test_quiz_grading.py backend/tests/unit/test_review_memory_rules.py backend/tests/integration/test_card_sources.py backend/tests/integration/test_quiz_attempts.py backend/tests/integration/test_card_editing.py backend/tests/contract/test_quiz_public_dto.py backend/tests/contract/test_review_api.py -q`，预期全绿。

```bash
git add backend migrations contracts
git commit -m "feat: add sourced review cards and private quizzes"
```

### Task 3: FSRS 调度、事务提交与到期队列

**Files:**
- Create: `backend/app/domain/review/scheduling.py`
- Create: `backend/app/repositories/review_schedule.py`、`backend/app/services/review_schedule.py`
- Create: `migrations/versions/0011_review_schedules.py`
- Create: `backend/tests/unit/{test_fsrs_reference_vectors,test_review_queue}.py`
- Create: `backend/tests/integration/{test_review_submission,test_review_concurrency,test_schedule_source_unavailable}.py`
- Create: `backend/tests/fixtures/fsrs/reference_vectors.json`
- Modify: `pyproject.toml`、`requirements/`、`docs/superpowers/specs/30-learning-experience/f10-review-quiz-design.md`

**Interfaces:**
- Consumes: Task 2 ACTIVE 卡片、F09 learning event 事务、F00 固定 UTC。
- Produces: `schedule_review(previous: ScheduleSnapshot, rating: Literal["AGAIN","HARD","GOOD","EASY"], reviewed_at: datetime) -> ScheduleSnapshot`；`submit_review(user_id: UUID, card_id: UUID, submission: ReviewSubmission, idempotency_key: str) -> ReviewResult`；`get_review_queue(user_id: UUID, course_id: UUID, limit: int = 20, now: datetime) -> CursorPage[ReviewQueueItem]`。

- [ ] **Step 1: 核对 FSRS 官方文档并固化参考测试**

阅读所选 Python `fsrs` 官方文档，锁定版本、默认参数和 Rating/State 映射；从对应官方参考向量生成 `reference_vectors.json`（保存来源和版本，不自行编数）。覆盖新卡、四评分、重学、逾期、跨 UTC 日、固定时钟；断言完整 ScheduleSnapshot 而非只验证 due_at 改变。运行红测。若库不满足需求，先更新 F10 Spec，才按公开公式实现纯函数并逐例验证。

- [ ] **Step 2: 实现 FSRS adapter 和调度迁移**

保存 state/stability/difficulty/due_at/elapsed/scheduled days/learning_step/reps/lapses/fsrs_version/parameters/version；rating 直接传库，不叠加隐藏正误转换。概念/填空自评不设置客观 `response_correct`，单选由 Task 2 判分后仍只使用 rating 调度。

- [ ] **Step 3: 写重复、并发和事务回滚失败测试**

同 key 同提交返回原日志/调度，不再次推进；同 key 不同提交 409；两个并发不同 key 按行锁顺序产生两条真实日志，不丢更新；同 key 并发只一条。故障注入在 log/schedule/event 任一处失败，三者全部回滚。SOURCE_UNAVAILABLE/SOURCE_SUPERSEDED、归档课程/卡禁止新作答但保留历史。

- [ ] **Step 4: 实现提交事务和稳定队列**

提交时 `SELECT schedule FOR UPDATE`，使用注入 UTC 计算 next snapshot；同一事务追加不可变 review_log、更新 schedule/version、追加 learning_event。队列只含 ACTIVE、due_at<=now、来源仍为当前活动版本，排除 SOURCE_UNAVAILABLE/SOURCE_SUPERSEDED，按逾期、学习目标/主题、due_at、card_id 稳定排序，limit 默认 20、最大 100；页面显示真实剩余数。

- [ ] **Step 5: 运行参考/事务/模拟验证并提交**

运行 `.venv/bin/python -m pytest backend/tests/unit/test_fsrs_reference_vectors.py backend/tests/unit/test_review_queue.py backend/tests/integration/test_review_submission.py backend/tests/integration/test_review_concurrency.py backend/tests/integration/test_schedule_source_unavailable.py -q`，预期全绿。增加固定序列模拟，断言无 NaN/负间隔/异常堆积；报告版本/参数，不宣称学生记忆效果。

```bash
git add backend migrations pyproject.toml requirements docs/superpowers/specs/30-learning-experience/f10-review-quiz-design.md
git commit -m "feat: schedule idempotent evidence-based reviews"
```

### Task 4: F12 共享 UI Schema、白名单渲染与 SSE 客户端

**Files:**
- Create: `contracts/ui-blocks/v1/{answer,citation_list,comparison_table,key_points,quiz,review_card_preview,document_progress,learning_summary}.schema.json`
- Create: `contracts/ui-blocks/v1/examples/{valid,invalid}/`
- Create: `backend/app/schemas/ui_blocks.py`、`backend/app/services/ui_blocks.py`
- Create: `migrations/versions/0012_ui_blocks.py`
- Create: `frontend/{package.json,package-lock.json,tsconfig.json,vite.config.ts,index.html}`
- Create: `frontend/src/{main.tsx,app.tsx}`、`frontend/src/api/client.ts`
- Create: `frontend/src/blocks/{registry,schemas,fallback}.ts`、`frontend/src/blocks/components/*.tsx`
- Create: `frontend/src/features/chat/{sse.ts,messageReducer.ts}`
- Create: `frontend/tests/contract/{test_ui_schemas,test_openapi_generation}.test.ts`
- Create: `frontend/tests/unit/{test_block_registry,test_sse_reducer}.test.ts`
- Create: `backend/tests/contract/test_ui_block_validation.py`
- Create: `scripts/check_ui_contracts.py`

**Interfaces:**
- Consumes: T08 message/citation/SSE、T09/T10 实体 ID、F00 OpenAPI。
- Produces: `UiBlock<T>(block_id: UUID,type: BlockType,version: 1,data: T)`；`blockRegistry: Record<`${type}@${version}`, Component>`；`parseSseStream(stream: ReadableStream<Uint8Array>) -> AsyncIterator<SseEvent>`；`messageReducer(state: MessageState,event: SseEvent) -> MessageState`；后端 `validate_ui_block(message_id: UUID, block: UiBlock) -> ValidatedUiBlock`。

- [ ] **Step 1: 写八种块前后端共享失败测试**

每种 `type@1` 的合法、缺字段、额外字段、超长、未知枚举、错误 citation/owner、未知 type/version 均由同一 JSON Schema 示例驱动后端 Pydantic 与前端 Zod 测试。`comparison_table` 最大 5 列 12 行，`key_points` 最大 12 项；`quiz` 仅 `quiz_id`，`review_card_preview` 仅 `card_id`，`document_progress` 仅 `document_id`。先运行红测。

- [ ] **Step 2: 实现共享 Schema、后端保存和前端注册表**

`ui_blocks` 保存 message/owner/course/type/version/data/status/fallback_reason，同 message/block_id 幂等。业务块事实只来自已验证引用与实体；非法块丢弃、保留普通回答，记录 `UI_BLOCK_INVALID`。前端注册表由代码维护，模型不能添加组件/props 函数/style/事件/raw HTML/iframe/自动 URL。

- [ ] **Step 3: 写注入与 SSE reducer 失败测试**

注入 `<script>`、`javascript:`、data HTML、伪造 citation/course/card ID、重复 block_id、重复/乱序/缺 sequence、半个多字节字符、error 后 completed。期望纯文本降级、无脚本执行、非法块记录、缺号 GET 最终消息而不重复 POST。课程/通用 delta 分 section，通用区固定警示且不能制卡。

- [ ] **Step 4: 实现流式解析和幂等 reducer**

使用 TextDecoder stream 处理 UTF-8 分包，按 SSE 帧而非网络包解析；sequence 去重，缺号标不完整并触发最终 GET；block_id 幂等更新。组件只渲染安全文本/Markdown 子集，引用从当前消息已验证列表读取。UI 生成失败不将消息标失败。

- [ ] **Step 5: 运行前后端契约/安全测试并提交**

运行 `.venv/bin/python -m pytest backend/tests/contract/test_ui_block_validation.py -q && .venv/bin/python scripts/check_ui_contracts.py`，以及 `npm --prefix frontend test -- --run`（以实际 Vitest script 为准）和 `npm --prefix frontend run build`，预期全绿/构建成功。生成客户端只通过命令更新，不手改。

```bash
git add backend frontend contracts scripts migrations
git commit -m "feat: render validated adaptive learning blocks"
```

### Task 5: 完整学习工作台、BYOK 设置与浏览器验收

**Files:**
- Create: `frontend/src/features/{auth,courses,documents,chat,memory,review,settings}/*.tsx`
- Create: `frontend/src/components/{AppShell,Drawer,ErrorState,LoadingState}.tsx`
- Create: `frontend/tests/e2e/{course-chat,memory-review,model-settings,accessibility}.spec.ts`
- Create: `frontend/tests/contract/test_quiz_store_secrets.test.ts`
- Modify: `frontend/src/app.tsx`、`README.md`、`AGENTS.md`

**Interfaces:**
- Consumes: Task 1–4 API/组件、T04 model profiles、T05/T08/T09/T10 全业务入口。
- Produces: 登录/课程/文档/问答/引用/记忆/复习/小测/模型设置真实页面；普通 HTTP 操作与 SSE reducer 的集成；可复现 Playwright 浏览器验收。

- [ ] **Step 1: 先评审界面结构与交互状态**

依据 F12 固定桌面主区+可折叠侧栏、移动单栏抽屉，编写简短界面实施说明并交架构/用户审核视觉方向；普通回答为稳定主锚点，动态块在下方，不随 token 重排按钮。确认所有加载/空/失败/无模型/无资料/断流/取消状态后才开始页面代码。

- [ ] **Step 2: 写主要用户链路的失败浏览器测试**

Playwright 用真实业务后端与 fake provider：注册登录→建课→上传等待 ACTIVE→提问→打开固定引用；表达偏好→新会话→纠正→遗忘；从回答制卡→确认→复习→评价→到期状态；小测作答前 store/网络无答案，提交后显示反馈；替换密钥只写不回显。先运行红测。

- [ ] **Step 3: 实现按功能划分的页面和真实操作**

只使用生成客户端，不直访基础设施；Cookie/CSRF 由薄 client 统一处理。模型设置支持创建/替换/删除/主动测试/能力状态，不保存密钥到 localStorage；文档显示真实阶段/失败码而非虚假百分比；引用、卡片、小测、记忆按钮调用真实 API。通用补充独立展示且不能制卡。

- [ ] **Step 4: 写并修复移动/键盘/可访问性测试**

桌面与移动视口、键盘导航、引用/抽屉焦点返回、Esc、文本缩放、长表格/代码/引用、不只靠颜色、流式区域适当 aria-live 且不按 token 打断。危险链接/HTML/未知组件降级保留普通回答。失败时按测试证据修复，不跳过断言。

- [ ] **Step 5: 运行 G3 全量验证并更新真实命令**

运行前端全量测试、构建、Playwright，后端全量测试与 OpenAPI/UI Schema drift；预期全绿。README/AGENTS 记录实际 `npm --prefix frontend ci`、开发、测试、构建及后端/Worker 命令；区分 fake provider 浏览器验收和真实模型 `NOT_RUN`。保存桌面/移动结果和未覆盖项。

- [ ] **Step 6: 提交**

```bash
git add frontend README.md AGENTS.md
git commit -m "feat: deliver the course learning workspace"
```
