# F10 复习卡、小测与 FSRS 调度技术方案

- 状态：已批准待开发（2026-12-23）；尚未实现；2026-12-25 增加文档替换后的 SOURCE_SUPERSEDED，只停用不迁移
- 日期：2026-12-23
- 前置：F04/F07/F08/F09/F11
- 责任：复习与学习功能负责人

## 1. 范围

从课程证据生成概念、对比、填空和单选复习卡；用户确认、编辑、停用、复习；小测作答后服务端判分；FSRS 调度和不可变日志。无来源开放题不做自动判分，通用知识/记忆/摘要不能作为卡片依据。

## 2. 数据模型

### `review_cards`

```text
id, owner_id, course_id, subject_key,
card_type CONCEPT/COMPARISON/CLOZE/SINGLE_CHOICE,
prompt TEXT, answer TEXT, choices_json NULL, explanation TEXT,
source_chunk_ids JSONB, source_message_id NULL,
generator_profile_fingerprint, content_hash,
status DRAFT/ACTIVE/ARCHIVED/SOURCE_UNAVAILABLE/SOURCE_SUPERSEDED,
version INTEGER, created_at, updated_at, archived_at
```

卡片独立来源表 `review_card_sources(card_id, chunk_id, document_version_id, quote, ordinal)` 用于权限/版本/失效校验。证据属于当时活动版本；文档删除后标 `SOURCE_UNAVAILABLE`，文档被新版本替换后依赖旧版本的 DRAFT/ACTIVE 卡标 `SOURCE_SUPERSEDED`，历史仍可查但不进入新队列。首版只支持用户重新生成卡片，不做自动映射迁移。

### `quizzes`

`id, owner_id, course_id, source_message_id?, generator_profile, status, version, created_at`。题目与答案按独立表保存，避免公开查询误带答案：

```text
quiz_questions
  id, quiz_id, ordinal, question_type SINGLE_CHOICE,
  prompt, choices_json, correct_choice_id,
  explanation, source_chunk_ids JSONB
```

服务端判分使用 `correct_choice_id`；公开 DTO 只包含 `id, ordinal, question_type, prompt, choices_json, source_citations`，绝不序列化正确选项或解释。`source_chunk_ids` 同时有 `quiz_question_sources(question_id, chunk_id, document_version_id, quote)` 约束归属与原文。首期小测使用单选，概念/填空只用于复习卡自评，不混入客观分数。

### `quiz_attempts`

`id, quiz_id, owner_id, answers_json, score, per_question_feedback, idempotency_key, submitted_at`，同用户/尝试幂等。

### `review_schedules`

```text
card_id UNIQUE PK, owner_id, state, stability, difficulty,
due_at, last_reviewed_at, elapsed_days, scheduled_days,
learning_step, reps, lapses, fsrs_version, parameters_json,
version INTEGER
```

### `review_logs`

`id, card_id, owner_id, rating, response_text?, response_correct?, response_time_ms, previous_schedule_json, next_schedule_json, reviewed_at, idempotency_key`。日志不可修改，评分与自评明确区分。

## 3. 卡片生成与确认

### 单张从回答制卡

1. 验证消息和课程归属、消息状态为 COMPLETED，只读取 course_answer，不读取 general_content；失败/中断前缀不能制卡。
2. 加载消息已校验引用/活动版本 chunks；无有效引用拒绝。
3. 调用 learning/默认 chat profile，输出固定 Schema 草稿。
4. 校验结构、题目/答案一致、选项数量、唯一正确答案、quote 与 chunk、课程/版本。
5. 保存 DRAFT，用户确认后 ACTIVE；从单张合法回答生成可默认预览后确认，不自动产生到期卡。

### 批量知识点制卡

- 请求 `{course_id, subject/topic or document_version_id, count<=20}`。
- F07 检索有界证据，按主题分组生成 DRAFT；任务幂等键固定请求/profile。
- 自动校验后用户批量选择加入；失败项显示原因，不将部分成功伪装全部成功。
- 重复以课程+类型+规范化问题/答案 hash 检测；重新生成不覆盖历史作答，必要时创建新 card version。

## 4. 小测协议

- 生成后服务端保存答案和解释，前端 `GET /quizzes/{id}` 只返回 quiz_id、题目、选项、来源引用和版本。
- 作答前 SSE/HTML/客户端初始状态均不包含 correct_answers/explanations，不用 CSS 隐藏代替保密。
- `POST /quizzes/{id}/attempts` 使用 Header `Idempotency-Key`，Body 为 `{answers}`；服务端计算单选正误、分数和解释，保存后返回。与其他写接口一样，不在请求体重复定义另一套幂等键。
- 非客观题仅允许自评/人工反馈，不让模型自由判分后直接改 MASTERY。
- 重复提交同 key 返回原结果；不同答案同 key 409；不同尝试保留历史。

## 5. FSRS 适配

优先使用维护中的 Python `fsrs` 库，锁定版本并阅读官方文档；若依赖验证不通过，再按公开公式实现纯函数并用官方参考向量逐例校验。不得凭记忆手写未经测试公式。

统一适配器：

```python
schedule_review(previous: ScheduleSnapshot,
                rating: Literal["AGAIN", "HARD", "GOOD", "EASY"],
                reviewed_at: datetime) -> ScheduleSnapshot
```

- 新卡创建默认 schedule，参数和库版本随 schedule 保存。
- 概念/填空先作答再翻转，由用户自评 AGAIN/HARD/GOOD/EASY；不伪装客观正误。
- 单选服务端先判 `response_correct`，学生再选熟悉度；FSRS 只使用 rating，不叠加隐藏转换。
- UTC 比较到期，界面按用户时区显示；跨日使用 UTC 日期计算规则并记录。
- 不做少数据个性化参数训练，初版固定默认参数并做模拟。

## 6. 提交事务

1. 验证用户/卡片 ACTIVE、来源仍为当前活动版本且未标 `SOURCE_UNAVAILABLE/SOURCE_SUPERSEDED`、评分、耗时和幂等键。
2. `SELECT schedule FOR UPDATE` 锁定当前卡；如果 key 已存在返回原日志/调度。
3. 用固定当前 UTC 和 FSRS adapter 计算 next snapshot。
4. 同事务追加 review_log、更新 schedule/version、追加 learning_event 和必要的记忆规则任务。
5. 提交后返回新 due_at/state；并发重复不重复推进。

HARD 记录自评但不计客观正确；AGAIN 形成复习需求；客观单选和可判分小测按 F09 同主题不同卡、跨日规则更新记忆。

## 7. 队列与页面

`GET /courses/{id}/review-queue?limit=20`：ACTIVE、due_at<=now、来源仍为当前活动版本，排除 `SOURCE_UNAVAILABLE` 与 `SOURCE_SUPERSEDED`；按逾期时长、学习目标/主题、due_at、card_id 稳定排序。队列显示真实剩余数，卡片包含来源入口。

复习页流程：显示题目→输入/选择→查看答案（非判分题）→选择四种评价→提交→显示下次时间。禁止重复点击导致重复提交；断网后可查询幂等结果。

卡片编辑保存新版本，涉及答案/来源改变时重置或保留调度的策略必须在 UI 明示：首期内容实质变化创建新卡并归档旧卡，仅错字修正可保留调度。

## 8. API

以下路径均带 `/api/v1` 前缀。

```text
POST /courses/{id}/review-cards
GET  /courses/{id}/review-cards
GET/PATCH/DELETE /review-cards/{id}
POST /review-cards/{id}/activate
GET  /courses/{id}/review-queue
POST /review-cards/{id}/reviews
GET  /review-cards/{id}/logs
GET  /quizzes/{id}
POST /quizzes/{id}/attempts
```

所有写接口 CSRF/幂等/归属；删除为归档，不抹除日志。来源失效、文档替换、文档删除和课程归档禁止新作答但保留历史可见性。替换后卡片仅支持重新生成，历史作答记录保持不变。

## 9. 验收

1. 卡片每题/答案/解释有合法课程证据；通用知识/记忆/跨课程引用不能通过。
2. 小测答案在提交前不出现在网络、SSE、HTML 或客户端 store。
3. FSRS 参考向量、新卡/四评分/重学/逾期/跨日/固定时钟通过。
4. 重复/并发提交不重复日志或推进；事务失败不留下半更新。
5. 自评不伪装客观掌握，F09 规则边界和跨课程隔离正确。
6. 来源删除/替换后卡片停用，编辑实质内容不改写历史作答，模型配置失效仍可复习已有卡；替换后不自动迁移来源。
