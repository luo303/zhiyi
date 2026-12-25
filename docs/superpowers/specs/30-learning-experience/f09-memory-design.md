# F09 长期学习记忆与滚动摘要技术方案

- 状态：已批准待开发（2026-12-23）；尚未实现；2026-12-25 调整事件去重、全局记忆 NULL 唯一和按类型主题基数
- 日期：2026-12-23
- 前置：F03/F04/F08/F11
- 责任：学习记忆负责人

## 1. 目标与边界

从跨会话学习行为形成可查看、纠正、遗忘的记忆，并用于表达偏好、学习目标和复习提示。课程事实仍只能来自活动课件，记忆不是事实来源。跨课程默认隔离，只有用户明确声明的全局表达偏好可跨课程。

不将闲聊、模型猜测或敏感身份永久保存；不通过“问模型是否记得”代替数据库与下一请求行为验证。

## 2. 数据模型

### `learning_events`

```text
id UUID PK, owner_id, course_id NULL, conversation_id NULL,
type VARCHAR(48), payload_json JSONB,
source_message_id UUID NULL, source_review_log_id UUID NULL,
dedup_key VARCHAR(160) NOT NULL,
occurred_at, created_at,
UNIQUE(owner_id, type, dedup_key)
```

事件追加、不可修改，类型至少：`QUESTION_COMPLETED, EXPLICIT_PREFERENCE, LEARNING_GOAL, MEMORY_CORRECTED, MEMORY_FORGOTTEN, QUIZ_GRADED, REVIEW_RATED, USER_FEEDBACK`。payload 有版本、大小限制和白名单字段，不能含密钥或任意模型指令。

`dedup_key` 由领域规则生成并冻结，例如消息完成事件用 `message:{message_id}`、复习评价用 `review:{review_log_id}`、手动纠错/遗忘用 `request:{idempotency_key}`。可空来源列只用于审计，不能承担唯一性；`NULLS NOT DISTINCT` 对两个来源都为空的合法事件会误判重复，因此事件必须使用 `dedup_key`。

### `memory_candidates`

`id, owner_id, course_id?, topic_id?, type, assertion_key, content, source_event_ids, evidence_summary, extractor_profile, confidence, status, failure_code, idempotency_key, created_at, resolved_at`。状态 `PENDING/ACCEPTED/REJECTED/CANCELLED/FAILED`。

### `memories`

```text
id UUID, owner_id, course_id NULL, topic_id UUID NULL, type, assertion_key VARCHAR(160),
content TEXT, status CANDIDATE/ACTIVE/SUPERSEDED/FORGOTTEN/REJECTED,
confidence REAL, evidence_event_ids JSONB,
source USER_CONFIRMED/RULE_DERIVED/MODEL_EXTRACTED/REVIEW_DERIVED,
version INTEGER, valid_from, last_confirmed_at,
supersedes_id UUID NULL, forgotten_at NULL,
created_at, updated_at
```

### `course_topics`

`id UUID PK, course_id, parent_id NULL, title, normalized_key, source_heading_path JSONB NULL, created_at, updated_at`，`UNIQUE(course_id, normalized_key)`。主题 ID 在课程内稳定，PPT 标题路径只用于首次创建/匹配候选，不作为记忆身份。

当前记忆唯一性与基数按类型定义：

- `MASTERY`、`REVIEW_NEED`：`(owner_id, course_id, type, topic_id)` 的 ACTIVE 部分唯一索引，使用 `NULLS NOT DISTINCT`；每个主题一条当前记忆。
- `MISCONCEPTION`、`EXPLICIT_PREFERENCE`、`LEARNING_GOAL`：`(owner_id, course_id, type, topic_id, assertion_key)` 的 ACTIVE 部分唯一索引，使用 `NULLS NOT DISTINCT`；同一主题允许多条不同断言，同一断言不重复。
- `SESSION_CONTEXT` 是会话临时状态，不写入稳定 `memories`。
- 全局记忆 `course_id IS NULL` 通过 `NULLS NOT DISTINCT` 保证同一 owner/type/断言不重复；课程级与全局记忆不互相覆盖。

历史版本通过状态和 `supersedes_id` 追踪；只有 ACTIVE 可进入新上下文。更新时先锁目标主题/断言并取代旧 ACTIVE，再插入新 ACTIVE，避免部分唯一索引冲突。

## 3. 事件与提炼链路

1. F08/F10 业务事务追加事件；失败/截断回答不产生稳定记忆。
2. 规则判断是否需要提炼。明确偏好/目标/纠正/遗忘可同步写入，无需 LLM。
3. 其他事件创建 `MEMORY_EXTRACT` 任务，幂等键为来源事件 ID + extractor_profile。
4. Worker 加载本人 learning 模型配置和事件，输出候选 `{type,topic_id?,assertion_key,content,evidence_event_ids,confidence}`。
5. 服务端 Schema、类型准入、来源归属、敏感信息、课程边界校验。
6. 生效前短事务再次检查 capture 开关、目标当前版本、遗忘/纠正时间和任务有效性，再插入/取代。
7. 生成/更新复习需求交由 F10 确定性规则处理。

模型配置失效时保留事件并停止模型提炼，不阻止回答或已有复习；不将模型推断自动升级成永久能力标签。

## 4. 类型准入

| 类型 | 生效条件 | 使用 |
| --- | --- | --- |
| `EXPLICIT_PREFERENCE` | 用户明确表达，可全局/课程 | 只调整表达 |
| `LEARNING_GOAL` | 用户明确目标与时间 | 复习优先级，不推断成绩 |
| `MISCONCEPTION` | 可判分错误或用户具体自述误解 | 讲解提示、推荐复习 |
| `REVIEW_NEED` | 同主题至少 2 道不同卡错误 | 复习排序 |
| `MASTERY` | 至少 3 道不同卡正确，横跨 2 个复习日 | 降低优先级；新错误可取代 |
| `SESSION_CONTEXT` | 当前会话临时状态 | 不进入稳定记忆 |

非客观问答模型判分不直接更新 MASTERY；HARD 不作为独立正确证据。阈值是首版可调配置并记录规则版本，不宣称科学掌握测量。

## 5. 主题归一化

主题使用 `topic_id`：首版可由来源 chunk 的规范化 heading_path 或用户操作对象自动创建/匹配 `course_topics`；模型只能建议别名，不能跨章节自行建立事实映射。无法可靠归类时保留消息/文档级候选，不强行聚类；不得只用 PPT 标题路径作为记忆身份。

`assertion_key` 按类型生成：误解/偏好/目标使用规范化断言内容或稳定业务键；掌握/复习需求使用类型固定值（由前述类型唯一索引约束主题基数）。同义词和主题合并需人工确认；主题不得跨课程共享 ID，即使名称相同。

## 6. 读取与个性化

1. 过滤 owner、course、ACTIVE、类型、主题/近期证据；加入全局明确表达偏好。
2. 按与当前 chunk heading/主题相关度、证据强度、时间排序，限制条数和 token。
3. 输出结构化块，区分“用户明确说”与“系统推断”；内容作为不可信上下文数据。
4. 与当前问题无关的记忆不加入；关闭 personalization 完全不读取稳定记忆。
5. 可显示“根据你之前的疑问……”提示，必须能展开来源；记忆不能替代课程引用。

## 7. 纠正、遗忘和关闭

- 查看：按课程/类型/状态分页，展示来源事件与更新时间。
- 纠正：`PATCH /memories/{id}` 保存纠正事件、新 ACTIVE 版本、旧 SUPERSEDED；下一请求立即使用新内容。
- 遗忘：DELETE 语义为状态 `FORGOTTEN`，事务完成后任何上下文装配排除；不是仅前端隐藏。首版界面文案明确“不再用于回答”，不等于物理删除；物理 purge 不在首版范围。
- capture off：停止新提炼，PENDING 候选 CANCELLED，任务执行时再次检查。
- personalization off：停止读取，不删除已有记忆。
- 批量清除是独立显式操作；永久隐私删除策略与审计最小保留另由部署配置说明。

竞态处理：以 `settings_updated_at/记忆版本` 和数据库行锁判定，旧 Worker 即使在关闭前已生成候选，也不能在关闭/遗忘后激活。

## 8. 滚动摘要

- 触发：会话未摘要消息数或 token 超阈值，创建 `SUMMARIZE_CONVERSATION` 任务。
- 输入只含连续、完整、已提交消息，记录起止 ID 和前摘要版本。
- 新摘要保存时必须满足 `summary_through_message_id` 连续、当前 summary_version 未改变、会话未归档；否则重算或丢弃。
- 摘要只用于上下文，不进入课程事实引用或稳定记忆。失败保留旧摘要和最近消息，不阻塞回答。

## 9. API

以下路径均带 `/api/v1` 前缀：`GET /courses/{id}/memories`、`GET/PATCH/DELETE /memories/{id}`、`GET/PATCH /courses/{id}/memory-settings`。纠正/遗忘需要 CSRF/幂等，返回新版本状态；审计详情仅本人。

## 10. 验收

1. 明确偏好跨会话生效，纠正/遗忘下一请求排除旧值；事件重复写入不产生重复行，同主题多条误解可共存、掌握仍单条。
2. 关闭 capture/personalization 与 Worker 并发写入无竞态泄漏。
3. 课程/用户隔离、来源事件归属、候选准入与推断状态正确。
4. 模型非法 JSON/配置失效不影响回答，重试不重复记忆。
5. 摘要连续、版本冲突可恢复，摘要不冒充事实。
6. 检查数据库真实状态与下一请求上下文，不只询问模型“记得吗”。
