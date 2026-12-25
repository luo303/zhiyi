# F01/F14 基础设施、运行与部署技术方案

- 状态：T01 已实测（2026-12-24）；开发基础设施与初始迁移完成，完整部署尚未开始
- 日期：2026-12-23
- 前置：[F00 共享契约](f00-shared-contracts-design.md)
- 责任：平台/部署负责人

## 1. 交付目标

提供可重复的团队开发环境和完整部署环境。开发模式仅容器化 PostgreSQL、Elasticsearch、MinIO 和可选 Kibana；FastAPI、Worker、Vite 在开发环境运行，支持热重载。部署模式使用项目镜像统一管理应用和基础设施。

不拉取 latest 或未锁定版本，不替换既有镜像，不连接、停止或修改任何 `mindos-*` 服务或数据卷。新环境首次需显式拉取锁定的官方镜像。

## 2. 资源规划

| 资源 | 开发约定 | 部署约定 |
| --- | --- | --- |
| Compose project | `zhiyi-dev` | `zhiyi` |
| 容器 | `zhiyi-postgres`, `zhiyi-elasticsearch`, `zhiyi-minio` | 同前缀加 API/Worker/Web |
| 网络 | `zhiyi-dev-net` | `zhiyi-net` |
| 卷 | `zhiyi-dev-pg`, `zhiyi-dev-es`, `zhiyi-dev-minio` | 独立部署卷 |
| PG 主机端口 | `15432` | 默认不公网暴露 |
| ES 主机端口 | `19200` | 默认不公网暴露 |
| MinIO API/Console | `19000/19001` | 默认不公网暴露 |
| Bucket | `zhiyi-dev-documents` | `zhiyi-documents` |
| 数据库/账号 | `zhiyi` / 当前为镜像 bootstrap 超级用户；应用最小权限角色留待部署硬化 | 独立账号与秘密注入 |

端口通过 `ZHIYI_*_PORT` 注入。连接 URL 不由开发者手写拼接，统一由设置对象读取。`.env` 保存开发环境秘密且不提交；`.env.example` 只包含已实现的配置项。

## 3. 固定镜像与探测任务

| 组件 | 镜像 | 必须探测的行为 |
| --- | --- | --- |
| PostgreSQL | `pgvector/pgvector:pg16` | 版本、账号、UTF-8、`SKIP LOCKED`、UTC |
| Elasticsearch | `docker.elastic.co/elasticsearch/elasticsearch:8.15.3@sha256:01c1732062b4a846c5ca687b0094b89bad0bfed00c6d71626db32fb8f3131a78` | 启动命令、认证、单节点、`dense_vector`、bulk/alias/knn、内置 `cjk` analyzer |
| MinIO | `pgsty/minio:RELEASE.2026-08-04T00-00-00Z` | 启动命令、Bucket、S3 API、预签名 GET |
| Kibana（可选） | `docker.elastic.co/kibana/kibana:8.15.3` | 与 ES 的连接和认证 |

所有基础设施服务 `pull_policy: never`，由开发者首次用 `docker compose ... pull --policy always` 显式拉取锁定的官方镜像。本机已有预置 ES 8.15.3 镜像时，可在 ignored `.env` 用 `ELASTICSEARCH_IMAGE` 覆盖，不把个人镜像名写进文档。部署可构建知忆应用镜像，但不得修改上述基础设施标签。

实施顺序：

1. 只读 `docker image inspect` 记录镜像入口、环境变量和卷声明。
2. 编写 `deploy/compose.infra.yml`，只声明知忆资源。
3. `docker compose config` 校验后启动；记录实际启动日志和健康结果。
4. 用 Python 客户端执行最小 PG/ES/MinIO 事务与查询，确认不是仅端口开放。
5. 把真实命令、镜像版本/registry digest 和限制写入 README，不将开发环境 image ID 当 registry digest。

若官方 ES 无法启动，先根据镜像日志修正知忆 Compose，不替换镜像或操作其他容器。

## 4. 文件与配置职责

```text
deploy/
  compose.infra.yml           # 开发基础设施
  compose.yaml                # 完整部署，复用基础设施定义
  env/                        # 无秘密示例
  backend.Dockerfile          # 多阶段 Python 应用镜像
  frontend.Dockerfile         # 构建静态前端并由 Web 服务器托管
  nginx.conf                  # 反向代理、SSE、请求大小与安全头
  scripts/                    # 经审核的启动/健康检查/备份辅助脚本
backend/app/core/config.py    # 统一环境变量 Schema
backend/app/core/health.py    # liveness/readiness
```

健康检查：

- `/health/live`：进程存活，不查询外部依赖。
- `/health/ready`：分别检查 PG 简单查询、ES cluster/索引访问、MinIO Bucket 访问，返回每项状态和总状态。
- readiness 失败不暴露连接串、账号或堆栈。进程启动允许有限依赖等待，不无限重启。

## 5. 数据库与迁移

- SQLAlchemy 2 async/synchronous 风格在 F00 实施时固定，全项目一致；Worker 和 API 共用 engine/session 工厂。
- PostgreSQL 是唯一事实源，迁移由 Alembic 单一历史管理。ORM 不替代迁移，生产禁用自动 `create_all`。
- 初始迁移包含全部核心表、枚举/字符串约束、外键、唯一约束、索引和 `updated_at` 策略；新功能按依赖追加。
- 所有跨资源表保存 `owner_id` 或可通过不可变父关系验证，复合外键防止 `(course_id, owner_id)` 错配。
- 迁移测试：空库升级、逐版本升级、 downgrade（若声明支持）、重复执行防护、危险表/索引命名检查。

## 6. 开发环境与测试隔离

计划提供（只有实际运行后才能写成已验证命令）：

```text
docker compose -f deploy/compose.infra.yml --env-file .env up -d
python -m venv .venv
# 安装锁定后端依赖后：alembic upgrade head
# 在开发环境分别启动 FastAPI、Worker 和 Vite
# 停止时仅针对 zhiyi-dev Compose project
```

测试使用独立数据库、Bucket、ES 索引前缀和唯一 run ID。清理脚本必须断言当前 Compose project、数据库名和索引前缀都属于知忆测试；不满足即拒绝执行。

## 7. 完整部署

- 后端 Dockerfile 使用锁定 Python 基础镜像和依赖，非 root 用户运行；Worker 与 API 共用镜像但命令不同。
- 前端构建时只注入非秘密公开配置，API Key、主密钥和连接密码仅运行时后端注入。
- Web 层将 `/api` 代理到 FastAPI；SSE 关闭代理缓冲并设置合理读取超时；普通请求和上传分别限制 body。
- Compose 服务启动顺序只解决等待，不代替 readiness；数据库迁移由一次性 migration job 执行，API/Worker 不并发自动迁移。
- 生产秘密由部署平台注入，不进入镜像、Compose 仓库、前端构建产物或日志。

## 8. 可观测与安全基线

结构化日志字段：`timestamp, level, service, request_id, user_id?, course_id?, document_id?, task_id?, event, duration_ms, error_code`。完整提示、课程原文、回答、Authorization、Cookie、URL query 和密钥默认不记录。

资源限制：上传体、解析页数/对象数/解压后大小、Worker 临时目录、模型响应、SSE 执行时长、每用户并发和请求速率均配置化。限制触发使用稳定错误码，不静默截断为“成功”。

## 9. 验收

1. `docker compose config` 不含秘密且基础设施 `pull_policy: never`；新环境显式拉取后可从空卷启动。
2. 从空知忆卷启动三个必需服务，readiness 全通过；重复启动不重建数据。
3. 开发环境 FastAPI/Worker 修改代码不需构建应用容器。
4. PG 可迁移/回滚至指定基线；ES 可建 1024 维测试索引；MinIO 可上传/下载校验 hash。
5. 测试清理不影响任何非知忆资源。
6. 完整部署执行迁移后，API/Worker/Web 通过健康检查，上传与 SSE 经 Web 代理可用。
7. 失败依赖、错误凭据、端口冲突有明确错误，不无限重启或打印秘密。

## 10. T01 实测记录（2026-12-24）

- Compose `name=zhiyi-dev`；三服务均 `pull_policy: never`、`restart: "no"`、独立容器/卷/网络；端口绑定 `127.0.0.1`。
- 重复 `up -d postgres elasticsearch minio` 已验证幂等，第二次仅显示 Running，无 Recreate。
- 镜像版本：ES 团队默认使用官方 `8.15.3@sha256:01c173...`；T01 的 ES 能力探测使用本机预置的 ES 8.15.3 镜像完成，官方镜像切换后的干净环境探测仍需补跑（`NOT_RUN`）。
- PG/MinIO 开发环境镜像 ID（本地 inspect，非 registry digest）：
  - `pgvector/pgvector:pg16` → `sha256:0dd3149a06e4579a0d70d8fef9945636cd514005e7237deb27f9b67886f8dc4f`
  - `pgsty/minio:RELEASE.2026-08-04T00-00-00Z` → `sha256:b6bfe7239bfc83fb90d31612d9704d86039dd714f7904b3f1ad68f211e602372`
- 真实探测全部通过：
  - PG：16.15、UTF8、UTC、`SKIP LOCKED`、pgvector `vector_dims`、事务回滚。
  - ES：8.15.3、认证、1024 维 `dense_vector`、bulk、alias、kNN。
  - MinIO：Bucket 创建、上传/下载 SHA-256 一致、预签名 GET。
- 迁移：0001 空库 upgrade、重复 upgrade、downgrade 到 base、约束（邮箱唯一、外键、answer_mode 枚举）、非空无版本库拒绝。
- 健康：`/health/live` 200 不访问依赖；`/health/ready` 200 返回 PG/ES/MinIO 分项 `ok`，失败映射为安全 503。
- 测试：T00+T01 完整套件 50 passed（含真实集成），OpenAPI drift 通过。
- 团队开发环境使用标准 `docker compose` 命令；个人工具路径、操作系统差异和临时排错过程不写入团队启动文档。
- 未运行：Kibana、官方 ES 镜像的干净环境探测、中文 `cjk` 检索实测（T07）、完整部署（API/Worker/Web 容器化）、上传/SSE 代理、最小权限应用角色、真实模型调用、课程业务功能。
- 开发 PG 使用镜像 bootstrap 超级用户 `zhiyi`；`POSTGRES_ADMIN_*` 不作为 Compose 环境项（该镜像不支持独立 admin 初始化），仅作为 Settings 中的连接参数供测试工具使用。
- 测试清理白名单：`zhiyi_test_{32位小写hex}` 数据库、`zhiyi-test-{32位小写hex}` bucket/索引前缀、`zhiyi-test` project；不匹配时在任何删除前拒绝。
