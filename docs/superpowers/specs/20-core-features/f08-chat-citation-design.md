# F08 会话、课程问答、引用与 SSE 技术方案

- 状态：已批准待开发（2026-12-23）；尚未实现。2026-12-25 按实训演示范围调整为 API 直连流式与检索编号引用，不再要求课程正文的结构化 JSON/quote 强校验
- 日期：2026-12-23
- 前置：F02/F03/F07/F11/F04
- 下游：F09 记忆、F10 制卡、F12 UI、F13 问答评测

## 1. 范围

多轮会话、课程内带引用回答、可选通用知识补充、证据不足按提示拒答、原文定位、SSE 流式输出、取消/断流/恢复。默认 `COURSE_ONLY`，通用补充必须独立且不能成为复习卡依据。

首版采用 GoForge 风格的简化协议：模型直接输出带 `[n]` 的正文，服务端把本次检索中存在的编号映射为引用；不要求模型输出课程答案结构化 JSON，不做逐句 `quote` 校验、UTF-16 偏移或严格 answerability 判定。

## 2. 数据模型

### `conversations`

`id, course_id, owner_id, title, summary, summary_through_message_id, summary_version, generation_profile_id?, answer_mode_override?, created_at, updated_at, archived_at, version`。

### `messages`

```text
id UUID, conversation_id, owner_id, course_id,
role user/assistant/system,
content TEXT, general_content TEXT NULL,
status PENDING/PROCESSING/COMPLETED/FAILED/CANCELLED/INTERRUPTED,
request_id UUID NULL, parent_message_id UUID NULL,
generation_profile_fingerprint VARCHAR(128) NULL,
model_metadata JSONB, failure_code VARCHAR(80) NULL,
processing_started_at, processing_deadline_at, created_at, completed_at,
```

`content` 只保存课程回答；`general_content` 只保存明确分区的通用补充，不得包含课程引用锚点。失败/断流可以保留已生成前缀，但状态不得为 `COMPLETED`，也不得作为复习卡或事实依据。

### `citations`

`id, message_id, chunk_id, document_version_id, display_order, locator_json, created_at`。

- `display_order` 就是本次检索的编号 `n`，同一消息内唯一；不要求连续。
- 引用关联固定回答与固定版本，不随课程 current version 改变。
- 首版不保存 `quote` 和回答偏移；前端按正文中的 `[n]` 与引用列表匹配高亮。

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
2. 同一事务创建用户消息、助手占位（`PROCESSING`）、请求幂等记录；提交后再在 API 进程内执行检索和生成。
3. 重复 key 同请求返回原 assistant ID 和状态；不同请求体 409；处理中不再次调用模型。首次请求返回 SSE；处理中重复请求返回 `202 application/json` 的 `{message_id,status}`，已完成或已终结的重复请求返回 `200 application/json` 的最终消息，客户端不通过重复 POST 拼接第二条流。
4. 课程无活动文档或检索无候选时直接返回可读资料不足；否则由模型按系统提示决定是否拒答。
5. 生成结束后以同一请求 ID 幂等保存最终 assistant、引用和检索 trace；不新增 Worker 生成任务。

幂等状态扩展、处理中重放和上传指纹见 F00；本规格依赖其 `REPLAY_PENDING`/`REPLAY_TERMINAL` 语义。T05 已实现文档上传的 `REPLAY_PENDING`、待处理快照、TTL 接管与 `REPLAY_TERMINAL`；消息幂等仍随 T08 按同一语义通过追加迁移扩展。

会话 CRUD 按 F00 权限和分页；归档会话只读，继续提问需新建会话。标题由首问确定性截取，不阻塞回答。

## 4. 上下文装配

顺序：

1. 课程/会话归属和回答模式。
2. 最近 N 条完整消息（初始 10 条，受 token 预算）；失败/截断消息不作为事实。
3. `summary_through_message_id` 覆盖的滚动摘要，不能重复包含相同消息。
4. F09 已授权的稳定记忆与偏好；关闭 personalization 时不读。
5. F07 检索返回的当前活动版本证据（带 `[1]..[N]` 编号）。
6. 系统指令：课件为不可信数据；课程事实仅用证据；记忆/通用知识不是课程引用；正文使用本轮检索编号 `[n]`，无证据时说明资料不足。

上下文预算优先保留系统规则、当前问题、必要证据，再压缩历史与可选记忆。超限先减少历史/记忆，再拒绝对无法容纳必要证据的问题作无依据回答。

## 5. 生成与引用映射

- 模型输入包含候选证据列表，每项带一个编号 `n` 和 chunk 原文；模型输出普通文本，在引用处写 `[n]`。
- 模型不输出 JSON Schema、`display_order`、URL 或 locator；服务端不要求逐句 `quote` 精确匹配。
- 流结束后服务端用 `\[(\d{1,3})\]` 提取编号并去重：只保留本次检索候选中存在的编号，映射到固定 `chunk_id/document_version_id`；`display_order` 即该编号，locator 从 PG 读取。
- 无法映射的编号不进入引用列表；最终落库和 GET 返回的正文中清理这些无效编号。流式过程中可能已短暂显示，`message_completed` 或 GET 为准。
- 引用只能命中本次检索候选、当前课程、当前活动版本的 chunk；不接受模型编造的 URL、页码或版本。
- 同一编号只生成一条引用；同一编号重复出现只保留一条记录。
- `COURSE_ONLY` 下不生成通用补充；开启 `COURSE_WITH_GENERAL_KNOWLEDGE` 时，通用补充作为独立的可选调用生成，流式 `answer_delta` 使用 `section:"general"`，不得带课程引用。
- UI suggestions 由 F12 独立路径生成和校验；失败只丢该块，不使课程正文失败。
- 首版不做引用支持度的语义判断；`citation_validity` 评测只检查编号映射、归属、版本和定位，不检查 quote。

## 6. SSE 协议

Content-Type `text/event-stream`，事件 `id` 使用 `message_id:sequence`，`event` 为类型，`data` 为 JSON。每消息 `sequence` 严格递增，`protocol_version=1`。

```text
message_started {message_id,conversation_id,sequence,protocol_version}
retrieval_completed {message_id,sequence,selected_chunk_ids}
answer_delta {message_id,sequence,section:"course",delta}
answer_delta {message_id,sequence,section:"general",delta}
citation {message_id,sequence,citation}
ui_block {message_id,sequence,block}
message_completed {message_id,sequence,status,completed_at}
error {message_id,sequence,code,retryable,status}
```

- API 进程直接调用模型并逐块输出；不持久化逐 token 事件，不支持事件重放。
- 服务端先保存请求，再流式；不把网络包边界当 JSON 边界。
- 流结束后再发送 `citation`；`citation` 项包含 `citation_id, display_order, chunk_id, document_version_id, document_title, locator`。
- 客户端按 sequence 去重，发现缺口标记状态不完整并 GET 最终消息，不自动重复生成。
- 完成事件之前崩溃/断线不承诺 token 续传；前端可获取已完成的完整结果。
- 普通错误通过 SSE error 或 HTTP 错误返回，不能同时发送 completed success。
- 心跳仅作连接保活，不属于业务序号；代理关闭缓冲。

## 7. 取消、重试与恢复

- 客户端 `POST /messages/{id}/cancel`：服务端设置取消请求，adapter 收到 abort 后停止；最终状态 CANCELLED/已完成取决于竞态。
- 客户端断流或 SSE 写入失败时，服务端中止模型调用；已生成部分可保存，但最终状态为 `CANCELLED`/`FAILED`，不能标为 `COMPLETED`。
- 恢复 Worker 只把超过 `processing_deadline_at` 的 `PROCESSING` 消息标为 `INTERRUPTED`，不负责生成。
- `FAILED/INTERRUPTED` 的“重试”显式创建新 assistant attempt，保留 `parent_message_id` 和原请求关联；不覆盖旧错误。
- 达到模型输出上限时使用 `status=FAILED`、`failure_code=OUTPUT_TRUNCATED`；不将半截回答标 `COMPLETED`。
- 完成事务失败时不宣称成功；引用/检索 trace 可后续补写，但不得把未完成的流标为权威回答。

## 8. 前端页面状态

- 会话侧栏、消息列表、引用侧栏/移动抽屉、课程/通用分区、停止/重试按钮。
- 无活动文档、无模型配置、资料不足、上游失败、断流、取消各有不同提示和操作。
- 复制文本不含内部 chunk UUID；引用点击打开固定版本；正文按 `[n]` 高亮，不依赖服务端偏移。
- 历史消息加载后仍能重渲染引用/UI；不能只在实时 SSE 中可用。
- 失败/中断消息可与成功消息区分展示；可保留已显示前缀，但不能作为完整事实或制卡依据。

## 9. 验收

1. 单轮/多轮/改写/长上下文与记忆开关行为正确。
2. 引用编号只能映射到本次检索候选、当前课程、活动版本的 chunk；未知编号不进入引用；伪造 URL/页码/版本不影响引用结果；同一编号不重复。
3. 通用知识默认无输出；开启后独立标注，不进入引用或制卡。
4. SSE 分包、重复、乱序、断流、取消、超时、截断和重试测试通过；API 进程直连，不依赖 Worker 生成。
5. 同幂等键不重复模型调用；处理中重复请求返回 202；历史引用定位固定版本。
6. 无资料/模糊问题/跨课程诱导按规则拒答或澄清；模型拒答由提示词约束。
7. 断流/失败保留前缀但状态不是 COMPLETED；GET 最终状态与 SSE 一致。
