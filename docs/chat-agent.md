# 课程对话 Agent（多工具循环）技术方案

日期：2026-12-27

## 解决什么问题

旧对话链路在调用对话模型之前只做一次固定混合检索（用用户原话召回 top 8），存在三个结构性问题：

1. **宽泛复习失效**：用户说“帮助我复习软件测试”时，原话不是好的检索词，且 top 8 只是零散片段，覆盖不了整门课，模型只能回答“当前获取的资料不足”。
2. **检索不足无法补救**：一次性检索结果不相关或缺上下文时，模型没有继续检索、换关键词或顺藤摸瓜读相邻切片的手段。
3. **工具单一**：只有混合检索，缺少“看有哪些资料 → 看大纲结构 → 按顺序连续读原文”的浏览能力，也没有不耗 Embedding 的精确术语查找。

现在课程对话由 `CourseAgent`（`backend/app/agent/`）驱动：对话即 Agent 循环，模型按需多轮调用工具查阅本课程当前版本的资料，直到证据充分（或达到预算）后输出最终回答。

## 核心链路

```mermaid
flowchart LR
    Q[用户提问 + mode] --> P[组装 system prompt<br/>工具策略 + 课程资料概览 + FORMAT_RULES + 记忆]
    P --> L[调用 BYOK 流式模型]
    L --> D{本轮输出}
    D -->|tool_calls / tool_call 标签| T[Toolbox 执行工具<br/>缓存去重 / 参数与预算护栏]
    T --> R[EvidenceRegistry<br/>全局编号登记与去重]
    R --> M[回填 tool 消息 / tool_response<br/>超预算折叠早期结果]
    M --> B{预算检查}
    B -->|未耗尽| L
    B -->|耗尽| F[不带 tools + 强制作答提示]
    F --> L
    D -->|无工具调用| A[最终回答正文<br/>只来自非工具轮 token]
    A --> C[_extract_citations<br/>只映射已登记真实切片]
    C --> S{status == completed?}
    S -->|是| ST[落库 + save_study + 记忆提炼]
    S -->|否 stopped/failed| NS[落库部分正文与轨迹<br/>不生成练习、不提炼记忆]
```

### 一次提问的时序

```mermaid
sequenceDiagram
    participant U as 前端
    participant API as chat.py (_event_stream)
    participant AG as CourseAgent
    participant TB as Toolbox (5 工具)
    participant PG as PostgreSQL
    participant ES as Elasticsearch
    participant LLM as BYOK 模型

    U->>API: POST /conversations/{id}/messages
    API-->>U: status(retrieving)
    alt 课程无已就绪当前文档
        API->>PG: 存 user 消息与兜底回答
        API-->>U: user → status(writing) → token → citations([]) → done
    else 有已就绪文档
        API->>PG: 存 user 消息（立即返回 message_id）
        API-->>U: user {message_id}
        API->>PG: 读取记忆画像/相关记忆（不依赖检索命中）
        API->>AG: agent.run(stream_fn=stream_chat_completion, ...)
        loop Agent 循环（默认 ≤12 工具轮 / ≤40 次工具调用）
            AG->>LLM: stream=true（原生模式带 tools）
            LLM-->>AG: reasoning / content / tool_calls 分片
            AG-->>API: status / reasoning / tool(running)
            API-->>U: SSE status / reasoning / tool
            AG->>TB: execute(name, args, ctx)（线程池执行）
            TB->>PG: 资料列表 / 大纲 / 连续阅读 / 精确子串查找
            TB->>ES: search_hybrid（msearch BM25+kNN+RRF）
            TB-->>AG: ToolResult（带全局 [n] 编号）
            AG-->>API: tool(done/error) + sources（候选证据池）
            API-->>U: SSE tool / sources
        end
        AG-->>API: 最终轮正文 token（工具前言已转入 reasoning）
        API-->>U: status(writing) → token {delta}
        AG-->>API: complete(answer, contexts, tool_trace)
        API->>PG: 存 assistant（含 citations、tool_trace），completed 时存练习
        API-->>U: citations → done（含 tool_trace）
    end
```

## Agent 与工具装配

`CourseAgent`（`backend/app/agent/loop.py`）显式持有工具箱 `Toolbox`：

- 默认构造或 `CourseAgent.from_settings(settings)` 使用 `build_default_toolbox()` 安装 5 个课程工具。
- 支持 `agent.install_tool(spec)` / `agent.install_tools(specs)` 追加或按同名覆盖工具；`ToolSpec` 包含 `name`、中文展示名 `label`、给模型看的 `description`、JSON Schema `parameters` 和同步 `handler(args, ctx)`。
- `run(...)` 是无状态异步生成器：每次调用独立创建 `EvidenceRegistry`、`ToolContext`（含本轮工具结果缓存）和消息列表，同一个 `CourseAgent` 实例可并发服务多个会话。

### 默认装配的 5 个工具

| 工具名 | 前端标签 | 数据来源 | 关键参数与上限 | 适用场景 |
| --- | --- | --- | --- | --- |
| `list_documents` | 查看资料列表 | PG `documents` + 开头预览 | `keyword?`（文件名子串） | 了解本课程有哪些课件、按主题找对应资料 |
| `get_document_outline` | 查看文档大纲 | PG `chunks`（`seq`、`locator`、前 60 字） | `document_id`（必填）、`offset=0`、`limit≤100` | 复习前看结构骨架、定位区间；**不分配引用编号**，不能当原文引用 |
| `read_document` | 阅读文档原文 | PG `chunks` 按 `seq` 连续读取 | `document_id`（必填）、`start_seq=0`、`limit≤25`，单次 ≤10000 字 | 系统复习/通读章节；返回 `has_more` 与 `next_start_seq` 供翻页 |
| `search_hybrid` | 混合检索 | ES `search_hybrid`（BM25 + kNN + RRF，沿用原排序） | `query`（必填，≤300 字）、`document_ids?`、`top_k≤12`（默认取 `retrieval_top_k`） | 具体概念、原理、方法对比；模型被指导提炼关键词而非照搬“帮我复习” |
| `search_keyword` | 精确关键词查找 | PG `position(lower(kw) in lower(content)) > 0` | `keyword`（必填，≤100 字）、`document_ids?`、`limit≤20`（默认 10） | 精确缩写、术语、符号（如 MC/DC）；不耗 Embedding 额度；用 `position` 避免 LIKE `%`/`_` 通配符语义 |

**归属与版本边界（结构性保证，不靠 prompt 自觉）**：`CourseAgent.run` 从接口层传入的 `ready_docs`（SQL 已过滤 `course_id`、`is_current`、`status='ready'`、`NOT deleting`）构造 `versions: {document_id: version}`。所有工具的 SQL 都限定 `course_id` 和当前就绪未删除文档，且 `document_id` / `document_ids` 必须落在 `ctx.versions` 内；模型传入其他课程、历史版本或正在删除的文档 ID 会被直接拒绝，不会执行查询。每次新对话进入时重新查询 `ready_docs`，因此切换当前版本或删除资料后立即生效。

## 协议：原生 `tools` 优先，文本协议兜底

`backend/app/clients/llm.py` 的 `stream_chat_completion` 新增可选参数 `tools`：非空时在请求体中加入 `tools` 与 `tool_choice: "auto"`（仍不传 `enable_thinking` 等额外参数），并解析 SSE `delta.tool_calls` 与 JSON 兜底 `message.tool_calls` 为 `ToolCallPart(index, id, name, arguments)`；HTTP ≥400 时 `ChatProviderError` 携带 `status_code` 与 `detail`。

- **原生模式**：`StreamRoundParser`（`backend/app/agent/stream.py`）按 `index` 累加跨 chunk 拆分的 `id` / `name` / `arguments` 字符串；非法 JSON 或非对象参数标记 `error`，由 loop 作为错误 `ToolResult` 返回模型自我修正，不中断消息链。回填时先写一条带 `tool_calls` 的 `role="assistant"` 消息，再**严格按原调用顺序**为每个 `call.id` 写一条 `role="tool"` 消息（被取消跳过的调用补占位说明，保证 OpenAI 消息配对合法）。
- **400 自动降级**：仅当首轮请求、尚未执行任何工具、尚未向用户输出正文，且收到 `status_code == 400` 且错误文本明确指向 `tools`/`function` 不支持（如 `not support`/`unsupported`/`invalid` 等）时，切换 `native_active=False`，在 system prompt 追加 `<tool_call>` 文本协议说明并重试。401/403/429 或非工具类 400 不降级，直接报错。
- **文本协议模式**（也可通过 `AGENT_NATIVE_TOOLS=false` 强制）：模型输出 `<tool_call>{"name": ..., "arguments": {...}}</tool_call>`，`ToolTagFilter` 跨 chunk 状态机剥离标签（残余 `<tool` 前缀缓冲不死循环，正文中的 `<toolbox>` 等相似文本原样保留）；工具结果以 `<tool_response name="...">...</tool_response>` 包在一条 `role="user"` 消息中回传。`finish()` 对未闭合但已成合法 JSON 的尾部标签做容错收尾。
- **历史隔离**：下一轮对话的用户历史只取持久化消息的 `role in (user, assistant)` 的 `content`（assistant 非空、单条截断 4000 字），**绝不带 `reasoning`、`tool_trace` 或上一轮的 `role=tool` 消息**。

## 正文防污染：前瞻缓冲（Lookahead Buffer）

工具轮模型常先说一句“我先查一下相关资料。”再发 `tool_calls`。如果直接把这句话作为正文 `token` 推给前端，它会混进最终答案，破坏 `[n]` 引用提取和复习卡/小测的**单张表格**解析。

`StreamRoundParser` 的处理规则：

1. 每轮开始处于前瞻缓冲状态，正文内容先进入 `_lookahead`（上限 `LOOKAHEAD_MAX_CHARS = 40`）。
2. 一旦本轮出现 `tool_calls`（原生）或 `<tool_call>`（文本协议），标记 `_saw_tool_signal=True`，缓冲内容和后续本轮正文全部转为 `notice` 事件。
3. `CourseAgent` 把 `notice` 合并进 `reasoning` 流（发 `AgentEvent("reasoning")`），只进思考面板展示与 `messages.reasoning`（受 `REASONING_STORE_LIMIT=16000` 截断），不进 `answer_parts`。
4. 若缓冲达到 40 字仍未见工具信号，判定为正式作答并开始实时透传 `token`；若流结束仍不足 40 字且无工具调用，`finish()` 将残余缓冲作为 `token` 吐出，避免短回答被吞。

## 输出上限与自动续写（防截断）

OpenAI Chat Completions 的 `max_tokens` 限制的是**单次请求“思考（`reasoning_content`）+ 正文（`content`）”的总输出 token 数**，不是纯正文字数。推理模型在复杂复习/对比题上思考常消耗数千 token，原先默认 `4096` 时经常思考完正文刚写一半就被上游以 `finish_reason="length"` 截断。

现在的处理链路：

1. **提高默认上限**：`LLM_MAX_TOKENS` 默认从 `4096` 提升到 `8192`（范围 64–32768），给思考与正文留足空间。
2. **透传 `finish_reason`**：`llm.py` 的 `ChatDelta` 增加 `finish_reason` 字段，SSE 流末尾空 `delta` 带 `finish_reason` 的分片与 JSON 兜底都原样透出（正文为空但有 `finish_reason` 时单独 yield 一条 `ChatDelta(finish_reason=...)`）。
3. **`CourseAgent` 有界自动续写**：某轮无工具调用且 `finish_reason` 为 `length`、`not force_final` 且 `continuations_done < llm_max_continuations`（默认 `3`，即最多 1 次首发 + 3 次续写）时，自动追加下一轮 LLM 请求继续流式输出，前端 `token` 事件无感衔接：
   - 本轮已输出正文非空：把本轮正文作为 `role="assistant"` 消息追加到 `llm_messages`，再追加一条 `role="user"` 提示（从最后一个字直接续写、不换行重起、不重复前文、不写前言、不调工具）；下一轮以 `stitch=True` 运行 `StreamRoundParser`（`lookahead=False` 直接透传正文，不走 40 字前言缓冲），并剥掉续写片段开头的 `\r\n`，避免在半句或 Markdown 表格行中间多插换行。
   - 本轮正文为空（全是思考就耗尽额度）：追加提示“精简思考，直接输出完整回答正文”，下一轮同样关闭 lookahead 并请求正文。
   - 续写请求一律不传 `tools`（`round_tools=False`），防止续写中途又去调工具。
   - 有工具调用的轮次即使带 `finish_reason='length'` 也不续写，按正常工具分支执行。
   - 达到续写次数上限仍未写完且已有正文时，正文末尾追加一条引用块提示（`> 已达到本轮最大连续输出长度上限…发送“继续”可让我接着往下写。`），同时正常发 `complete` 并映射引用、保存练习与记忆来源（`status='completed'`）。
4. **引用跨截断点映射**：`_extract_citations` 始终对拼接后的完整 `answer` 执行一次，因此即使 `[1]` 恰好横跨两次生成边界也能正确映射为真实切片。

## 引用编号池、缓存与预算护栏

- **全局引用编号池 `EvidenceRegistry`**：本轮内按 `chunk_id` 去重，首次出现分配递增编号 `1..N`（默认上限 `agent_max_registry_size=200`）。`read_document` 和两种检索共享同一编号池，重复读到的切片标注“（同前次已读）”并复用原编号；编号池满员后新增的切片明确提示“未分配引用编号，请勿引用本条”。
- **后端引用映射不变**：复用 `chat._extract_citations(answer, contexts)`，只把最终正文里出现、且落在 `1..len(contexts)` 的 `[n]`/`【n】` 映射为真实切片快照；`contexts` 在工具执行过程中通过 SSE `sources` 增量同步给前端。`study.parse_study` 要求来源编号在 `citations` 中，`save_study` 绑定的仍是真实 `chunk_id` 与版本快照，无需改练习表结构。
- **工具结果缓存**：`Toolbox.execute` 按 `(name, canonical JSON args)` 缓存在本轮 `ctx.cache`。完全相同参数再次调用时直接返回首次结果并注明“复用缓存结果”，不重复请求 ES 或消耗 Embedding。
- **错误自恢复**：工具 handler 抛出的 `EmbeddingError`/`SearchError` 或其他异常被捕获为 `is_error=True` 的 `ToolResult`（“检索服务暂时不可用”/“工具执行异常”），连同未知工具名、非法 JSON 参数提示一起回传给模型，由模型在下一轮换工具或改参数。
- **放宽后的预算与上下文折叠**（`backend/app/core/config.py`）：

| 环境变量 | 默认值 | 含义 |
| --- | --- | --- |
| `AGENT_NATIVE_TOOLS` | `true` | 优先使用原生 `tools` 参数，关闭则直接用 `<tool_call>` 文本协议 |
| `AGENT_MAX_TOOL_ROUNDS` | `12` | 单轮提问最多执行多少轮工具决策（范围 1–50） |
| `AGENT_MAX_TOOL_CALLS` | `40` | 单轮提问最多实际执行多少次工具调用（范围 1–200） |
| `AGENT_TOOL_CONTEXT_CHARS` | `90000` | 工具结果消息累计字符预算（范围 8000–400000） |
| `AGENT_MAX_REGISTRY_SIZE` | `200` | 单轮 `EvidenceRegistry` 最大编号数（范围 10–1000） |
| `LLM_MAX_TOKENS` | `8192` | 单次 LLM 请求输出 token 上限（思考与正文共享，范围 64–32768） |
| `LLM_MAX_CONTINUATIONS` | `3` | `finish_reason='length'` 时单轮回答最多自动续写次数（范围 0–8，设为 0 关闭自动续写） |

  - 超出单次工具调用次数预算的调用不执行，标为 `status="skipped"` 并在结果里说明。
  - 达到轮数或次数预算后设置 `force_final=True`：追加 user 提示强制作答，下一轮不再发送 `tools`（原生模式），并忽略该轮任何工具调用请求；若最终仍无正文则给出明确兜底文案。
  - 每次回填后检查工具消息总字符数，超过 `tool_context_chars` 时从**最旧**的工具结果开始折叠（保留前 300 字 + 该结果中出现过的引用编号列表 + 提示可重新读取），折叠后编号仍然有效。
  - 模型输出完全空白且未调用工具时，非强制收尾阶段最多追加一次提示重试（`finish_reason='length'` 的空正文优先走上面的“精简思考直接输出正文”续写分支）。

## 停止、断连与练习/记忆边界

`backend/app/api/chat.py` 保持原有取消语义并适配多轮循环：

- `_event_stream` 把 `agent.run(...)` 放进独立 `asyncio.Task`（`consume_agent`），通过 `asyncio.Queue` 与 SSE 生成器解耦；外层每 0.2s 检查 `cancelled_event` 和 `request.is_disconnected()`，每 10s 发 `: ping` 心跳（覆盖多轮工具查阅和长思考期间）。
- `agent.run` 接收同一个 `stream_fn=stream_chat_completion`（保留模块级引用，便于测试 monkeypatch），内部每轮流式生成器在 `finally` 中 `aclose()`，工具在线程池执行且每次执行前检查取消。
- 取消/断连时：置位 `cancelled_event` → `agent_task.cancel()` 并 `await gather`（触发当前轮上游 `AsyncClient` HTTP 响应关闭）→ `persist_stopped_if_partial()`。若收到 Agent 的 `complete(cancelled=True)` 事件也走同一路径。
- **落库规则不变**：只有 `answer.strip()` 非空才落库 `stopped`；纯工具/思考阶段取消只留下 user 消息。`chat.py` 自己也按 `call_id` 维护 `tool_trace` 字典快照，因此即使 task 被 `cancel()` 打断，已完成的工具记录仍会随 `stopped` 消息一起保存。
- **练习与记忆**：只有 `status == 'completed'` 才调用 `save_study`；记忆后台任务仍注册在 `BackgroundTasks`，SQL `_fetch_completed_turns` 过滤 `a.status = 'completed'`，断连/`stopped`/`failed` 不会触发记忆提炼。`tool_trace` 只用于展示，不进入记忆提炼输入。
- **记忆注入**：只要有已就绪文档进入 Agent 循环就会尝试注入记忆（不再要求预检索命中）。记忆查询向量单独调用 `embed_query(content)`，若 Embedding 失败记 warning 并退化为 PG 关键词检索；记忆构建异常只记日志，不阻塞课程问答。课程没有任何 `ready` 文档时保留原有确定性兜底文案且不调用模型。

## 数据结构、SSE 与前端展示

### 数据库迁移 `0010_message_tool_trace`

```sql
ALTER TABLE messages
    ADD COLUMN tool_trace JSONB NOT NULL DEFAULT '[]'::jsonb;
```

`tool_trace` 元素结构：`{call_id, round, name, label, status(running/done/error/skipped), detail, duration_ms, reasoning_chars}`。`reasoning_chars` 是该工具首次出现时已累积的 `reasoning` 字符偏移（由 `chat.py` 记录并保留首次值，`running → done` 不移动位置），用来把思考文本与工具调用按真实顺序交错展示；偏移只增不改，随 JSONB 直接落库，**无需新迁移**。落库的最终快照全部为终态（`done`/`error`/`skipped`）。`down.sql` 为 `DROP COLUMN tool_trace`。服务启动不自动迁移。

### SSE 事件（`POST /api/v1/conversations/{id}/messages`）

在原有事件基础上新增 `tool`，其余事件保持兼容：

| 事件 | data | 说明 |
| --- | --- | --- |
| `status` | `{stage}` | `retrieving`（工具查阅/轮间检索阶段）、`thinking`（LLM 流式思考中）、`writing`（正式正文输出中） |
| `user` | `{message_id}` | user 消息落库后的 ID（在 Agent 循环前下发） |
| `tool` | `{call_id, round, name, label, status, detail, duration_ms, reasoning_chars}` | 每次执行先发 `running`（`detail` 为 query/关键词或文档 ID 简述），完成后发 `done`/`error` 更新；超预算未执行只发 `skipped`；两次事件 `reasoning_chars` 一致 |
| `sources` | `{citations: [...]}` | 当本轮证据编号池有新切片加入时推送当前累计候选切片（不一定最终被引用） |
| `reasoning` | `{delta}` | 模型思考 + 工具轮前言（`notice`）增量；只展示用 |
| `token` | `{delta}` | 最终回答正文增量 |
| `citations` | `{citations: [...]}` | 完成时后端从最终正文映射的真实引用 |
| `done` | `{..., status, reasoning_ms, elapsed_ms, tool_trace}` | 完成快照，`tool_trace` 与落库值一致；前端收到即结束读取 |
| `error` | `{message}` | 模型调用失败或保存失败；若已有非空正文先以 `status='failed'` 落库 |

`GET /api/v1/conversations/{id}` 的消息视图新增 `tool_trace`（历史消息默认 `[]`）。

### 前端展示：思考-工具时间线与点击角标引用卡

- `frontend/src/api.ts`：`StreamHandlers` 增加 `onTool` 并解析 `event: tool`；`DonePayload` 带可选 `tool_trace`；`getConversation` 将 `tool_trace` 映射为 camelCase `toolTrace`（与 `reasoning_ms → reasoningMs` 同一边界转换）。
- `frontend/src/chat/turn.ts`：`LiveTurn.toolTrace` 按 `call_id` 原地更新（`running → done` 不新增行、保留首次 `reasoning_chars`）；`done.tool_trace` 存在时作为权威快照覆盖（不存在时保留流式累积值）；`liveTurnToMessage` 透传。`run-stream.ts` 接 `onTool` 分发。流式状态仍按 `conversationId` 隔离在 `live.ts`，切会话不中断。
- **思考与工具交错时间线**（`frontend/src/chat/reasoning-timeline.ts` + `Reasoning.tsx`）：
  - 纯函数 `buildReasoningTimeline(reasoning, toolTrace)` 按 `reasoning_chars` 偏移把 `reasoning` 切成若干文本段，在对应位置插入工具簇（同一偏移的并行工具归入同一簇；老消息没有 `reasoning_chars` 时排在末尾）。因此流式过程与刷新后读取历史还原出的顺序完全一致。
  - UI 用左侧竖向导轨串联：文本段前是 muted 圆点，工具簇前是工具图标圆节点；工具步骤卡片显示 Lucide 图标、中文 `label`、`detail`、转圈/`duration_ms`/异常/跳过状态；偏移小于当前游标时不会切出空段。思考/工具阶段默认展开并显示实时计时，作答开始或完成后默认收起；手动展开/收起 override 不被覆盖。
  - 摘要显示“已思考 Xs · 已查阅 N 次”（`duration.ts` 的 `formatSeconds` 将毫秒向下取整为整数秒，思考中实时计时同样显示整数秒；无思考耗时但有工具记录时显示“已查阅 N 次资料”），`styles.css` 复用 `--line`/`--muted`/`--accent` 等变量适配深浅主题，`.reasoning-body` 最大高度 300px 内部滚动。
- **引用详情浮层卡片（默认不展示底部引用列表）**：
  - 底部 `.source-list` 已移除（避免几十条引用把对话拉长）；`Source` 组件仅保留给复习/小测卡片解析来源使用。
  - `Answer.tsx` 的 `ReferenceInline` 点击 `[n]` 通过模块级 `CitationActionsContext` 回调上报 `(index, anchorButton)`，选中编号同样经 Context 下发；`MD_COMPONENTS` 与 `remarkPlugins` 都是模块常量，且 `MemoizedMarkdown` 用 `memo` 隔离 AST 解析——点击角标只重渲染 `ReferenceInline` 按钮，不重新解析 Markdown、不重建正文 DOM。
  - `CoursePage.tsx` 在 `Workspace` 层统一维护 `citationPopover`（`messageKey + citations + index + anchor`），全局同时最多一张卡片、切换会话/面板自动关闭，只有命中该 `messageKey` 的气泡才接收 `activeCitationIndex`（其余 `memo` 气泡不 re-render）。
  - `frontend/src/pages/CitationCard.tsx` 用 `createPortal` 挂到 `document.body`（`position: fixed`），以被点击的那个具体角标按钮为锚点定位，不受滚动容器 `overflow` 裁剪：顶部展示 `[n]` 编号胶囊、文档名、关闭按钮；下方是版本与定位（页码/幻灯片/章节）标签、左竖线引文样式的完整切片原文 `snippet`（内部滚动，上限 `min(36vh,260px)`）、字数与 `上一处/下一处` 切换。上下空间不足自动翻到角标上方，左右不超出视口，并监听 `ResizeObserver`（正文流式增长）/`scroll`/`resize` 跟随；支持点击外部、`Esc` 关闭，焦点在卡片内时左右方向键切换引用；尊重 `prefers-reduced-motion`。
  - 卡片内联 `style` 直接带 `position: fixed; z-index: 120` 兜底（即使外部样式未及时生效也不会掉到文档底部）；定位计算抽成纯函数 `src/chat/citation-placement.ts`（`computeCitationPlacement`），始终相对点击时的那个具体角标锚点定位，并监听最近的 `.scroll` 容器：当角标随滚动移出容器可视范围（或元素卸载）时自动关闭浮层，不会悬浮在错误位置。
  - 角标替换覆盖 `p / li / td / th / strong / em / del / h1–h4 / blockquote`（均为模块常量包装，保持原标签语义），因此模型把引用写在加粗 `**…[1]**`、标题或引用块里同样可点击。

## 检索评测影响说明

本次**没有修改**切分逻辑、Embedding 模型与维度、Elasticsearch 索引 mapping/IK 分词器，也没有修改 `search.search_hybrid` 的 BM25/kNN 查询体与 RRF 排序逻辑（Agent 只是把单次固定调用变成模型可按需发起的 `search_hybrid` 工具调用，并允许模型传精炼后的 `query` 与 `top_k`）。

因此**未重跑检索黄金集**，`eval/` 下 v1（40 题基线）与 v2（120 题）的 golden、结果与报告全部原样保留、未覆盖。多轮对话效果与单轮 `search_hybrid` 的 Hit/MRR 是不同层面的指标；本文件末尾记录的是真实课件上的工具覆盖对比，不替代检索黄金集指标。

## 验证结果

### 自动化测试

- 后端单元测试：`PYTHONPATH=backend .venv/bin/python -m pytest -q` → **72 passed, 30 skipped**。
- 后端全量（真实 PG/ES/MinIO 集成）：`ZHIYI_INTEGRATION=1 PYTHONPATH=backend .venv/bin/python -m pytest -q` → **102 passed**。覆盖：
  - `test_agent_stream.py`（8 个）：流式 `tool_calls` 分片拼接、多 index 并行、跨 chunk `<tool_call>` 拆分与相似文本保留、前瞻缓冲路由（工具前言转 `notice`、短正文不丢）。
  - `test_agent_tools.py`（7 个集成）：工具 schema、跨课程/历史版本/`deleting` 隔离、分页连续读取与编号复用、`search_keyword` 对 `%` 的安全匹配、`search_hybrid` 精炼 query 与结果缓存不重复调 Embedding。
  - `test_agent_loop.py`（15 个）：多轮与并行工具调用、消息链合法且无 `reasoning`、空结果自我修正、预算耗尽强制收尾（最后一轮不带 `tools`）、文本 `<tool_call>` 降级协议、原生 400 降级而 401 不降级、未知工具/非法 JSON 容错、上下文预算折叠、quiz/记忆注入、取消后不再进入下一轮 LLM，以及 5 个自动续写测试（`length` 无缝拼接且续写轮不带 `tools`、表格截断不插多余换行、续写次数上限与末尾提示、有工具调用时不触发续写、跨截断点 `[1]` 引用完整映射）。
  - `test_llm_config.py`：`tools` 请求体与 `tool_calls` SSE/JSON 解析、`ChatProviderError.status_code/detail`、`finish_reason`（含 `length`）在 SSE 与 JSON 兜底中的透传、默认 `llm_max_tokens=8192` 与 `llm_max_continuations=3`。
  - `test_chat_streaming.py`（真实双 uvicorn + TCP 断连）：多轮工具前言进思考不进正文、SSE `tool(running→done)`/`sources`/`citations` 顺序、`tool_trace` 落库与读取、`reasoning_chars` 偏移准确性（并行工具共享同一偏移、`running → done` 不变、落库一致）、下一轮 prompt 不含上一轮工具轨迹、作答阶段断连立即关闭上游 HTTP 并落库 `stopped`（含已执行 `tool_trace`）且不触发记忆提炼。
- 迁移 `0010`：在隔离临时数据库实测 `up → down → up`（列增删与默认值正确、`dirty=false`），临时库已删除；开发库已迁移至 `version: 10 (clean)`。
- 前端：`npm run build`（含 `tsc --noEmit`）通过；`node --test tests/*.mjs` → **37 passed**（含 `tool` SSE 分发、`tool_trace` → `toolTrace` 映射、按 `call_id` 原地更新、`done.tool_trace` 覆盖，`reasoning-timeline` 交错切片/并行成簇/无偏移兜底/越界裁剪/`running→done` 位置锚定，`conversation-view` 欢迎页与加载占位判定，以及 `citation-placement` 上下翻转/窄屏不溢出/滚出边界返回 null）。另在独立 Chrome 无头预览环境实测引用浮层卡片（浅色/深色主题、点击角标打开、下一处切换、Esc 关闭、`390px` 视口左右不溢出与短视口向上翻转）和思考-工具交错时间线的渲染效果。

### 真实课件 + 真实平台 Embedding 隔离实测

在隔离的临时 PG 库、ES 索引前缀与 MinIO 桶中，用真实 `BAAI/bge-m3` 对 `courseware/software-testing/source-documents/v1/` 下 6 份 PPTX 执行完整解析、切分、向量化与入库（共 395 个切片），对同一问题 **“帮助我复习软件测试”** 对比：

| 指标 | 旧方式：用原话单次混合检索 top-8 | 新方式：`CourseAgent` 多工具循环 |
| --- | --- | --- |
| 覆盖到的课件 | **2 份**（《01软件测试概述》7 段 +《02实例介绍》1 段） | **全部 6 份** |
| 取回切片规模 | 8 个零散切片 | 证据池登记 **117 个**真实切片 |
| 决策与工具开销 | 模型前固定 1 次检索 | 4 轮带工具 LLM 决策 + 1 轮作答，共 **13 次**工具执行（1 次 `list_documents`、6 次并行 `get_document_outline`、6 次并行 `read_document`） |
| 后端引用映射 | 最多 8 条候选 | 最终引用全部来自真实登记切片（12 个引用编号覆盖 6 份文档） |

说明：实测中的模型决策由脚本模拟（`list_documents → 并行大纲 → 按区间并行通读 → 带编号作答`），验证的是工具集、预算、全局编号池、缓存、SSE 与后端引用映射在真实数据规模下端到端可用，**不代表真实 BYOK 模型每次都会做出同样路径的决策**；真实模型的工具选择质量仍取决于所选模型对工具说明的遵循度。实测结束后临时 PG 数据库、ES 索引与 MinIO 桶已全部清理，开发库 `zhiyi` 与开发索引未受影响。

## 已知限制

- 同一轮内的多个工具调用当前在线程池中**逐个顺序执行**（不并行发 SQL/HTTP），但一轮即可让模型同时规划多个互不依赖的读取区间，减少 LLM 往返轮数。
- 工具循环在 API 进程内运行，不使用持久化任务队列；若 API 进程被强杀，仅在正常取消/断连分支中已触发落库的部分回答能保留。
- 原生工具支持依赖 BYOK 模型/网关实现；不支持 `tools` 的兼容服务若返回非 400 或非明确拒绝工具的报错，不会自动降级（此时可设置 `AGENT_NATIVE_TOOLS=false`）。
- 多轮循环下 `reasoning_ms` 从本轮首次思考/工具前言增量算到最终正文首个 token，包含中间工具查阅耗时；停止/失败时按当前已累计时间结算。
