# F00 共享工程与 API 契约设计

- 状态：T00 已验证并合并，T02 已合并；T05 已合并并通过追加迁移扩展文档上传幂等（`attempt_token`、待处理结果快照与 TTL 接管），消息幂等仍随 T08 扩展
- 日期：2026-12-23
- 前置：[团队交付设计](../00-overview/team-delivery-design.md)、[总体设计](../00-overview/system-design.md)
- 所有者：平台/架构负责人；所有功能共同遵守

## 1. 目标与边界

为团队提供唯一的工程分层、配置、错误、分页、鉴权上下文、幂等、时间、ID、Schema 和测试边界。它是功能开发的契约，不是提前编写完整框架。

非目标：引入微服务、通用低代码平台、复杂依赖注入容器、事件溯源框架或另一套任务/向量基础设施。

## 2. 工程边界

```text
backend/app/
  api/v1/             # HTTP/SSE 路由与请求响应转换
  domain/             # 无 Web/ORM/SDK 依赖的纯领域规则
  services/           # 用例、权限编排、事务和幂等
  repositories/       # SQLAlchemy 持久化查询，不处理 HTTP
  adapters/           # ES/MinIO/Embedding/生成模型协议
  worker/             # 租约、handler 注册、恢复
  schemas/            # 跨边界 Pydantic 模型
  core/               # 设置、日志、时钟、错误映射
backend/tests/
  unit/               # 确定性领域规则
  integration/        # 真实 PG/ES/MinIO 测试容器/独立测试资源
  contract/           # API、模型桩、SSE 和 Schema
frontend/src/
  api/                # 生成的客户端类型与薄请求封装
  features/           # 按功能组织的页面和状态
  blocks/             # 白名单组件、运行时 Schema 和降级
  components/         # 无业务权限判断的通用组件
migrations/           # 单一 Alembic 迁移历史
evaluation/           # 离线数据、运行器、结果与报告
deploy/               # 基础设施和完整部署 Compose
```

- 领域层不导入 FastAPI、SQLAlchemy 模型、requests/httpx 或模型 SDK。
- 服务层负责事务，路由/Worker 不各自拼接隐式事务。
- 已采用的技术决定：首版统一使用 SQLAlchemy 2 同步 Session + psycopg，API 在线程池执行有界同步 DB 工作，Worker 使用同步事务与 async 模型 adapter 的显式边界；不得让同一请求/任务的 Session 跨线程或跨事件循环使用。若后续需改为 async SQLAlchemy，先更新本条、F01/F04 和迁移/测试计划再实现，不允许两个分支各自选择。
- 前端不能导入私有课件、评测金标准、密钥或后端内部模块。
- 迁移只能由指定平台负责人合并；功能分支不得重写已合并迁移。

## 3. API 基本约定

- 业务前缀 `/api/v1`；JSON 字段使用 `snake_case`，与 Python/TypeScript 生成类型保持一致。
- 资源 ID 为数据库 UUID 的字符串，时间使用带 `Z` 或明确偏移的 RFC 3339 UTC，存储统一 `timestamptz`。
- 创建资源默认 `201`，查询/修改成功 `200`，接受异步任务 `202`，无响应体成功 `204`。
- 语义校验失败 `422`，格式错误 JSON `400`，未认证 `401`，已认证但无操作权限 `403`；非本人资源默认 `404`，不暴露资源是否存在。
- 冲突/幂等冲突 `409`，限流 `429`，上游无效响应 `502`，上游超时 `504`，依赖暂不可用 `503`。
- 所有写接口要求已验证会话和 CSRF（登录/注册按专门规格例外）；浏览器不得保存模型密钥到 localStorage。
- 限流、请求体、上传、字符串、页大小、候选数量、token、SSE 消息均有服务端上限，不能仅在前端限制。

## 4. 统一错误响应

```json
{
  "code": "DOCUMENT_NOT_ACTIVE",
  "message": "文档尚未就绪，暂不能用于回答。",
  "details": {
    "field": null,
    "retry_after_seconds": null
  },
  "request_id": "7a5e8c50-07f0-4eb3-91cb-1402fbb80e51"
}
```

| 字段 | 约束 |
| --- | --- |
| `code` | 稳定大写蛇形机器码；客户端不能解析中文 `message` 判断业务 |
| `message` | 用户可读、可定位动作；不含堆栈、SQL、URL query、密钥或内部主机信息 |
| `details` | 可省略的对象；只允许白名单字段，不能透传上游整个响应 |
| `request_id` | 服务端生成/校验的关联 ID，进入日志但不含个人信息 |

基础公共错误码：

```text
VALIDATION_ERROR, UNAUTHENTICATED, FORBIDDEN, RESOURCE_NOT_FOUND,
IDEMPOTENCY_CONFLICT, RATE_LIMITED, CSRF_INVALID,
DEPENDENCY_UNAVAILABLE, UPSTREAM_TIMEOUT, UPSTREAM_INVALID_RESPONSE,
PAYLOAD_TOO_LARGE, INTERNAL_ERROR
```

功能错误码在对应 Spec 定义并登记到 OpenAPI 示例。服务端异常映射集中处理；Worker 保存安全错误码与有限诊断，不保存密钥和完整敏感 payload。

## 5. 游标分页

```json
{
  "items": [],
  "next_cursor": null,
  "has_more": false
}
```

- 请求为 `limit`（默认 20，最大 100）和可选 `cursor`。
- cursor 线格式为 `Base64URL(JSON).Base64URL(HMAC-SHA256)`，其中 JSON payload 严格只含 `{sort_values, id, filters_fingerprint}`，签名单列第二段；两段都使用无填充规范 Base64URL。使用部署级独立 HMAC 密钥签名以防篡改；不暴露原始 SQL。HMAC 密钥与模型主密钥、用户密钥分离，且不得进入日志或前端配置。
- 默认排序为稳定字段 + `id` 倒序；功能若按 `due_at`、`updated_at` 或标题排序，在该功能 Spec 固定。
- 过滤器改变后旧 cursor 返回 `CURSOR_INVALID`，不能跨用户/课程复用。列表不是强一致快照，历史引用通过单独版本接口定位。

## 6. 幂等与并发

- 问答发起、复习提交、文档重试、制卡等副作用接口要求 `Idempotency-Key`；格式为 1–128 字符的不可猜测随机值。
- 通用 `idempotency_records` 表保存 `(owner_id, operation, idempotency_key)` 唯一键、请求指纹、聚合 ID、处理状态和结果引用；各业务日志/消息另存对应键用于审计。`operation` 为固定枚举，不能由客户端任意拼接。
- 幂等判断明确区分：`NEW`、`REPLAY_PENDING`、`REPLAY_TERMINAL`、`REQUEST_HASH_CONFLICT`。同 key 同请求未完成时返回原聚合 ID 和状态（消息返回 202，终态结果由聚合状态或结果引用给出）；已完成/已终结返回原结果；同 key 不同请求返回 `IDEMPOTENCY_CONFLICT`。不能更换用户/课程后复用。
- 第一次请求未完成时不执行第二次外部模型调用；消息的 SSE 行为见 F08。处理中的重复请求不重新生成，终态失败也可按原结果重放。
- 请求指纹由 operation 定义：JSON 接口使用规范化请求体 SHA-256；上传接口至少包含课程、替换目标、文件 SHA-256 和声明类型，不能直接套用 JSON 请求体哈希。
- 当前 T02 课程创建使用同步 `begin`/`complete` 共用业务事务；T05 通过追加迁移 `0006_document_integrity` 扩展文档上传幂等：`idempotency_records` 增加 `attempt_token` 并允许 `PENDING` 保存结果快照，`REPLAY_PENDING` 返回原计划聚合 ID/状态快照，超过 `IDEMPOTENCY_PENDING_TTL_SECONDS` 或旧版无快照记录可由同 key 同请求接管，旧尝试不能完成或释放新预留；消息的 `REPLAY_PENDING`/终态失败重放按 T08 扩展，扩展继续通过追加迁移完成，不重写 0002。
- 更新型资源携带 `version` 或 `If-Match`，不一致返回 `RESOURCE_VERSION_CONFLICT`。服务端行锁不能由前端控制。
- 外部副作用不能依赖“事务回滚也回滚模型/ES/MinIO”的错误假设；采用先记录、可恢复任务与补偿。

## 7. 鉴权与资源上下文

```text
AuthenticatedUser = { user_id, session_id, csrf_verified }
CourseContext     = { owner_id, course_id, embedding_profile }
DocumentContext   = { owner_id, course_id, document_id, document_version_id }
```

- `AuthenticatedUser` 只由认证中间件/依赖产生，不接受请求体中的 `owner_id` 覆盖。
- 所有课程子资源通过一条显式所有权路径加载；无法证明归属则 404。
- 检索函数必须同时接收 `owner_id`、`course_id` 和服务端查询到的活动版本集合，不允许只传课程别名。
- MinIO key、ES index/alias、外部模型 profile 都先经服务端权限校验；不能由浏览器指定任意对象键或索引。

## 8. Schema 与契约测试

- 后端 Pydantic v2 Schema 是 HTTP 业务模型；SQLAlchemy ORM 不直接暴露给前端。
- 列表、创建、更新、错误响应均生成 OpenAPI；前端使用固定的小型 OpenAPI 类型生成器，不手写重复接口类型。
- UI 块使用独立版本化 JSON Schema/共享定义，后端和前端同时校验；不由任意模型 JSON 自动注册组件。
- 跨功能枚举只允许从共享定义导入：文档状态、任务状态、回答模式、SSE 类型、UI block type/version、错误码。
- 契约测试至少覆盖：缺少字段、额外字段策略、非 UTF-8/超限字符串、错误 Content-Type、跨用户 ID、幂等键复用、SSE 序号、未知枚举。
- 默认请求模型拒绝未知字段；更新请求只接受白名单字段。输出模型可经评审扩展新增可选字段，不静默改变字段含义。

## 9. 配置与秘密

配置按部署、用户、任务三层分开：

| 层 | 内容 | 保存 |
| --- | --- | --- |
| 部署 | PG/ES/MinIO 地址、Embedding 配置、主密钥、运行模式 | 环境变量；只读设置对象 |
| 用户 | BYOK profile、回答模式、记忆开关 | PG；BYOK 密钥独立加密 |
| 任务 | 资源 ID、配置指纹、幂等键 | PG；绝不放明文凭据 |

- `.env.example` 仅描述已实现的变量，不添加未使用配置充数。
- 开发环境测试使用独立数据库/Bucket/索引前缀；禁止指定或清理 `mindos-*` 资源。
- 日志过滤器处理 `authorization`、`api_key`、`token`、`secret`、`password`、cookie、URL userinfo/query 等字段；完整模型提示和回答默认不记录。

## 10. 测试与任务验收

### 10.1 测试分层

| 层 | 使用 | 不允许 |
| --- | --- | --- |
| 单元测试 | 状态机、RRF、引用偏移、记忆规则、FSRS 适配、Schema | 真实付费模型 |
| 集成测试 | PG 事务/租约、ES 过滤、MinIO 对象、迁移 | 操作既有项目服务/卷 |
| 契约测试 | OpenAPI、SSE、模型桩、前端块协议 | 用 mock 结果宣称真实模型能力 |
| 端到端 | 真实业务 API/页面链路 | 绕过权限/索引发布直接写数据库冒充成功 |
| 离线质量评测 | 固定课件、固定模型配置、逐例结果 | 编造分数、默认无限付费调用 |

### 10.2 F00 完成条件

1. 项目依赖与开发环境命令经真实运行验证，并写入 README/AGENTS。
2. 设置加载、统一错误、分页、ID/时间、日志脱敏、认证上下文有程序测试。
3. OpenAPI 与 UI Schema 的生成/校验入口可被各功能复用。
4. PG 迁移、Worker handler 注册、模型适配器桩有最小可测试样例。
5. 不调用真实模型，不创建应用数据，不把样例桩标为已验证模型能力。

精确依赖版本和命令由实施任务实际验证后填写。T00 已实际运行 29 个单元/契约测试并全部通过，OpenAPI drift 检查通过；开发环境 Uvicorn 的 liveness 返回 200、占位 readiness 返回 503。PG 迁移、Worker 注册、模型适配器桩和前端测试仍为 `NOT_RUN`，由对应后续任务完成。
