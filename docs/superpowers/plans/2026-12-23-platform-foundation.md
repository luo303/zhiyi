# 平台骨架与基础设施 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建立可测试的应用骨架、独立基础设施、认证课程和 PostgreSQL 持久任务，使后续功能通过稳定契约并行开发。

**Architecture:** FastAPI 路由只负责 HTTP 转换，服务层控制权限和事务，SQLAlchemy/Alembic 管理唯一事实源。独立 Worker 通过 PostgreSQL Outbox/租约执行至少一次任务，PG/ES/MinIO 使用知忆专属容器和资源。

**Tech Stack:** Python 3.12、FastAPI、Pydantic 2、SQLAlchemy 2、Alembic、psycopg、pytest、PostgreSQL 16、Elasticsearch 8.15.3、MinIO、Docker Compose。

**Spec:** `docs/superpowers/specs/10-platform/f00-shared-contracts-design.md`、`docs/superpowers/specs/10-platform/f01-f14-infrastructure-deployment-design.md`、`docs/superpowers/specs/10-platform/f04-job-queue-design.md`、`docs/superpowers/specs/20-core-features/f02-f03-auth-courses-design.md`、`docs/superpowers/specs/00-overview/data-model-design.md`。

## Global Constraints

- 本计划只实现平台、身份课程与 Worker；不实现上传、检索、问答、真实模型调用或前端业务页面。
- 所有基础设施镜像精确使用已批准规格的标签/官方 digest 和 `pull_policy: never`；新环境首次显式 `docker compose pull --policy always`。本机已有预置 ES 8.15.3 镜像时可在 ignored `.env` 覆盖 `ELASTICSEARCH_IMAGE`；不得操作 `mindos-*` 服务、卷或数据。
- 开发只启动 Docker 基础设施；后端/Worker 在开发环境的 Python 虚拟环境运行，支持热更新/断点。
- 所有时间存 `timestamptz` 并输出 RFC3339 UTC；ID 为 UUID，JSON 字段为 `snake_case`。
- 统一错误 `{code,message,details?,request_id}`；请求模型默认拒绝额外字段。
- 所有课程子资源经服务端 `CourseContext`；非本人资源返回 404。
- 业务状态、Outbox/任务和审计必须同一 PG 事务；外部系统不参与该事务。
- 任务 handler 至少一次执行、幂等；业务提交同时验证 `(task_id, lease_token, attempts)` 和目标 generation。
- 密码使用成熟 Argon2id 库；数据库不保存明文密码、session token 或 CSRF token。
- 测试清理前必须断言知忆测试数据库、Bucket、索引前缀和 Compose project。
- 精确依赖版本在安装验证后锁定；当前没有已验证的应用命令或依赖清单。

## Review Focus

- 配置中的密码、密钥或 URL userinfo 可能经异常暴露：所有启动/健康错误仅保留安全错误码。由 Task 1 的配置/日志测试固定。
- 两个并发请求可能创建同一邮箱或越过乐观锁：数据库唯一约束与条件更新必须决定结果。由 Task 3 的并发测试固定。
- 过期租约的旧 Worker 可能在新 Worker 之后提交：提交必须原子消费有效租约。由 Task 4 的 fencing 测试固定。
- 业务事务提交但 Outbox 失败会造成永久漏任务：二者必须同生同灭。由 Task 4 的回滚故障注入固定。
- 测试清理脚本可能误指其他项目资源：命名断言必须先于任何删除。由 Task 2 的拒绝清理测试固定。

---

## 文件结构

```text
pyproject.toml                         # 后端与评测共享 Python 项目/锁定工具配置
requirements/                          # 经安装验证的锁文件与 hashes（工具确定后生成）
backend/app/main.py                    # FastAPI 实例、路由和异常处理注册
backend/app/api/v1/router.py           # v1 路由汇总
backend/app/core/{config,errors,logging,security,time}.py
backend/app/db/{base,session}.py       # engine/session 工厂，不自动建表
backend/app/schemas/{common,enums,identity,courses}.py
backend/app/domain/common.py           # cursor、分页、状态/值对象纯逻辑
backend/app/domain/identity.py         # 邮箱规范化纯逻辑
backend/app/repositories/{identity,courses,jobs}.py
backend/app/services/{identity,courses,idempotency,jobs}.py
backend/app/worker/{main,registry,lease,handlers}.py
backend/app/adapters/{postgres,elasticsearch,minio}.py
migrations/{env.py,versions/}          # 唯一迁移历史
contracts/openapi.json                 # 生成产物，由命令生成而非手改
deploy/{compose.infra.yml,env/,scripts/}
backend/tests/{unit,integration,contract}/
```

一个模块只保留其明确职责；若实施中某文件承担多种业务，按领域拆分，不把所有服务塞入通用 `utils.py`。

### Task 1: F00 应用骨架、设置与共享 API 契约

**Files:**
- Create: `pyproject.toml`、`backend/app/main.py`、`backend/app/api/v1/router.py`
- Create: `backend/app/core/{config,errors,logging,time}.py`、`backend/app/schemas/{common,enums}.py`
- Create: `backend/app/domain/common.py`、`backend/tests/conftest.py`
- Create: `backend/tests/unit/{test_config,test_errors,test_pagination}.py`、`backend/tests/contract/test_openapi.py`
- Create: `scripts/check_contracts.py`、`contracts/openapi.json`
- Modify: `.env.example`、`README.md`、`AGENTS.md`

**Interfaces:**
- Consumes: 已批准 F00 的路径、错误、分页和配置约束。
- Produces: `Settings` 只读配置；`ApiError(code: str, message: str, status: int, details: dict | None = None)`；`CursorPage[T]`；`AuthenticatedUser(user_id: UUID, session_id: UUID, csrf_verified: bool)`；`CourseContext(owner_id: UUID, course_id: UUID, embedding_profile: str)`；`DocumentContext(owner_id: UUID, course_id: UUID, document_id: UUID, document_version_id: UUID)`；`new_request_id() -> UUID`；`utc_now() -> datetime`；`encode_cursor(sort_values: list[Scalar], id: UUID, filters_fingerprint: str, secret: bytes) -> str`；`decode_cursor(cursor: str, expected_fingerprint: str, secret: bytes) -> CursorPayload`。

- [ ] **Step 1: 检查开发环境工具并记录可复现安装方式**

运行 `python3 --version && python3 -m venv --help && docker --version && docker compose version`。确认 Python 3.12；选择轻量锁定工具（优先 `pip-tools` 的 `pip-compile --generate-hashes`，不引入大型框架），在 `pyproject.toml` 写直接依赖及用途注释。FastAPI/Pydantic/SQLAlchemy/Alembic/psycopg/pytest/httpx/argon2-cffi/cryptography/elasticsearch/minio 只安装实际任务需要的部分；版本在生成锁文件时确定。

- [ ] **Step 2: 写配置、错误和分页的失败测试**

`test_config`：合法端口/URL 通过；缺失必需主密钥在非测试启动失败；错误信息不含提交的秘密；`ALLOW_PRIVATE_MODEL_ENDPOINTS` 默认 `false`。
`test_errors`：未知异常返回 500 `INTERNAL_ERROR` 和 `request_id`；422、400、401、403、404、409、429、503 映射准确；上游响应和堆栈不出现在 body/log。
`test_pagination`：合法 cursor 往返；篡改签名、改变 filters、非法 Base64/JSON、跨 secret 都抛 `CURSOR_INVALID`；limit 默认 20、最大 100。
`test_openapi`：生成文件包含 `/health/live`、`/health/ready`，错误模型无额外字段，所有 Schema 使用 `snake_case`；生成结果与 `contracts/openapi.json` 完全一致。

- [ ] **Step 3: 运行测试，确认因实现缺失失败**

在虚拟环境安装锁定开发依赖后运行 `.venv/bin/python -m pytest backend/tests/unit backend/tests/contract/test_openapi.py -q`。预期 collection/import failure 或所需断言失败；保存红测输出，不将缺依赖当成红绿完成。

- [ ] **Step 4: 实现最小骨架和共享契约**

`Settings` 使用 Pydantic Settings，区分部署/用户/任务配置；`.env.example` 只保留已读取的变量。FastAPI 集中注册异常处理、request ID 和日志脱敏。cursor 使用 Base64URL JSON + 独立部署 HMAC，payload 只含 `{sort_values,id,filters_fingerprint}`。领域分页/值对象不得导入 Web/ORM/SDK。

`contracts/openapi.json` 由 `scripts/check_contracts.py --write` 生成，默认模式比较 drift；添加 `/health/live`（无外部依赖）和 `/health/ready` 占位服务接口，真实探测在 Task 2 注入。

- [ ] **Step 5: 运行聚焦测试并检查层次边界**

运行 `.venv/bin/python -m pytest backend/tests/unit backend/tests/contract/test_openapi.py -q`，预期全绿。再用导入测试断言 `backend/app/domain` 不导入 `fastapi`、`sqlalchemy`、`httpx`、`requests` 或模型 SDK；运行 `git diff --check`。

- [ ] **Step 6: 更新真实开发说明并提交**

README/AGENTS 写入本步实际执行的虚拟环境、安装、pytest 和 OpenAPI 校验命令；未实现功能仍标未实现。只暂存本任务文件，检查 diff 和秘密，在当前 `feature/f00-app-skeleton` 分支提交：

```bash
git add pyproject.toml requirements backend/app backend/tests contracts scripts .env.example README.md AGENTS.md
git commit -m "feat: establish shared application contracts"
```

### Task 2: F01 独立基础设施、数据库迁移与健康探测

**Files:**
- Create: `deploy/compose.infra.yml`、`deploy/env/infra.env.example`
- Create: `deploy/scripts/{inspect_images.py,probe_infrastructure.py,reset_test_resources.py}`
- Create: `backend/app/db/{base,session}.py`、`backend/app/adapters/{postgres,elasticsearch,minio}.py`
- Create: `backend/app/core/health.py`、`migrations/{alembic.ini,env.py}`、`migrations/versions/0001_identity_courses.py`
- Create: `backend/tests/integration/{test_infrastructure,test_migrations,test_test_resource_guard}.py`
- Create: `backend/tests/contract/test_health.py`
- Modify: `.env.example`、`README.md`、`AGENTS.md`、`docs/superpowers/specs/10-platform/f01-f14-infrastructure-deployment-design.md`

**Interfaces:**
- Consumes: Task 1 `Settings`、错误映射和健康路由。
- Produces: `create_engine(settings: Settings) -> Engine`；`session_factory() -> sessionmaker[Session]`；`probe_dependencies(settings: Settings) -> DependencyReport`；`reset_test_resources(settings: Settings, expected_run_id: str)`；共享 SQLAlchemy `Base` 与 Alembic `head`。

- [ ] **Step 1: 只读探测镜像并写基础设施失败测试**

运行 `docker image inspect` 仅针对四个批准镜像，记录 entrypoint/cmd/env/volume 到开发环境验证记录，不启动/停止既有容器。`test_infrastructure` 断言 Compose 中 PG/ES/MinIO 镜像（ES 默认官方 8.15.3 digest、允许 `ELASTICSEARCH_IMAGE` 覆盖）、`pull_policy: never`、独立容器/网络/卷/端口，且无 `mindos-` 服务或卷。`test_test_resource_guard` 对错误 project、`mindos` 数据库/Bucket/索引前缀、run ID 不符全部拒绝，且 adapter spy 证明零删除调用。

- [ ] **Step 2: 运行静态测试并编写 Compose**

先运行 `.venv/bin/python -m pytest backend/tests/integration/test_test_resource_guard.py -q`，确认失败。实现 Compose：`zhiyi-dev`、PG `15432`、ES `19200`、MinIO `19000/19001`，秘密经未提交 `.env` 注入，端口由 `ZHIYI_*_PORT` 读取。执行 `docker compose -f deploy/compose.infra.yml --env-file .env config` 校验输出无明文秘密；开发环境秘密未配置时保持 `NOT_RUN`，不得擅自生成或覆盖用户 `.env`。

- [ ] **Step 3: 启动并实测仅属于知忆的基础设施**

缺少固定镜像时先执行 `docker compose -p zhiyi-dev -f deploy/compose.infra.yml --env-file .env pull --policy always`，再运行 `docker compose ... up -d postgres elasticsearch minio`。只等待本任务启动的容器；用 `probe_infrastructure.py` 验证 PG 版本/UTF8/UTC/SKIP LOCKED、ES 版本/认证/1024 维 dense_vector/bulk/alias/knn、MinIO Bucket/上传下载 hash/预签名 GET。失败按日志调整知忆 Compose，不替换镜像；记录镜像版本/registry digest，不将本地 image ID 写为 registry digest。

- [ ] **Step 4: 写迁移与 readiness 的失败测试**

`test_migrations`：空库 upgrade head、重复 upgrade、声明的 downgrade、非空既有库拒绝意外 stamp；表约束含 users/auth_sessions/courses 与 owner 外键。`test_health`：live 不调用依赖；ready 分别报告 PG/ES/MinIO 失败，不泄露连接串；依赖恢复后可成功。`test_infrastructure` 重复启动数据仍保留、清理资源仅匹配 `zhiyi-test-{run_id}`。

- [ ] **Step 5: 实现迁移、适配器和健康检查**

统一同步 SQLAlchemy 2 + psycopg（后续 API/Worker 共用，除非实施前另行更新 Spec）；engine 不执行 `create_all`。`0001_identity_courses` 只包含本阶段 users/auth_sessions/courses 及规格字段/约束；后续任务追加。readiness 只做简单有界查询，不暴露内部异常。`reset_test_resources` 在任何删除之前验证资源白名单。

- [ ] **Step 6: 运行集成验证并提交**

运行 `.venv/bin/python -m pytest backend/tests/contract/test_health.py backend/tests/integration/test_infrastructure.py backend/tests/integration/test_migrations.py backend/tests/integration/test_test_resource_guard.py -q`，预期全绿；执行两次 Compose up 确认幂等。README 记录真实探测/启动/测试命令和未运行项。若实测改变定制 ES 启动参数，先更新 F01 Spec 说明原因。

```bash
git add backend deploy migrations .env.example README.md AGENTS.md docs/superpowers/specs/10-platform/f01-f14-infrastructure-deployment-design.md
git commit -m "feat: add isolated development infrastructure"
```

### Task 3: F02/F03 认证、课程与权限基线

**Files:**
- Create: `backend/app/domain/identity.py`、`backend/app/schemas/{identity,courses}.py`
- Create: `backend/app/repositories/{identity,courses}.py`
- Create: `backend/app/services/{identity,courses,idempotency}.py`
- Create: `backend/app/api/v1/{identity,courses}.py`
- Create: `migrations/versions/0002_idempotency_records.py`
- Create: `backend/tests/unit/test_identity_rules.py`
- Create: `backend/tests/integration/{test_auth_sessions,test_course_ownership,test_idempotency}.py`
- Create: `backend/tests/contract/{test_auth_api,test_courses_api}.py`
- Modify: `backend/app/api/v1/router.py`、`contracts/openapi.json`、`README.md`

**Interfaces:**
- Consumes: Task 1 `AuthenticatedUser`、`CourseContext`、cursor/错误；Task 2 session 工厂和迁移。
- Produces: `normalize_email(email: str) -> str`；`IdentityService.register/login/logout/get_session`；`get_authenticated_user(request: Request) -> AuthenticatedUser`；`require_csrf(request: Request, user: AuthenticatedUser) -> None`；`CourseService.get_owned_course(user_id: UUID, course_id: UUID, include_archived: bool = False) -> CourseContext`；`IdempotencyService.begin(owner_id: UUID, operation: str, key: str, request_body: bytes) -> IdempotencyDecision`。

- [x] **Step 1: 写邮箱、密码和会话失败测试**

覆盖 trim/小写/IDNA、非法控制字符、12–128 Unicode 码点、NUL；注册/登录成功、重复邮箱、统一错误、密码错误、禁用、过期、撤销、退出和 token 轮换。断言 DB 只有 Argon2id 密码哈希与 token/CSRF hash；Cookie HttpOnly、SameSite=Lax、Path=/、生产 Secure；日志/响应不含秘密。先运行红测。

- [x] **Step 2: 实现身份服务和 CSRF**

使用 `argon2-cffi` 的 Argon2id 默认参数并锁定版本；session/CSRF 原始值使用安全随机数，DB 仅存 SHA-256/HMAC。登录/注册校验受控 Origin；其余 Cookie 写请求要求 `X-CSRF-Token`。会话有效期默认 7 天、生产不自动续期。实现统一认证依赖，禁止请求体 `owner_id` 覆盖。

- [x] **Step 3: 写课程 API、权限和幂等失败测试**

覆盖课程 CRUD、默认 `COURSE_ONLY`、别名由服务端生成、分页 cursor、version/If-Match 冲突、归档/恢复和记忆开关。权限矩阵执行本人/另一用户 × 读/建/改/删；URL ID 替换、body owner 伪造、他人 generation profile、归档上传/问答前置检查均 404/409。`Idempotency-Key` 1–128 字符，同 key 同请求返回原结果，同 key 不同 body 409，不同 owner 不复用。

- [x] **Step 4: 实现课程服务、通用幂等和迁移**

所有路由调用 `get_owned_course` 并传 `CourseContext`；服务层处理行锁/条件 version 更新和归档。`idempotency_records` 唯一 `(owner_id,operation,idempotency_key)`，保存 canonical body SHA-256、聚合 ID、状态、结果引用；固定 operation 枚举。并发注册/幂等测试必须观察 DB 唯一约束，不只 mock。

- [x] **Step 5: 运行认证课程全部测试并生成契约**

运行 `.venv/bin/python -m pytest backend/tests/unit/test_identity_rules.py backend/tests/integration/test_auth_sessions.py backend/tests/integration/test_course_ownership.py backend/tests/integration/test_idempotency.py backend/tests/contract/test_auth_api.py backend/tests/contract/test_courses_api.py -q`，预期全绿。运行 `.venv/bin/python scripts/check_contracts.py --write && .venv/bin/python scripts/check_contracts.py`，预期无 drift。

- [x] **Step 6: 提交**

```bash
git add backend migrations contracts README.md
git commit -m "feat: add private course identity and sessions"
```

### Task 4: F04 事务性 Outbox、租约 Worker 与恢复

**Files:**
- Create: `backend/app/schemas/jobs.py`、`backend/app/repositories/jobs.py`
- Create: `backend/app/services/jobs.py`
- Create: `backend/app/worker/{__main__,main,registry,lease,handlers}.py`
- Create: `migrations/versions/0003_job_outbox.py`
- Create: `backend/tests/unit/{test_job_retry,test_job_registry}.py`
- Create: `backend/tests/integration/{test_job_leases,test_job_fencing,test_outbox_atomicity,test_job_recovery}.py`
- Modify: `README.md`、`AGENTS.md`

**Interfaces:**
- Consumes: Task 2 DB/迁移；Task 3 所有权和幂等基础。
- Produces: `JobService.enqueue(tx: Session, event: NewOutboxEvent, task: NewJobTask) -> JobTask`；`claim_next(worker_id: str, now: datetime) -> ClaimedTask | None`；`heartbeat(task_id: UUID, lease_token: UUID, expected_attempts: int, now: datetime) -> bool`；`commit_if_owner(tx: Session, claim: ClaimedTask, expected_generation: int | None, apply: Callable[[Session], None]) -> bool`；`Handler = Callable[[JobContext], None]`；`HANDLERS: dict[str, Handler]`；`python -m app.worker` 独立入口。

- [ ] **Step 1: 写任务状态、重试与注册表失败测试**

固定退避 `min(300, 2 ** (attempts - 1)) + random(0,5)`，用注入随机数验证；永久错误 `FAILED`、临时错误 `RETRY_WAIT`、超限 `DEAD_LETTER`、取消 `CANCELLED`。未注册 handler、payload 动态 import、明文密钥/大字段均拒绝。先运行红测，再实现纯规则和固定注册表。

- [ ] **Step 2: 实现 Outbox 与任务迁移并验证原子性**

`job_tasks` 和 `outbox_events` 按 F04 字段/约束创建；`enqueue` 要求调用方同一 Session 事务写业务记录、不可变事件、任务和审计。故障注入让事件/任务插入失败，断言业务状态回滚；重复稳定 event/task key 返回同任务，不新增审计历史。禁止先 commit 业务再 enqueue。

- [ ] **Step 3: 写多 Worker 租约和 fencing 失败测试**

两个 Worker 同时 claim 同一任务只有一个有效租约；过期租约可被接管，未过期不可抢占；错误 token/attempt 不能 heartbeat。构造 Worker A 领取、过期、B 接管、A 恢复提交，断言 A 提交影响 0 行业务变更，B 成功。generation 不匹配同样失败。任务状态和业务状态分离。

- [ ] **Step 4: 实现租约、提交闸门和恢复入口**

claim 使用短事务 `FOR UPDATE SKIP LOCKED`，默认租约 60 秒、心跳 20 秒、最大 5 次，常量来自 Settings。`commit_if_owner` 在同一事务中原子消费有效租约并执行业务写入，禁止 handler 独立 commit。恢复只处理知忆任务；优雅停止停止领取并让出租约。提供一个无外部副作用的 `noop` 测试 handler，不提前实现文档/记忆功能。

- [ ] **Step 5: 运行并发与故障注入测试**

运行 `.venv/bin/python -m pytest backend/tests/unit/test_job_retry.py backend/tests/unit/test_job_registry.py backend/tests/integration/test_job_leases.py backend/tests/integration/test_job_fencing.py backend/tests/integration/test_outbox_atomicity.py backend/tests/integration/test_job_recovery.py -q`，预期全绿。再运行全部后端测试和 OpenAPI drift 检查；保存多 Worker 与旧 Worker 拒绝提交的证据。

- [ ] **Step 6: 更新 Worker 命令并提交**

README/AGENTS 记录实际执行的开发环境 `.venv/bin/python -m app.worker`（工作目录/PYTHONPATH 以项目配置为准）和测试命令，不声称文档 handler 已实现。

```bash
git add backend migrations README.md AGENTS.md
git commit -m "feat: add leased transactional job workers"
```
