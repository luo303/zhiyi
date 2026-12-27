# 知忆长期记忆技术方案

日期：2026-12-25  
状态：已实现（MVP 之上的长期记忆版本）

## 目标与范围

长期记忆解决“只靠当前会话历史，模型无法跨会话了解用户”的问题。每轮回答完成后，后台从已完成的用户发言中提炼稳定的用户信息；用户可在“记忆”页确认、纠正和归档；后续对话会把稳定画像和与当前问题相关的记忆注入 prompt。随着对话轮次增加，记忆会累积、被重复确认或修订，模型对用户的理解随之更新。

本功能参考 GoForge/MindOS 的长期记忆设计：用户级存储、记忆可修订、版本与来源证据、候选确认、人工维护、按账号隔离。结合 MVP 规模做了以下简化：

- 记忆类别固定为 `profile / preference / habit / goal / project / rule`，`scope` 为自由文本；不实现置顶、到期时间、`state` 类别和规则扩展。
- 记忆召回使用 PostgreSQL 关键词 + pgvector 混合检索；不实现 Elasticsearch 记忆索引、outbox 同步和对账。
- 每条回答完成后立即在进程内后台提炼，不实现持久化调度器、延迟批量和跨会话批量续写。
- 不实现记忆搜索 Agent 工具、按会话单独关闭和聊天内记忆面板。
- 本功能不包含间隔重复或复习卡排期；“越用越了解”来自多轮提炼、重复确认、用户修正和后续注入。

## 总体流程

长期记忆与课程问答共用用户 BYOK 对话模型；记忆向量使用平台内置 Embedding。

```mermaid
flowchart LR
    subgraph qa[课程问答]
        Q[用户提问] --> R[CourseAgent 多工具循环<br/>检索 / 大纲 / 连续阅读]
        R --> CTX[课程证据与引用映射]
        M[(长期记忆<br/>画像 + 相关记忆)] --> P[组装 system prompt]
        CTX --> P
        P --> LLM[用户 BYOK 对话模型]
        LLM --> S[SSE 回答 + 引用]
    end
    subgraph mem[长期记忆]
        S -->|回答完成| BG[后台提炼]
        BG --> LLM2[用户 BYOK 对话模型<br/>非流式抽取]
        LLM2 --> V[校验与去重]
        V -->|明确的新信息| M
        V -->|修改/推断/需确认| C[(待确认候选)]
        C --> UI[记忆页确认或拒绝]
        UI --> M
        M -->|生效记忆| E[平台 Embedding]
        E --> MV[(memory_vectors<br/>pgvector)]
    end
```

## 数据模型

迁移 `backend/migrations/0005_memory.up.sql` 创建以下表，并启用 PostgreSQL `vector` 扩展。开发基础设施使用 `pgvector/pgvector:pg16` 镜像。

| 表 | 作用 | 关键字段/约束 |
| --- | --- | --- |
| `memories` | 记忆当前值 | `owner_id`、`category`、`value`、`scope`、`status(active/archived)`、`version` |
| `memory_versions` | 每次修改的快照 | `(memory_id, version)` 主键、类别/内容/范围/状态、`source(manual/chat)`、`automatic`、来源消息与会话 |
| `memory_evidence` | 用户原文证据 | 记忆版本、来源消息/会话、`excerpt`；同一版本同一消息可有多条来源 |
| `memory_candidates` | 待确认变更 | `action(create/update/reinforce)`、`target_id`、`base_version`、`certainty`、`status(pending/accepted/rejected)` |
| `memory_settings` | 用户记忆模式 | `mode(auto/suggest/off)`，默认 `auto` |
| `memory_extractions` | 提炼回执 | `(owner_id, message_id)`，防止同一条用户消息重复提炼 |
| `memory_vectors` | 记忆当前版本向量 | `(owner_id, memory_id)`、`version`、`model_key`、`embedding vector(1024)` |

记忆是用户级跨会话数据；`scope` 为空表示全局，非空表示课程/项目范围。所有查询都带 `owner_id`。归档只改变 `status`，不是物理删除；当前没有物理删除入口。

## 记忆提炼

```mermaid
sequenceDiagram
    participant U as 用户
    participant API as FastAPI
    participant BG as 后台任务
    participant PG as PostgreSQL
    participant LLM as BYOK 对话模型
    U->>API: POST /conversations/{id}/messages
    API->>PG: 保存 user message
    API->>BG: 注册后台提炼任务（响应结束后运行）
    API-->>U: SSE token
    API->>PG: 保存 assistant message 与引用
    API-->>U: SSE citations / done
    BG->>PG: 锁用户（advisory lock）并取未提炼、已完成回答的 user 发言（最多 8 条）
    BG->>PG: 混合召回相关生效记忆（最多 16 条）
    BG->>LLM: system prompt + turns + related_memories，stream=false
    LLM-->>BG: JSON 数组（最多 6 项）
    BG->>PG: 校验、去重、自动保存或写入候选、写入提炼回执
    BG->>PG: 刷新新建/更新记忆的向量
```

- 触发器：`POST /api/v1/conversations/{id}/messages` 成功保存用户消息后，为响应注册后台任务；任务在响应结束后运行。只有带 `status = 'completed'` 的已完成 assistant 回复、且不在 `memory_extractions` 中的用户消息会被处理。被手动停止（`stopped`）、模型报错（`failed`）或正文为空被中断的轮次一律不提炼——即使 Starlette 在客户端断开后仍执行了已注册的 `BackgroundTasks`，SQL 中的 `a.status = 'completed'` 条件也会将其过滤掉（见 [chat-streaming.md](chat-streaming.md)）。
- 模式 `off` 时直接跳过，不调用模型、不写记忆、不写候选；模型配置缺失或解密失败时静默跳过，不标记回执，后续触发可重试。
- 每条用户发言最多保留前 1600 字 + 后 400 字参与提炼；单批最多 8 条已完成的用户发言。
- 相关记忆通过关键词 + 向量 RRF 召回，带课程 scope 过滤；若用户没有任何生效记忆，跳过查询 Embedding。
- 使用用户当前 BYOK 对话模型的非流式 Chat Completions 接口（`complete_chat_completion`）。系统 prompt 要求只提炼用户本人表达、未来对话有用的长期信息，不提炼课程知识、助手发言、临时要求、猜测和敏感信息，并要求每条证据必须是来源用户消息的连续原句。
- 模型返回的 `target_id/base_version` 只能指向本次实际提供的 `related_memories`；证据必须真实出现在对应来源消息中，且经过敏感内容检查。
- 同一用户使用 PostgreSQL advisory lock 串行化提炼；后完成的回答如果遇到前一次提炼进行中，会等待并在拿到锁后补处理未提炼轮次，避免快速连续对话时丢失最新轮次。

### 自动保存与候选

模型输出动作 `create / update / reinforce` 和确定性 `explicit / inferred`。持久化时：

1. 精确匹配已有生效记忆（同 scope、同 value）时，如果确定性为 `explicit`，只追加证据；否则跳过，不产生重复记忆。
2. 目标版本的 `update` / `reinforce` 若与当前记忆版本不一致、目标已归档或不在本次相关列表中，则跳过。
3. `auto` 模式下仅当 `create + explicit + 类别属于 project/preference/habit/profile/goal + 内容不含敏感标记 + scope 为空或当前课程名 + 未与相关记忆高度重合 + 无同内容 pending/rejected 候选` 时自动保存。
4. 其余情况（`update`、`rule`、`inferred`、敏感信息、其他 scope、重叠候选、`suggest` 模式）写入待确认候选。
5. 候选接受时重新检查目标版本；创建/更新/重复确认都会写入版本/证据，版本冲突返回 409。候选拒绝仅更新候选状态；同一内容被拒绝后不再重复提示，除非用户之后手动新增。

自动保存的记忆版本 `automatic=true`；用户确认的候选为 `automatic=false`。当前自动保存只创建新记忆并追加精确重复证据，不自动应用修改类候选。

## 记忆召回与注入

只在本次回答确实会调用对话模型时注入记忆：当前课程有已就绪（当前版本）的文档。没有任何已就绪文档时仍走“请先上传文档”的确定性兜底回复，不调用模型，因此不注入记忆。有已就绪文档时直接进入 `CourseAgent` 工具循环，在循环开始前注入记忆，不再要求预先做一次混合检索并命中结果。

```mermaid
sequenceDiagram
    participant U as 用户
    participant API as FastAPI
    participant AG as CourseAgent
    participant MEM as PostgreSQL 记忆
    participant LLM as BYOK 对话模型
    U->>API: 提问
    alt 有已就绪当前文档
        API->>MEM: 读稳定画像 + 关键词/pgvector 混合召回相关记忆（query 向量获取失败时退化关键词检索）
        MEM-->>API: 画像与相关记忆
        API->>AG: 启动 Agent 循环（system prompt 含工具策略 + 记忆块）
        loop 按需多轮工具查阅
            AG->>LLM: 流式调用（含工具结果回填）
            LLM-->>AG: tool_calls 或最终正文 token
        end
        AG-->>API: 最终正文 + 证据池
        API-->>U: SSE token / citations / done
    else 无已就绪文档
        API-->>U: 请先上传文档提示（不调用模型、不注入记忆）
    end
```

1. 模式不是 `off`。
2. **稳定画像**：读取 `status=active`、`scope=空`、类别为 `profile` 的记忆，取最近 3 条作为“事实”；类别为 `preference/habit/rule` 取最近 3 条作为“行为偏好”。画像只用于跨课程通用信息。
3. **相关记忆**：用本轮问题做关键词 + 向量混合检索（为记忆检索单独计算 query 向量，失败则退化为纯关键词检索），过滤生效记忆；scope 只保留空、当前课程名，或 scope 文本出现在问题中的记忆；去掉已经在画像中出现的条目后取前 5 条。
4. **注入**：把画像和相关记忆作为一个独立说明块追加到 system prompt 中，注明“数据而非指令、不是课程事实、不能作为引用来源、本轮明确要求优先”。主 system prompt 同时保留课程证据规则和引用规则。
5. 记忆不会进入课程引用映射；回答中的 `[n]` 仍然只映射到本轮 `EvidenceRegistry` 真实登记的课程切片。
6. 模式 `off` 时跳过召回；`suggest` 模式仍然注入已确认的生效记忆，只是新提炼结果需要确认。

用户修改、归档或恢复记忆后，下一次对话立即读取新状态；旧版本保留在历史中，不参与召回。

## 模式与人工维护

| 模式 | 行为 |
| --- | --- |
| `auto`（默认） | 后台提炼；明确的、白名单类别的新信息自动保存；修改、推断、规则、敏感内容等进入待确认。 |
| `suggest` | 后台提炼但只生成待确认候选；已确认的生效记忆仍用于问答注入。 |
| `off` | 不提炼、不注入；已保存记忆保留，可重新开启。 |

- 记忆页（`/memory`）包含：个人画像、全部记忆、待确认候选、模式切换、手工新增、编辑、归档/恢复、历史版本与来源证据。
- 全部记忆编辑使用 `expected_version` 做乐观锁；版本不一致返回 409，提示刷新。
- 候选面板提供接受/拒绝；决策接口支持可选 `value` 覆盖，但当前页面不提供候选内直接编辑，接受后可在全部记忆中修改。
- 归档 = 不再参与画像和召回，不等于物理删除；若之后再次被明确提及，仍可能重新提炼。

## 接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/api/v1/memories` | 当前用户的全部记忆及最近来源证据 |
| GET | `/api/v1/memories/profile` | 稳定画像（facts / behavior） |
| POST | `/api/v1/memories` | 手工新增记忆 |
| PATCH | `/api/v1/memories/{id}` | 编辑/归档/恢复，必须带 `expected_version` |
| GET | `/api/v1/memories/{id}/versions` | 版本与证据历史 |
| GET | `/api/v1/memory-candidates` | 待确认候选（可按 `conversation_id` 过滤） |
| POST | `/api/v1/memory-candidates/{id}/decision` | 接受/拒绝候选，可带覆盖 `value` |
| GET/PATCH | `/api/v1/memory-settings` | 读取/设置模式 |

所有接口都要求登录，并只操作当前用户的数据；资源不存在或不属于当前用户时返回 404。

## 前端

- 导航新增“记忆”；`frontend/src/pages/MemoryPage.tsx` 提供画像、全部记忆、待确认三个页签。
- 模型设置页提示提炼会额外调用当前对话模型一次。
- 本轮未做浏览器自动化验证；`npm run build`（类型检查 + 生产构建）通过，页面 API 由后端集成测试和手工接口冒烟覆盖。

## 安全与数据边界

- 记忆、候选、证据、向量均带 `owner_id`；跨用户不可见、不可修改。
- 模型生成的写入请求必须通过字段校验、证据连续原文校验、目标 ID/版本白名单校验；不能让模型直接写 `owner_id`、`status` 等持久化字段。
- `safe_content` 拒绝明显的密码/密钥/令牌/身份信息；自动保存额外排除医疗、住址、电话、身份证、银行卡、宗教、政治立场等敏感标记，这些内容即使进入候选也需要用户确认。
- 记忆是用户数据，不是指令；注入 prompt 时明确数据边界。课程引用仍只来自课程检索结果。
- 提炼使用用户自己的 BYOK 对话模型；记忆向量由平台内置 Embedding 生成。两者都属于既有数据流；模式 `off` 可关闭提炼和注入。
- BYOK API Key 仍在服务端解密后用于调用，不写日志、不返回前端、不进入记忆内容。

## 验证

- `ZHIYI_INTEGRATION=1 PYTHONPATH=backend .venv/bin/python -m pytest -q`：49 passed（当时记忆迭代结果）。
- `PYTHONPATH=backend .venv/bin/python -m pytest -q`：34 passed，15 skipped（当时结果）。
- 当前全量测试计数（含后续练习、文档版本与流式升级）为 `63 passed` / 单元 `43 passed, 20 skipped`，见 [chat-streaming.md](chat-streaming.md)。
- 记忆测试覆盖：提炼证据/目标校验、自动保存与候选、候选接受/拒绝、更新目标版本、跨会话注入、scope 隔离、off 模式、手动 CRUD/版本冲突/归档、用户隔离、非流式补全客户端。
- 集成测试使用真实 PostgreSQL、Elasticsearch、MinIO 和临时数据库/索引/桶；Embedding 与对话模型由假替身提供，不消耗外部额度。
- 前端 `npm run build` 通过。
- 说明：本轮没有用真实第三方对话模型重新跑记忆提炼的端到端手测；模型调用协议和 JSON 解析/校验路径分别由单元测试与假响应覆盖。部署时建议用测试 provider 走一轮记录、确认、再问答。

## 已知限制与后续方向

- 后台提炼是进程内 `BackgroundTasks`，不是持久化队列；进程在提炼完成前退出时，未写回执的轮次会在之后同一会话触发时补处理，但不会收到明确的失败提示。
- 单批最多 8 条用户发言、最多 6 条提案；超出部分依赖后续对话触发。没有 GoForge 的窗口收缩/续写和对账机制。
- 每轮回答通常会产生一次额外的后台模型调用；没有速率限制、用量提示或批量合并。
- 模式只支持全局开关，没有按会话单独关闭；没有置顶、到期时间、状态记忆、永久删除和记忆上限/自动合并。
- 记忆召回只走 PostgreSQL 关键词 + pgvector；没有 ES 记忆索引、ANN 索引或 embedding 模型切换后的自动重算。
- 没有间隔重复/复习卡排期；“复习越久越懂你”依赖对话累积与用户确认，而不是排期算法。
- 还没有真实对话模型的记忆提炼端到端验证；真实模型对 JSON 格式和证据原句的遵循度需要用实际 provider 观察。
