# F04 PostgreSQL 持久任务与恢复技术方案

- 状态：T03 已合并 `main`（2026-12-25）；T05 已扩展注册 `cleanup_document` 与 `ingest_document` 占位 handler
- 日期：2026-12-23
- 前置：F00/F01
- 责任：平台/Worker 负责人

## 1. 目标

为文档入库、Embedding、索引发布、记忆提炼、复习生成、清理和恢复提供持久、可重入任务。后台任务不依赖 API 进程内线程或内存队列保证完成；实时问答由 API 进程直接流式执行（F08），不进入本任务队列。首期不引入 Redis/Kafka。

## 2. 事务性 Outbox 与统一任务表

### 2.1 数据库事务边界

所有“业务状态改变 + 需要后续工作”的操作必须在**同一个 PostgreSQL 数据库事务**中写入业务记录、任务/outbox 和必要审计。禁止先提交业务记录、再另起事务创建任务，否则中间崩溃会永久丢失后续工作。

```text
BEGIN
  写入业务状态/目标版本
  写入 outbox_event（事实类型、聚合 ID、generation、event_id）
  写入/关联 job_task（执行类型、幂等键、重试策略）
  写入审计记录
COMMIT
```

PG 外部没有“可回滚的 ES/MinIO/模型事务”。Outbox 保证工作不丢，但不自动保证只做一次；投递至少一次，handler 必须幂等。

`outbox_events` 保存已提交事实：`id, owner_id, course_id?, event_type, aggregate_type, aggregate_id, generation, payload_json, job_task_id, created_at`。`job_tasks` 保存可执行状态；事件不可变，任务状态可重试。若一个任务只用于单次后台工作且事件审计已保存在领域事件表，可让任务行同时承载 outbox 语义，但必须满足同事务、稳定事件 ID、不覆盖审计历史和幂等消费。

### 2.2 统一任务表

```text
job_tasks
  id UUID PK,
  owner_id UUID NOT NULL,
  course_id UUID NULL,
  task_type VARCHAR(64) NOT NULL,
  aggregate_type VARCHAR(40) NOT NULL,
  aggregate_id UUID NOT NULL,
  idempotency_key VARCHAR(160) NOT NULL,
  payload_json JSONB NOT NULL,
  status VARCHAR(24) NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL,
  lease_owner VARCHAR(128) NULL,
  lease_token UUID NULL,
  lease_expires_at TIMESTAMPTZ NULL,
  next_attempt_at TIMESTAMPTZ NOT NULL,
  started_at, completed_at, last_heartbeat_at NULL,
  last_error_code VARCHAR(80) NULL,
  last_error_detail TEXT NULL,
  created_at, updated_at TIMESTAMPTZ,
  UNIQUE(task_type, aggregate_id, idempotency_key)
```

索引：`(status, next_attempt_at)`、`(aggregate_type, aggregate_id)`、`(owner_id, course_id, created_at)`。状态：`PENDING / LEASED / RETRY_WAIT / SUCCEEDED / FAILED / DEAD_LETTER / CANCELLED`。

payload 只含资源 ID、稳定内容/配置指纹和必要的非秘密参数，不含明文密钥、完整对话或大文件。`owner_id/course_id` 由创建时服务端验证，Worker 执行时重新加载并检查资源当前归属/状态。

## 3. 领取与租约

单 Worker 流程：

1. 短事务选取一个 `PENDING` 或到期 `RETRY_WAIT`，或租约已过期的 `LEASED` 任务，`FOR UPDATE SKIP LOCKED`。
2. `attempts += 1`，生成随机 `lease_token`，设置 `status=LEASED`、`lease_owner` 和过期时间；提交。
3. handler 开始执行，后台按固定间隔续租；续租条件为 `(id, lease_token)`，失败即失去任务所有权。
4. 长步骤分批执行，每批之后检查租约、取消状态和目标 `generation`；提交业务写入前用同一事务验证 `(task_id, lease_token, attempts)` 和目标代次。影响行数为零表示失去任务所有权，不能提交结果。
5. 成功在同一事务写业务结果、任务 `SUCCEEDED` 和必要 outbox/审计；失败按分类重试。

默认建议租约 60 秒、心跳 20 秒、最大 5 次尝试；真实任务执行上限和批大小经压测调整。退避为 `min(300, 2 ** (attempts - 1)) + random(0, 5)` 秒；所有常量在设置中，不藏在 handler。

## 4. 可重入与崩溃恢复

handler 按“步骤 + 稳定内容键”幂等：

- 解析产物：`document_version_id + parser_profile + content_hash`。
- 切片：`document_version_id + chunking_profile + chunk_id`。
- Embedding：`embedding_profile + chunk content hash` 批次记录。
- 记忆/卡片：来源事件 ID/请求幂等键。
- 清理：目标不存在也视为成功。

任务租约过期不代表上一次外部调用未发生。恢复者必须容忍重复 Embedding、重复 ES bulk 和重复 MinIO 写入，以稳定 ID 覆盖/核对而不是新增无身份副本。

定期恢复任务：

- 把异常超时消息标为 `INTERRUPTED`；不将半截流标成功。
- 把超期未续租任务留给重新领取；超过 max attempts 标 `DEAD_LETTER`。
- 核对 DB 活动版本 ↔ ES 别名 ↔ MinIO 对象，创建可重放修复任务。
- 清理文档替换/删除后已从 alias 移除的旧 ES 索引和孤儿对象；清理任务可重入，不删除仍被历史引用需要的 PG chunk/MinIO 原文。
- 清理超过保留期的临时文件和孤儿对象；永久删除前验证无数据库引用。

## 5. 错误分类

| 类型 | 例子 | 行为 |
| --- | --- | --- |
| 不可恢复 | 不支持格式、损坏/加密文件、权限失效、Schema 永久不兼容 | `FAILED`，保留安全错误码 |
| 可重试 | 429、5xx、网络超时、临时 DB/ES/MinIO 错误 | `RETRY_WAIT` + 退避 |
| 配置失效 | Embedding/BYOK 缺失、模型/维度不符 | `FAILED` 或等待明确修复后人工重放，不无限扣费 |
| 超出资源 | 文件/页数/对象数/token/响应超过上限 | `FAILED`，记录限制类型 |
| 取消 | 用户删除/归档、记忆关闭、目标版本被替代 | `CANCELLED`，不做新业务副作用 |

上游原始响应仅保留有限、脱敏摘要。重放 `DEAD_LETTER` 由运维命令创建新 attempt 记录，不能修改历史日志掩盖失败。

## 6. Worker 管理与 API

- `python -m app.worker` 作为拟定独立入口，启动时注册固定 handler 白名单，不接受任务 payload 动态 import。使用包入口保证 `backend/app/worker/__main__.py` 可被模块运行器发现；实际工作目录、安装方式和经验证命令由 T00/T03 写入 README。
- 优雅停止：停止领取，等待当前短步骤完成或租约让出；不强杀正在写事务的进程作为正常流程。
- 单任务只允许一个有效租约；不同 Worker 可并发不同任务。所有共享计数采用原子更新。
- 用户可见文档状态来自业务版本表，不直接暴露 lease token/Worker hostname。
- 运维接口只在开发/受保护部署开放，可查看有限错误、重放死信和恢复一致性，不对普通学生暴露。

## 7. 验收

1. 多 Worker 竞争领取，无同一有效任务被同时领取。
2. 心跳失败/进程崩溃后另一 Worker 接管；旧 Worker 不能提交业务结果。
3. 幂等重试不重复 chunk、记忆、卡片或调度；外部调用重复不会造成重复业务效果。
4. 网络错误、429、永久解析错误、模型配置失效分别进入正确状态。
5. 删除/取消后不能发布索引、写入记忆或激活卡片。
6. DB/ES/MinIO 中间步骤崩溃可由一致性任务收敛，无法收敛时停止受影响问答。
7. 任务日志无密钥和完整敏感上下文。

## 8. T03 实现与验证记录（2026-12-25）

- 迁移 `0003_job_outbox` 新增 `job_tasks`（状态/租约字段一致性、尝试次数、作用域唯一约束与查询索引）和 `outbox_events`（外键到任务、generation/JSONB 约束、BEFORE UPDATE/DELETE 不可变触发器）；支持 downgrade 到 `0002_idempotency_records` 后重新升级。
- `JobService.enqueue(tx, event, task)` 只使用调用方事务；先校验 owner/course 归属和事件/任务聚合一致性，再写任务与事件。重复 `(task_type, aggregate_id, idempotency_key)` 返回原任务且不新增事件；跨 owner/scope 复用被拒绝。
- `claim_next` 使用短事务 `SELECT ... FOR UPDATE SKIP LOCKED`，只选择到期的 `PENDING/RETRY_WAIT` 或租约已过期的 `LEASED` 且 `attempts < max_attempts` 的任务；默认租约 60 秒、心跳 20 秒、最大 5 次尝试、退避上限 300 秒、抖动 5 秒，由 `Settings` 的 `JOB_*`/`WORKER_POLL_SECONDS` 提供。
- `heartbeat` 以 `(id, lease_token, attempts, status='LEASED', lease_expires_at > now)` 原子续租；`commit_if_owner` 先以 `(id, lease_token, attempts)` 和可选 Outbox generation 条件消费租约并置 `SUCCEEDED`，再在同一事务调用 `apply(tx)`，失败由事务整体回滚。旧 Worker 提交返回 false 且不调用 `apply`。
- 失败分类：`JobPermanentError` → `FAILED`；`JobRetryableError` → `RETRY_WAIT`，达到最大尝试次数转 `DEAD_LETTER`；`JobCancelledError`/`cancel` → `CANCELLED`；未注册任务类型为永久 `FAILED`（`UNREGISTERED_TASK_TYPE`）；未知异常只记固定 `HANDLER_ERROR`，不保存异常文本、payload 或密钥。`last_error_detail` 当前不写入。
- `recover(now)` 仅将租约过期且已达最大尝试次数的任务标为 `DEAD_LETTER`/`LEASE_EXHAUSTED`；其余过期租约保留给 `claim_next` 接管。优雅停止在任务开始前释放租约并归还尝试次数，正在执行的短 handler 完成后再退出。
- 固定注册表 `HANDLERS` 目前注册无副作用的 `noop` 测试 handler、T05 的 `cleanup_document` 幂等清理 handler 与 `ingest_document` 占位 handler（校验 payload 归属/版本/generation 后归还租约并延后 60 秒，保持 `PENDING` 且不消耗尝试次数，非法 payload 永久失败 `INGEST_PAYLOAD_INVALID`，待 F06 替换为真实解析 handler）；payload 校验拒绝敏感键（password/secret/token/api_key 等）、动态 import/handler 字段、非对象、超 16 KiB、单字符串超 4096 字符或超过 64 个键的内容。记忆/复习等业务 handler 与 ES/MinIO 一致性修复仍由后续任务实现（`NOT_RUN`）。
- 已验证（2026-12-25）：全量测试 `ZHIYI_INTEGRATION=1 .venv/Scripts/python.exe -m pytest -q` 结果为 `138 passed`，包含 T03 单元/契约/PostgreSQL 集成测试及真实 PG/ES/MinIO 能力探测；公开 OpenAPI 冻结契约无变化。完整部署、前端、文档解析/记忆/复习业务 handler 与真实模型调用仍为 `NOT_RUN`。
