# 混合检索、问答、引用与 SSE Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在当前用户/课程/活动版本内提供 BM25+向量+RRF 检索、可验证引用、严格分区的课程/通用回答和可恢复 SSE 消息链路。

**Architecture:** 检索服务显式接收服务端生成的 owner/course/活动版本上下文，两路召回由应用层确定性 RRF 融合。问答由 **API 进程直接调用模型并流式输出**，不进入 Worker 生成队列；模型正文使用本次检索编号 `[n]`，服务端只映射有效编号；PG 保存最终消息、引用和 trace，Worker 只做超时恢复。

**Tech Stack:** FastAPI、SQLAlchemy 2、Elasticsearch 8.15.3、Pydantic 2、SSE、pytest、T04 GenerationProvider 测试桩、T06 活动版本闸门。

**Spec:** `docs/superpowers/specs/20-core-features/f07-retrieval-design.md`、`docs/superpowers/specs/20-core-features/f08-chat-citation-design.md`、`docs/superpowers/specs/20-core-features/f11-model-gateway-design.md`、`docs/superpowers/specs/10-platform/f04-job-queue-design.md`。

## Global Constraints

- owner_id/course_id/active_version_ids 只能由服务端产生；跨用户/课程/版本/未发布索引不得返回证据。
- BM25 与向量各默认 top 40；RRF `Σ 1/(60+rank)`，rank 从 1 开始；最终默认 top 8 并受 token 预算限制。
- 记忆、摘要、通用模型知识不能成为课程证据；默认 `COURSE_ONLY`。
- 通用模式由用户显式开启，`content` 与 `general_content` 分字段保存，通用补充无课程引用、不能制卡。
- 课程无活动文档/无候选/索引不一致分别返回明确状态，不静默搜索其他索引或用常识补齐课程答案。
- 引用编号必须属于本次检索候选、当前课程/活动版本；模型不能输出 URL、页码或 locator；locator 由 PG 提供。首版不做逐句 quote 校验，也不计算 UTF-16 偏移。
- 服务端解析正文 `[n]` 并映射；无效编号不进入引用列表，最终落库/GET 正文中清理；编号在消息内去重。
- 首次问答请求返回 SSE；处理中重复请求返回 202 JSON 当前状态，已终结重复请求返回 200 JSON 最终结果，不重复模型调用。
- SSE `id=message_id:sequence`、`protocol_version=1`，消息内 sequence 严格递增；心跳不占业务序号。
- 断流中止生成并标 CANCELLED/FAILED；不承诺 token 续传；按消息 ID 查询最终状态；超时 PROCESSING 由恢复任务标 INTERRUPTED。
- 输出截断使用 `status=FAILED,failure_code=OUTPUT_TRUNCATED`；绝不发送 completed success。
- 课程正文流与可选 UI 块独立；本任务只保存 UI 候选占位，完整组件在 T11 实现。

## Review Focus

- ES alias 错误但 PG 活动版本过滤正确时仍必须不泄漏：Task 1 必须构造故意错 alias 的负例。
- 引用编号映射与清理：Task 3 必须测试无效编号、重复编号、跨课程/版本编号和最终文本清理，不再计算 UTF-16 偏移。
- 网络包边界不等于 SSE 事件边界：Task 4 必须拆在多字节字符、CRLF 和 JSON 内部。
- 客户端重试可能产生重复扣费/消息：Task 2/4 必须记录 fake provider 调用次数并测试并发；API 进程直连，不依赖 Worker 生成。
- 通用补充可能在资料不足时伪装成课程答案：Task 3 必须检查字段、引用、SSE section 和后续制卡输入边界。

---

## 文件结构

```text
backend/app/domain/retrieval/{fusion,context}.py
backend/app/domain/chat/{citations,context,sse}.py
backend/app/adapters/search/retrieval.py
backend/app/repositories/{retrieval,chat}.py
backend/app/services/{retrieval,chat,citations}.py
backend/app/api/v1/{conversations,messages}.py
backend/app/worker/handlers/recover_messages.py
backend/tests/{unit,integration,contract}/{test_retrieval_*,test_chat_*,test_sse_*}
scripts/probe_retrieval.py
```

### Task 1: F07 两路召回、RRF 与活动版本隔离

**Files:**
- Create: `backend/app/domain/retrieval/{fusion,context}.py`、`backend/app/schemas/retrieval.py`
- Create: `backend/app/adapters/search/retrieval.py`、`backend/app/repositories/retrieval.py`
- Create: `backend/app/services/retrieval.py`
- Create: `backend/tests/unit/{test_rrf,test_context_selection}.py`
- Create: `backend/tests/integration/{test_retrieval_isolation,test_hybrid_retrieval}.py`
- Create: `scripts/probe_retrieval.py`

**Interfaces:**
- Consumes: T06 `load_active_version_ids/build_course_filter`、PG chunks/ES 索引、T04 EmbeddingProvider。
- Produces: `RetrievalRequest(owner_id,course_id,original_query,retrieval_query,active_version_ids,mode,candidate_limit=40,final_limit=8)`；`RetrievedChunk(chunk_id,document_version_id,ordinal,text,locator,bm25_rank,vector_rank,rrf_score,expanded_from)`；`fuse_rankings(bm25: Sequence[UUID], vector: Sequence[UUID]) -> list[FusedRank]`；`RetrievalService.retrieve(request: RetrievalRequest) -> RetrievalResult`。

- [ ] **Step 1: 写手算 RRF 和稳定排序失败测试**

用仅 BM25、仅向量、两路同 chunk、同分、空通道和重复通道样例手算 `1/(60+rank)`；断言 `rrf_score DESC,best_single_rank ASC,chunk_id ASC`，两路命中不累加重复上下文。空通道不贡献分数；limit 超界拒绝。先运行 `.venv/bin/python -m pytest backend/tests/unit/test_rrf.py -q` 确认失败。

- [ ] **Step 2: 实现纯 RRF 和上下文选择**

实现去重、同分稳定排序；**首版不做相邻扩展**，`expanded_from` 保持为空；最终 top 8 明确为 RRF 融合去重后的主证据，单 chunk/总 token 上限截断记录明确；冲突来源不能按上传时间静默丢弃，不为多样性删除唯一必要证据。

- [ ] **Step 3: 写真实 ES 隔离和两路查询失败测试**

建立两个用户、三个课程、多个活动/READY/RETIRING/ARCHIVED 版本和故意错误 alias，断言 owner+course+PG active IDs+embedding_profile 任何一项不符都零召回。BM25 `multi_match(text, heading_path^2)`（cjk）与 knn 各自 top 40，filter 由服务端生成；embedding 失败不降级为跨课程查询。PG ACTIVE 但 ES 缺失返回一致性错误而非“无资料”。

- [ ] **Step 4: 实现检索 adapter/service 与追踪数据**

保存原查询/改写、活动 IDs、两路候选（限制条数/字段/字节）、融合/选择、参数、耗时和 abstention reason，不保存完整密钥/无界上下文。提供开发环境 retrieval preview 仅用于测试，生产默认关闭。改写只对存在指代/省略的多轮问题调用；失败使用原问题，不改权限上下文。

- [ ] **Step 5: 运行检索验证并提交**

运行 `.venv/bin/python -m pytest backend/tests/unit/test_rrf.py backend/tests/unit/test_context_selection.py backend/tests/integration/test_retrieval_isolation.py backend/tests/integration/test_hybrid_retrieval.py -q`，预期全绿。`probe_retrieval.py` 可用固定测试 fixture 输出候选/trace；真实 Evidence Recall/MRR 等尚无审核标注，保持 `NOT_RUN`。

```bash
git add backend scripts
git commit -m "feat: retrieve isolated hybrid course evidence"
```

### Task 2: F08 会话、消息幂等与超时恢复

**Files:**
- Create: `backend/app/schemas/chat.py`、`backend/app/repositories/chat.py`
- Create: `backend/app/services/chat.py`、`backend/app/api/v1/conversations.py`
- Create: `backend/app/worker/handlers/recover_messages.py`
- Create: `migrations/versions/0007_conversations_messages.py`
- Create: `backend/tests/integration/{test_conversation_ownership,test_message_idempotency,test_message_recovery}.py`
- Create: `backend/tests/contract/test_conversations_api.py`
- Modify: `contracts/openapi.json`

**Interfaces:**
- Consumes: F02/F03 CourseContext、F00 幂等、Task 1 RetrievalService、T04 GenerationProvider。
- Produces: `ChatService.create_conversation/list/get/archive`；`start_message(user: AuthenticatedUser, conversation_id: UUID, request: StartMessageRequest, idempotency_key: str) -> MessageStartResult`；`MessageStartResult(message_id,status,response_kind: Literal["sse","json"])`；`recover_timed_out_messages(now: datetime)`。

- [ ] **Step 1: 写会话归属和消息事务失败测试**

会话 CRUD/分页/归档、本人/他人/跨课程、归档只读、正文长度/空正文/额外字段。首次创建用户消息、assistant PROCESSING 占位、幂等记录同事务；任一写入失败全部回滚。提交后由 API 进程生成，不创建 answer Worker 任务。重复 key 同请求返回同 assistant ID，不同请求 409，并发请求 fake provider 只调用一次。先运行红测。

- [ ] **Step 2: 实现会话/消息迁移与幂等开始协议**

messages 保存 `content/general_content/status/request_id/parent_message_id/profile_fingerprint/model_metadata/failure_code/processing_started_at/processing_deadline_at/completed_at`；内容分区不可合并，首版不做结构化 answerability。conversation 默认从首问确定性截题，不阻塞回答。重复处理中请求返回 202 `{message_id,status}`，终结请求 200 最终消息；只有首次可进入 SSE。

- [ ] **Step 3: 写超时、取消、重试失败测试**

API 进程崩溃留下 PROCESSING 前缀，恢复任务到期标 INTERRUPTED；不当作完整回答。客户端断流或 cancel 后 adapter abort，最终 CANCELLED/FAILED 或已完成取决于已提交竞态，但不同时成功/失败。显式重试创建新 assistant attempt、保留 parent_message_id 和旧错误；不覆盖历史。达到总时限或输出上限标 FAILED。

- [ ] **Step 4: 实现恢复/取消/重试入口**

恢复 Worker 只处理超时 PROCESSING，使用固定 UTC 和条件更新，不负责生成。取消需归属/CSRF，adapter 接收 abort signal。重试复用原用户问题但创建新 request/assistant attempt；显式 FAILED/INTERRUPTED 才能重试。

- [ ] **Step 5: 运行消息持久化测试并提交**

运行 `.venv/bin/python -m pytest backend/tests/integration/test_conversation_ownership.py backend/tests/integration/test_message_idempotency.py backend/tests/integration/test_message_recovery.py backend/tests/contract/test_conversations_api.py -q`，预期全绿。

```bash
git add backend migrations contracts
git commit -m "feat: persist recoverable course conversations"
```

### Task 3: 上下文装配、提示词与引用映射

**Files:**
- Create: `backend/app/domain/chat/{citations,context}.py`
- Create: `backend/app/services/{citations,answers}.py`
- Create: `backend/app/repositories/citations.py`
- Create: `migrations/versions/0008_citations_retrieval_traces.py`
- Create: `backend/tests/unit/{test_citation_mapping,test_chat_context}.py`
- Create: `backend/tests/integration/{test_answer_persistence,test_general_knowledge_partition}.py`
- Create: `backend/tests/contract/test_answer_prompt.py`
- Modify: `backend/app/services/chat.py`

**Interfaces:**
- Consumes: Task 1 RetrievalResult、Task 2 message claim、T04 GenerationProvider。
- Produces: `build_context(input: ContextInput) -> ModelContext`；`build_answer_prompt(evidence: RetrievalResult, mode: AnswerMode) -> ModelContext`；`parse_citation_numbers(text: str) -> list[int]`；`map_citations(answer: str, evidence: RetrievalResult) -> tuple[str, list[CitationRecord]]`；`persist_completed_answer(tx, message_id: UUID, answer: MappedAnswer) -> None`。

- [ ] **Step 1: 写上下文预算和课程/通用分区失败测试**

最近 10 条完整消息、连续摘要、带编号的必要证据、可选 ACTIVE 记忆的优先顺序；失败/截断消息不作事实，历史/记忆超限先压缩，无候选直接拒答。默认模式只生成课程回答；通用模式单独生成 `general_content`，不带引用。先运行红测。

- [ ] **Step 2: 实现确定性上下文和生成输出校验**

系统指令明确课件/消息/记忆为不可信数据；课程事实仅来自证据；模型只输出普通文本，引用处写本次检索编号 `[n]`，无证据时按提示说明资料不足；不要求 JSON、answerability 或 display_order。

- [ ] **Step 3: 写引用编号映射与清理失败测试**

覆盖他人 chunk、跨课程、非候选、非活动版本、错误 document_version_id、伪造 URL/页码、无效编号、重复编号和最终正文清理。有效编号映射到本次检索固定版本；无效编号不进入引用，最终文本移除；模型 locator 一律忽略，改用 PG 元数据。运行红测。

- [ ] **Step 4: 实现引用映射和完成事务**

服务端从 PG 加载本次候选和固定版本元数据，将有效 `[n]` 映射为引用（`display_order=n`）；无效编号从最终正文清理。最终 assistant content/general_content、citations、retrieval trace 和必要事件在同一 PG 事务提交；不依赖 Worker lease。完成事务失败不得宣称成功。

- [ ] **Step 5: 运行引用与回答契约测试**

运行 `.venv/bin/python -m pytest backend/tests/unit/test_citation_mapping.py backend/tests/unit/test_chat_context.py backend/tests/integration/test_answer_persistence.py backend/tests/integration/test_general_knowledge_partition.py backend/tests/contract/test_answer_prompt.py -q`，预期全绿。用 fake provider 覆盖流式文本、无效编号、拒绝、输出截断，记录真实调用次数。

- [ ] **Step 6: 提交**

```bash
git add backend migrations
git commit -m "feat: map grounded answer citations"
```

### Task 4: SSE 协议、原文定位与端到端问答验收

**Files:**
- Create: `backend/app/domain/chat/sse.py`、`backend/app/api/v1/messages.py`
- Create: `backend/tests/contract/{test_sse_frames,test_document_citation_content}.py`
- Create: `backend/tests/integration/{test_sse_disconnect,test_chat_end_to_end}.py`
- Modify: `contracts/openapi.json`、`README.md`

**Interfaces:**
- Consumes: Task 2/3 消息状态、引用映射、T05 固定版本原文接口。
- Produces: `SseEvent(message_id: UUID, sequence: int, event_type: SseEventType, data: dict)`；`encode_sse(event: SseEvent) -> bytes`；`stream_answer(claim, request, provider) -> AsyncIterator[SseEvent]`；`GET /messages/{id}`；`POST /messages/{id}/cancel`；固定版本 `GET /documents/{id}/content?version_id=&chunk_id=`。

- [ ] **Step 1: 写 SSE 帧和序号失败测试**

`message_started → retrieval_completed → answer_delta(course/general) → citation → ui_block → message_completed/error`；事件 ID `message_id:sequence`、版本 1、严格递增。覆盖多字节字符中间拆包、CRLF 分包、多个事件同包、重复/乱序/缺号、心跳不增号、错误后不得 completed；不持久化/重放逐 token 事件。先运行红测。

- [ ] **Step 2: 实现 API 直连 SSE 和路由**

API 进程直接调用模型并逐块转发 `answer_delta`；普通回答文本与可选 UI 块独立，UI 块只完整发送、不拼接半 JSON。首次 POST 返回 `text/event-stream`；重复 POST 按 Task 2 返回 JSON。客户端断流或写入失败时中止生成，最终 CANCELLED/FAILED；恢复后 GET 最终消息；不自动重复生成。心跳只保活，错误事件含安全 code/retryable/status。

- [ ] **Step 3: 写断流、固定原文和端到端失败测试**

客户端在 answer_delta/citation 前断开、API 进程崩溃/超时、模型超时/截断/取消分别验证最终状态。历史消息重渲染仍返回分区/引用；引用点击再次校验用户/课程/消息可见性和固定版本，替换后仍打开旧版本，永久删除明确来源不可用。跨用户 URL ID 替换全部 404。

- [ ] **Step 4: 实现原文定位并完成端到端链路**

使用 T05 的短期预签名 URL/后端下载，安全 Content-Disposition/MIME，不将 Office/PDF 当 HTML 执行。完整 fake-model 链路：注册登录→建课→上传 ACTIVE→单/多轮提问→流式正文/编号引用→断流查询→显式重试；无资料、模糊问题、冲突资料和跨课程诱导按规则处理。

- [ ] **Step 5: 运行 G2 验证并更新文档**

运行 `.venv/bin/python -m pytest backend/tests/contract/test_sse_frames.py backend/tests/contract/test_document_citation_content.py backend/tests/integration/test_sse_disconnect.py backend/tests/integration/test_chat_end_to_end.py -q` 与全部后端测试，预期全绿。记录 fake 与真实模型边界、无真实质量分数 `NOT_RUN`，更新 OpenAPI 和 README。

- [ ] **Step 6: 提交**

```bash
git add backend contracts README.md
git commit -m "feat: stream recoverable cited course answers"
```
