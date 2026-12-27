# 对话流式思考、停止恢复与前端流式性能

日期：2026-12-27

本文记录课程对话的全链路流式方案：思考过程流式展示、按会话隔离的实时流状态（切会话/切面板不断流、可停止）、部分回答落库恢复、首字前检索与反馈优化，以及前端渲染与分包性能。基础入库与检索见 [mvp.md](mvp.md)，练习协议见 [study.md](study.md)，长期记忆规则见 [memory.md](memory.md)。

## 核心链路

```mermaid
sequenceDiagram
    participant U as 浏览器 (React 19)
    participant API as FastAPI (async)
    participant ES as Elasticsearch (msearch)
    participant PG as PostgreSQL
    participant LLM as BYOK 对话模型

    U->>API: POST /conversations/{id}/messages {content, mode}
    Note over API: 流前校验归属/模型配置/消息长度（404/409/422）
    API-->>U: status {stage: retrieving}（立即下发）
    par 后台线程检索
        API->>ES: 单次 _msearch（BM25 + kNN）
        ES-->>API: 两路命中 → RRF 融合（排序逻辑不变）
        API->>PG: 读取相关长期记忆（失败仅记日志）
    and 每 10s 心跳
        API-->>U: : ping
    end
    API->>PG: 保存 user 消息
    API-->>U: user {message_id} → sources {citations}
    alt 无文档 / 无检索命中（兜底）
        API-->>U: status(writing) → token → citations → done(status=completed)
    else 调用对话模型（stream=true，不传额外思考参数）
        API-->>U: status {stage: thinking}
        LLM-->>API: delta.reasoning_content / delta.reasoning / 正文 <think> 段
        API-->>U: reasoning {delta}
        LLM-->>API: delta.content（首个正文前结算思考耗时）
        API-->>U: status(writing) → token {delta} …
        API->>PG: 保存 assistant（content/reasoning/reasoning_ms/status/citations）+ 练习
        API-->>U: citations → done
    end
    Note over U,API: 用户点击停止 / 关闭页面 / 刷新：TCP 断开
    U--xAPI: AbortController.abort() / 断连
    API->>API: 取消 llm_task → 关闭上游 AsyncClient HTTP 连接
    alt 已有非空正文
        API->>PG: 保存部分回答（status='stopped'，含已收思考与引用，不生成练习）
    else 仍在检索/思考（正文为空）
        Note over API,PG: 不落空白 assistant 消息
    end
    U->>API: GET /conversations/{id}（run-stream 同步持久化消息）
    API-->>U: 返回最新持久化消息列表 → 前端清理 live store
```

### 思考来源与清洗规则

- **被动解析，不传额外请求参数**：请求体仍只有 `{model, messages, stream: true, max_tokens}`，不发送 `enable_thinking` 等字段，避免 OpenAI 兼容服务报 400，也不伪造思考。
- **三类来源**：`delta.reasoning_content`、`delta.reasoning`、以及正文开头的 `<think>...</think>` 标签。
- `ThinkTagFilter`（`backend/app/clients/llm.py`）状态机处理 TCP 任意拆包（如 `<th` + `ink>`、`</th` + `ink>`）：只在正文最开头的 `<think>` 生效；思考段内最多保留 7 字符缓冲匹配闭合标签；代码块或正文中段的 `<think>` 原样作为正文输出。
- 非流式 `application/json` 响应兜底读取 `message.content` 与 `message.reasoning_content`/`reasoning`，同样过 `ThinkTagFilter`。

### 思考与正文/记忆/练习的隔离边界

- `reasoning` 只进展示与 `messages.reasoning` 列，**绝不进入下一轮 prompt 的 assistant 历史**（`_build_messages` 只拼 `content`）。
- 思考中的 `[n]` **不参与引用映射**：`citations` 始终从正文 `answer` 提取并映射到本次检索真实切片；前端流式期间思考面板用纯文本渲染（不解析 Markdown），正文引用按钮只认后端 `citations` 中存在的编号。
- 思考在库中上限 `16000` 字符（`REASONING_STORE_LIMIT`），防止异常循环思考撑爆存储与内存。
- 记忆提炼 SQL `_fetch_completed_turns` 明确要求存在 `a.status = 'completed'` 的后续 assistant 回复。这点不可省略：实测 Starlette 在客户端断开后**仍会执行 `BackgroundTasks`**，仅靠“完成时才挂后台任务”无法阻止断连后的提炼触发；加上 SQL 过滤后，`stopped`/`failed` 轮次永远不会进入记忆提炼（已在真实浏览器 E2E 中核对上游非流式调用记录）。

## SSE 协议

接口：`POST /api/v1/conversations/{id}/messages`，响应 `text/event-stream`（UTF-8）。

| 事件 | data 字段 | 说明 |
| --- | --- | --- |
| `status` | `{stage: "retrieving"\|"thinking"\|"writing"}` | 阶段切换；检索与思考开始立即下发，正文首 token 前切到 `writing` |
| `: ping` | 注释行 | 检索/思考超过 10s 未产出时的心跳，防止代理空闲断开 |
| `user` | `{message_id}` | 用户消息已落库后的真实 ID |
| `sources` | `{citations: [...]}` | 本次检索到的候选证据（尚未被模型引用） |
| `reasoning` | `{delta}` | 思考增量文本 |
| `token` | `{delta}` | 正文增量文本 |
| `citations` | `{citations: [...]}` | 完成时后端最终映射的来源（仅正文中出现的编号） |
| `done` | `{conversation_id, message_id, content, reasoning, citations, items, status, elapsed_ms, reasoning_ms}` | 完成信号；前端收到即结束读取，不等连接关闭 |
| `error` | `{message}` | 检索/模型/落库失败提示；若已有部分正文，后端先以 `status='failed'` 落库再发 `error` |

前端协议层（`frontend/src/api.ts`）兼容 `\n\n` 与 `\r\n\r\n`、跨 chunk 的 UTF-8 半字符与拆半的 `data:` 行、忽略 `: ping` 注释与未知事件，收到 `done` 立即返回；EOF 前未收到 `done` 视为“连接中断，回答未完成”并触发持久化同步。

## 数据结构与迁移

- `0008_message_reasoning`：`messages` 新增 `reasoning TEXT NOT NULL DEFAULT ''`、`status TEXT NOT NULL DEFAULT 'completed'` 与 CHECK 约束 `status IN ('completed','stopped','failed')`（user 消息恒为 `completed`）。
- `0009_message_reasoning_ms`：`messages` 新增 `reasoning_ms INTEGER NOT NULL DEFAULT 0 CHECK (reasoning_ms >= 0)`。思考耗时定义为从首个思考增量到首个正文增量的间隔；若模型只输出思考就被停止，按停止时刻结算。持久化该字段是为了刷新/切会话重进后仍能显示“已思考 Xs”。
- `GET /api/v1/conversations/{id}` 返回每条消息的 `reasoning`、`reasoning_ms`、`status`。
- `_store_assistant_message` **仅在 `status == 'completed'` 时调用 `save_study`**：被停止或失败的表格残片不会生成练习题。
- `_build_messages` 跳过 `content.strip()` 为空的 assistant 历史，避免把纯思考停止产生的空消息污染模型上下文。

## 停止、断连与多会话并发

- 后端：`send_message` 改为 `async def`；LLM 消费放在独立的 `asyncio.Task`（`consume_llm`）中，经 `asyncio.Queue` 与 SSE 生成器解耦，每 0.2s 检查 `request.is_disconnected()`。取消时同时做三件事：置位 `threading.Event`（通知 LLM 流式客户端在 TCP 层静默退出）、`llm_task.cancel()` 并 `await gather`（确保 `AsyncClient` 上游 HTTP 响应立即关闭）、`finally` 中 `upstream.aclose()` 兜底。
- 部分回答落库仅在 `answer.strip()` 非空时执行；断连处理必须放在 async generator 的 `except (asyncio.CancelledError, GeneratorExit)` 与轮询断开分支中，因为 uvicorn 在客户端断开时会取消任务组。
- 前端 `live store`（`frontend/src/chat/live.ts`）按 `conversationId` 存 `{turn, controller}`：
  - 切换会话、切换“资料/复习”面板或浏览器标签页都**不中止**其他会话的流；侧栏正在生成的会话显示 `.live-dot` 呼吸圆点。
  - 同一时刻同一 `conversationId` 只允许一条在途流；不同会话可并发流式，互不覆盖。
  - `patchLive`/`clearLive` 校验 `controller` 身份，防止已结束请求的旧回调覆盖或误删新请求。
  - 登录/登出/切账号（`setToken`）调用 `resetLiveStore()` 中止所有在途流并清空内存，防止跨用户串流。
- 收尾顺序：**先**用 `getConversation` 拉取持久化消息并回调 `onSettled` 更新历史缓存，**再** `clearLive`，避免清理 live 气泡与历史刷新之间的空窗闪烁。重试时长按场景区分：有正文的停止/异常最多重试 4 次（累计约 1.2s）等后端落库；纯思考阶段停止因后端不会写空 assistant 行，只需 1 次确认，避免多等 1.2s。

## 首字前延迟优化

- 即时反馈：进入 SSE 生成器第一件事就是 `yield status {stage: retrieving}`，前端立即展示思考面板（`正在思考…` / `正在梳理思路…`），不再面对白屏等待 Embedding + ES。
- 检索合并：`_msearch` 把 BM25 与 kNN 合并成一次 HTTP 请求（`searches=[{}, bm25_body, {}, knn_body]`，`size` 与 `_source` 放在各查询 body 中）。实测 `client.search` 串行两次 → 单次 `msearch` 减少一次 TCP/HTTP 往返（本地 ES 单次查询约 3–8ms，公网/高延迟 ES 收益更明显）。
- 句柄释放：`search_hybrid` 的 `client.close()` 移入 `finally`，修复原实现异常分支泄漏 Elasticsearch 客户端连接的问题。
- 归属与降级不变：检索仍按 `course_id` + 当前 `status='ready'` 的 `document_id` 过滤；检索失败（Embedding/ES 异常）发 `error` 且不写入 user 消息；无命中返回明确“资料不足”兜底文本，不用通用知识冒充课程答案。

## 前端流式渲染与性能优化

参考 GoForge 的分层渲染思路，把“高频 token 接收”和“昂贵 Markdown 解析”拆到两个频率层，并隔离在独立组件子树中：

| 优化点 | 实现位置 | 解决的问题 |
| --- | --- | --- |
| 状态按会话外置 | `src/chat/live.ts` + `useSyncExternalStore` | 切走再切回不丢流、不重播旧打字机；历史会话列表不被逐 token 重渲染 |
| 打字机平滑层 | `src/chat/typewriter.ts` + `useTypewriter.ts`（~60fps 定时器，积压 >120/>280 字每帧 2/3 字追赶） | 网络抖动造成的 token 成簇到达变成均匀输出；**不依赖 `requestAnimationFrame`**（Chrome 在隐藏标签页冻结 rAF），页面不可见时直接对齐当前全文 |
| 打字机唤醒语义 | `typewriterTick`：追平即停表，`target` 变化且无挂起定时器时立即唤醒 | 避免“追平后定时器退出、新 token 到达无人唤醒”的卡死，同时避免每条 token 重置定时器打乱节拍 |
| Markdown 限帧 | `createTextThrottle(55ms)`（leading + trailing，窗口内不重置定时器） | 60fps 的 `shown` 状态只有约 18 次/秒进入 `react-markdown`；首字立即渲染，结束立即 `flush` 全文；**非防抖**（防抖在 16ms 连续输入下永不触发，造成饥饿） |
| 组件引用稳定 | `Answer.tsx` 中模块常量 `MD_COMPONENTS` + `CitationsContext` | 旧实现每次 render 新建 `components` 内联函数，导致 React 卸载重建整棵 `<p>/<table>/<ol>`，流式中途点击的步骤/表格选中态被清空（浏览器实测复现并修复） |
| 组件拆分懒加载 | `CoursePage.tsx` 用 `lazy` 分别加载 `./Answer` 与 `./Study` | `react-markdown` + `remark-gfm` 单独打入 `Answer` 异步 chunk（约 168 KB / gzip 50 KB），不再进入 `CoursePage` 首屏包（gzip 约 8 KB），消除静态+动态混用导致的分包失效警告 |
| 思考面板轻量渲染 | `src/pages/Reasoning.tsx` | 纯文本渲染（不经 Markdown 解析器）、限高独立滚动并自动跟到底部；思考中默认展开并显示实时计时，正文开始或完成后默认收起为“已思考 Xs”；手动展开/收起后尊重用户选择不被覆盖 |
| 记忆化气泡 | `Bubble` / `Answer` 均 `memo` | 只有正在生成的 assistant 气泡重渲染，历史气泡完全跳过 |
| 视口与回底按钮 | `src/pages/MessageViewport.tsx` | `ResizeObserver` 监听内容尺寸：距底 ≤72px 自动跟随，>160px 显示“回到底部”按钮；用户上滑阅读时不强制拽回底部；隐藏标签页/减少动效时直接跳转 |
| 练习防剧透 | `src/chat/study-preview.ts` | 流式阶段只渲染已闭合行的第 0 列题干（绝不输出表格第 1 列答案、选项或解析）；等 `done.items` 经后端校验落库后再挂载 `<Deck>` |

### 交互细节取舍

- **生成中界面精简**：检索与思考阶段（正文未出）只展示 `ReasoningPanel`（转圈 + 计时），`Answer` 在正文为空时直接返回 `null`，不在思考框下方重复渲染“正在检索课程资料…”状态行；停止入口只保留输入框（composer）右下角的发送/停止切换按钮，消息下方不再放内联“停止生成”按钮。
- **部分回答展示**：流式期间引用列表只在 `citationsVerified`（收到最终 `citations`）或完成后展示完整来源；`sources` 事件提供候选供需要时使用，避免模型还没引用就先铺一堆来源。
- **错误恢复**：流式中模型报错但已输出部分正文时，后端落库 `status='failed'` 并附已收思考；前端同步持久化消息后展示该部分正文、来源和“回答未完成”标记，并在输入框上方横幅提示错误原因，同时把问题放回输入框方便重试（用户主动停止时不回填输入框）。
- **JWT 偶发 401 顺带修复**：WSL2 NTP 毫秒级时钟回拨会让 PyJWT 的 `iat`（整数秒）比当前时间戳（浮点秒）稍大，触发 `ImmatureSignatureError` 导致偶发“登录已失效”。`security.py` 的 `jwt.decode` 增加 `leeway=2` 秒容差，连续跑多轮全量集成测试不再出现随机 401（回归测试见 `backend/tests/test_security_jwt.py`）。

## 检索评测影响说明

本次只把 `search_hybrid` 的两次 `client.search` 传输合并为一次 `client.msearch`：**BM25/kNN 查询体、过滤条件、`candidate_k`、`top_k` 与 RRF 融合/tie-breaking 排序逻辑均未改动**，索引 mapping、IK 分词器、切分与 Embedding 模型也均未修改。因此没有重跑检索黄金集，v1（40 题）与 v2（120 题）的 golden、结果与报告原样保留未动。

## 验证与测试结果

- 后端：`PYTHONPATH=backend .venv/bin/python -m pytest -q` → **43 passed, 20 skipped**；`ZHIYI_INTEGRATION=1 PYTHONPATH=backend .venv/bin/python -m pytest -q` → **63 passed**。
  - 其中 `backend/tests/test_chat_streaming.py` 启动真实双 uvicorn（假 OpenAI 流式上游 + `create_app()`）与真实 TCP 客户端：覆盖思考/正文顺序与引用隔离、下一轮 prompt 不含思考、`reasoning_ms` 持久化、真实断连后上游连接被关闭（`UPSTREAM_ABORTED`）且 `stopped` 部分回答落库、记忆提炼计数不变。
  - 单元测试用 1 字节/3 字节 `AsyncByteStream` 切片模拟 TCP 拆包，覆盖 `reasoning_content`、`reasoning`、跨 chunk `<think>` 标签与 JSON 兜底。
- 迁移：`0008`、`0009` 均在独立临时数据库用 CLI 实测 `up → down → up`（列增删正确、版本 clean）并已应用到开发库（当前 `version: 9 (clean)`）。E2E 用的临时数据库、ES 索引、MinIO bucket 已全部删除。
- 前端：`node --test tests/*.mjs` → **21 passed**（协议、live store、并发与停止同步、打字机追赶与唤醒、非饥饿限帧、练习防剧透）；`npm run build`（含 `tsc --noEmit`）通过，无 `INEFFECTIVE_DYNAMIC_IMPORT` 警告。
- 真实 Chrome（browser-use，隔离环境 + 本地假 OpenAI 流式服务 + 真实上传课件入库）实测通过：
  - `reasoning_content` 实时流入思考面板、首字前收起并显示耗时；`<think>` 标签在 2 字节拆流下仍被正确剥离，思考里的 `[9]` 不出现在引用按钮中，正文 `[1][2]` 可点击展开对应切片。
  - 前台正文长度递增平滑输出，流式中途点击“步骤 2”后后续 token 不再重置选中步骤；刷新并重进会话后 `已思考 Xs` 与思考原文完整保留。
  - 停止按钮 163ms 内同步部分正文并显示“已停止生成”，刷新后仍在、无练习卡、假上游记录到连接取消。
  - 切会话后原会话侧栏显示呼吸圆点与后台生成提示，当前会话可正常输入，切回可停止。
  - 复习卡流式只显示题干、不泄露表格答案，完成后渲染 `<Deck>` 且默认隐藏答案、翻看后显示答案与来源。
  - 深色、浅色主题与 390px 窄屏布局正常，无横向滚动条；上滑后“回到底部”按钮正常显示并回到距底 0px。

## 已知限制

- 被动解析只能展示模型实际返回的思考字段/标签；上游模型本身不输出思考时，前端只显示“正在思考”阶段与计时，不编造思考内容。
- 后端 `status='stopped'` 只在已有非空正文时落库；检索中或思考中停止只保留用户提问（前端不做空白占位持久化）。
- 后台任务（文档入库、记忆提炼）仍是进程内 `BackgroundTasks`；若 API 进程本身被强杀，进行中的流会中断，只有已执行断连分支写入的部分内容能保留在数据库中。
