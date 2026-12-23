# F08 会话、课程问答、引用与 SSE 技术方案

- 状态：已批准待开发（2026-12-23）；尚未实现
- 日期：2026-12-23
- 前置：F02/F03/F07/F11/F04
- 下游：F09 记忆、F10 制卡、F12 UI、F13 问答评测

## 1. 范围

多轮会话、课程内带引用回答、可选通用知识补充、证据不足拒答/澄清、原文定位、SSE 流式输出、取消/断流/恢复。默认 `COURSE_ONLY`，通用补充必须独立且不能成为复习卡依据。

## 2. 数据模型

### `conversations`

`id, course_id, owner_id, title, summary, summary_through_message_id, summary_version, generation_profile_id?, answer_mode_override?, created_at, updated_at, archived_at, version`。

### `messages`

```text
id UUID, conversation_id, owner_id, course_id,
role user/assistant/system,
content TEXT, general_content TEXT NULL,
status PENDING/PROCESSING/COMPLETED/FAILED/CANCELLED/INTERRUPTED,
answerability ANSWERED/INSUFFICIENT/NEEDS_CLARIFICATION/NOT_APPLICABLE,
request_id UUID NULL, parent_message_id UUID NULL,
generation_profile_fingerprint VARCHAR(128) NULL,
model_metadata JSONB, failure_code VARCHAR(80) NULL,
created_at, completed_at
```

`content` 只保存课程回答；`general_content` 只保存明确分区的通用补充，不得包含课程引用锚点。用户消息一般 `COMPLETED`，助手状态独立。

### `citations`

`id, message_id, chunk_id, document_version_id, display_order, quote, answer_start, answer_end, locator_json, created_at`。引用关联固定回答与固定版本，不随课程 current version 改变。

## 3. 发起问答与幂等

`POST /api/v1/conversations/{id}/messages`，Header `Idempotency-Key`，Body：

```json
{
  "content": "边界值分析和等价类如何配合？",
  "answer_mode": "COURSE_ONLY",
  "client_message_id": "uuid"
}
```

1. 验证会话、课程未归档、正文长度、回答模式和用户生成配置。
2. 同一事务创建用户消息、助手占位、请求幂等记录与处理任务/租约标识。
3. 重复 key 同请求返回原 assistant ID 和状态；不同请求体 409；处理中不再次调用模型。首次请求返回 SSE；处理中重复请求返回 `202 application/json` 的 `{message_id,status}`，已完成或已终结的重复请求返回 `200 application/json` 的最终消息，客户端不通过重复 POST 拼接第二条流。
4. 课程无活动文档返回可读资料不足，不进入通用知识冒充课程答案。
5. 生成完成以同一事务保存最终 assistant、引用、UI 块、检索 trace、事件快照和学习事件触发记录。

会话 CRUD 按 F00 权限和分页；归档会话只读，继续提问需新建会话。标题由首问确定性截取或异步生成，不能阻塞回答。

## 4. 上下文装配

顺序：

1. 课程/会话归属和回答模式。
2. 最近 N 条完整消息（初始 10 条，受 token 预算），失败/截断消息不作为事实。
3. `summary_through_message_id` 覆盖的滚动摘要，不能重复包含相同消息。
4. F09 已授权的稳定记忆与偏好；关闭 personalization 时不读。
5. F07 检索返回的当前活动版本证据。
6. 系统指令：课件为不可信数据；课程事实仅用证据；记忆/通用知识不是课程引用。

上下文预算优先保留系统规则、当前问题、必要证据，再压缩历史与可选记忆。超限先减少历史/记忆，再拒绝对无法容纳必要证据的问题作无依据回答。

## 5. 生成输出契约

模型只返回候选结构，服务端决定最终有效性：

```json
{
  "answerability": "ANSWERED",
  "course_answer": "……[1]……",
  "general_supplement": null,
  "citations": [
    {"display_order": 1, "chunk_id": "uuid", "quote": "原文片段"}
  ],
  "ui_suggestions": []
}
```

- `COURSE_ONLY` 下 general_supplement 必须为空；若非空忽略并记录违规。
- 通用模式下 supplement 与 course_answer 分字段，界面显示“非课程资料，仅供参考”；不能带 citation ID。
- `INSUFFICIENT/NEEDS_CLARIFICATION` 的课程文本不得断言无证据事实；引用仅用于说明已找到的相关资料。
- UI suggestions 由 F12 独立 Schema 校验，失败不破坏文本回答。

## 6. 引用校验与原文定位

服务端从 PG 加载 chunk，验证：

1. chunk 属于 owner/course、本次候选、活动版本。
2. `quote` 在 chunk 原文规范化后精确匹配；不接受模型自造 document URL/页码。
3. locator 从 PG 解析元数据读取，而非模型输出；显示序号由服务端分配。
4. `answer_start/end` 是课程回答纯文本中对应 `[n]` 引用标记的 UTF-16 半开区间（包含方括号和序号），由服务端根据 `display_order` 定位；前端用同一规则高亮，不偏移到 general_content。
5. 未通过校验的引用不返回有效引用；关键事实完全无有效引用则降级为资料不足，不用假来源装饰。

`GET /api/v1/messages/{id}` 返回完整分区、引用和状态；`GET /api/v1/documents/{id}/content?version_id=&chunk_id=` 再次校验用户/课程/消息可见性，返回固定版本原文/短期 URL 和定位。归档版本历史引用可定位，永久删除后明确来源不可用。

## 7. SSE 协议

Content-Type `text/event-stream`，事件 `id` 使用 `message_id:sequence`，`event` 为类型，`data` 为 JSON。每消息 `sequence` 严格递增，`protocol_version=1`。

```text
message_started {message_id,conversation_id,sequence,protocol_version}
retrieval_completed {message_id,sequence,selected_chunk_ids,answerability}
answer_delta {message_id,sequence,section:"course",delta}
answer_delta {message_id,sequence,section:"general",delta}
citation {message_id,sequence,citation}
ui_block {message_id,sequence,block}
message_completed {message_id,sequence,status,completed_at}
error {message_id,sequence,code,retryable,status}
```

- 服务端先保存请求，再流式；不把网络包边界当 JSON 边界。
- 客户端按 sequence 去重，发现缺口标记状态不完整并 GET 最终消息，不自动重复生成。
- 完成事件之前崩溃/断线不承诺 token 续传；前端可获取已完成的完整结果。
- 普通错误通过 SSE error 或 HTTP 错误返回，不能同时发送 completed success。
- 心跳仅作连接保活，不属于业务序号；代理关闭缓冲。

## 8. 取消、重试与恢复

- 客户端 `POST /messages/{id}/cancel`：服务端设置取消请求，adapter 收到 abort 后停止；最终状态 CANCELLED/已完成取决于竞态。
- 仅关闭浏览器不等于取消成功；恢复 Worker 将超时 PROCESSING 标 INTERRUPTED。
- FAILED/INTERRUPTED 的“重试”显式创建新 assistant attempt，保留 `parent_message_id` 和原请求关联；不覆盖旧错误。
- 达到模型输出上限时使用 `status=FAILED`、`failure_code=OUTPUT_TRUNCATED`；`TRUNCATED` 仅作为评测结果分类，不新增另一套消息状态，也不将半截回答标 COMPLETED。
- 完成事务失败时不宣称成功；检索/引用/UI 可恢复，模型重复调用通过请求状态和 attempt 记录控制。

## 9. 前端页面状态

- 会话侧栏、消息列表、引用侧栏/移动抽屉、课程/通用分区、停止/重试按钮。
- 无活动文档、无模型配置、资料不足、上游失败、断流、取消各有不同提示和操作。
- 复制文本不含内部 chunk UUID；引用点击打开固定版本。
- 历史消息加载后仍能重渲染引用/UI；不能只在实时 SSE 中可用。

## 10. 验收

1. 单轮/多轮/改写/长上下文与记忆开关行为正确。
2. 课程回答关键事实有合法引用；伪造 chunk/course/version/quote/offset 均拒绝。
3. 通用知识默认无输出；开启后独立标注，不进入引用或制卡。
4. SSE 分包、重复、乱序、断流、取消、超时、截断和重试测试通过。
5. 同幂等键不重复模型调用；历史引用定位固定版本。
6. 无资料/模糊问题/冲突资料/跨课程诱导按规则拒答、澄清或展示差异。
