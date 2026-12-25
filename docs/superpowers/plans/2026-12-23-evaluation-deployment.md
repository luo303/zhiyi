# 离线评测与完整部署验收 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建立可复现、逐例可审计的真实业务评测和完整 Docker 部署验收，分别报告功能正确性、质量、代价与未覆盖限制。

**Architecture:** 评测运行器调用真实 API/服务用例，保留权限、索引发布、检索、引用、记忆和调度，不实现旁路简化系统。每次运行固定数据/应用/模型/索引指纹，逐例原子落盘；完整部署复用同一锁定基础设施镜像，以一次性迁移 job 和非 root 应用容器运行。

**Tech Stack:** Python 3.12、pytest、JSON/JSONL、统计分析（仅锁定轻量所需依赖）、Playwright、Docker Compose、多阶段 Python/Node Dockerfile、Nginx。

**Spec:** `docs/superpowers/specs/40-evaluation/evaluation-design.md`、`docs/superpowers/specs/40-evaluation/f13-evaluation-implementation-design.md`、`docs/superpowers/specs/10-platform/f01-f14-infrastructure-deployment-design.md`、`docs/superpowers/specs/00-overview/team-delivery-design.md`。

## Global Constraints

- 评测通过真实业务入口，不绕过权限、PG 活动版本、引用校验、记忆状态或复习事务。
- 软件测试、软件项目管理、EasyV 三个资料集不得混用课程证据；版本化原始资料不等于审核评测集。
- 标注顺序：冻结资料→真实解析/索引→选择稳定 chunk→写问题/Rubric→独立复核→用户审核→dev/test 划分。
- 被测模型输出不得直接成为金标准；真实学生问题未提供时不得冒充。
- 付费调用、全量评测和真实数据范围须先明确模型、评分方法、重复次数和预算并获用户批准。
- 每例 `(case_id,repetition)` 原子落盘；系统错误进 errors.jsonl，不当普通 0 分；截断单独统计。
- 未运行 `NOT_RUN`、无数据 `N/A`，不编造基线、价格、分数或复现结果。
- 配置/指纹/trace 不含 API Key、Authorization、主密钥、秘密 URL query 或可还原凭据。
- 质量阈值在真实基线后与用户确认；跨用户/课程泄漏、伪引用、遗忘后使用、任意脚本执行等安全门槛必须零违规（仅指覆盖范围）。
- 完整部署基础设施使用精确镜像/官方 digest 和 `pull_policy: never`，新环境首次显式 `docker compose pull --policy always`；项目应用 Dockerfile 与基础设施锁定是两回事。
- 部署迁移由一次性 job 执行，API/Worker 不并发自动迁移；生产秘密仅运行时后端注入。
- 完整验收不停止或修改 `mindos-*`，不复用其卷、网络或数据。

## Review Focus

- 基础设施失败/超时不能混入模型错误率：Task 1 必须验证错误分类与缺失样本统计。
- 中断恢复可能重复成功行或覆盖历史运行：Task 1/3 必须测试幂等恢复和不可变 run ID。
- 多证据召回不能用“命中任一”冒充完整：Task 2 必须手算必要证据全集指标。
- 评审器自身偏差可能制造改进：Task 3 必须通过 oracle/null 和人工校准后才允许比较。
- 部署健康不等于业务成功：Task 4 必须经 Web 代理跑上传、SSE、引用和复习真实链路。

---

## 文件结构

```text
evaluation/schemas/{dataset,run_config,result,summary}.json
evaluation/runners/common/{io,fingerprint,retry,isolation}.py
evaluation/runners/{ingestion,retrieval,qa,memory,review,ui,report}.py
evaluation/fixtures/{documents,models,judge_calibration}/
evaluation/datasets/software-testing/annotations/v1/
evaluation/tests/{unit,contract,integration}/
scripts/{check_evaluation,run_evaluation,compare_runs}.py
deploy/{compose.yaml,backend.Dockerfile,frontend.Dockerfile,nginx.conf,scripts/}
```

### Task 1: F13 数据契约、运行器 I/O 与错误分类

**Files:**
- Create: `evaluation/schemas/{dataset,run_config,result,summary}.json`
- Create: `evaluation/runners/common/{io,fingerprint,retry,isolation}.py`
- Create: `evaluation/tests/unit/{test_result_io,test_config_fingerprint,test_error_classification}.py`
- Create: `evaluation/tests/contract/test_dataset_schemas.py`
- Create: `scripts/check_evaluation.py`
- Modify: `.gitignore`、`evaluation/README.md`

**Interfaces:**
- Consumes: F00 ID/time/错误、已授权资料 manifest。
- Produces: `RunConfig`、`CaseResult`、`CaseError`、`RunSummary`；`write_result_atomic(run_dir: Path,result: CaseResult) -> None`；`load_completed_cases(run_dir: Path) -> set[tuple[str,int]]`；`fingerprint_config(config: Mapping) -> str`；`classify_failure(error: BaseException) -> ErrorClass`。

- [ ] **Step 1: 写 Schema、指纹与原子落盘失败测试**

非法/缺字段 QA、未知 answerability、多证据空 gold、标注来源未审核、split 非法均拒绝。指纹对键序稳定、对模型/参数/profile 改变敏感，secret canary 不出现在 config/trace。中断写文件、重复 `(case_id,repetition)`、已完成恢复、失败重跑分别断言；历史 run 不覆盖。先运行红测。

- [ ] **Step 2: 实现 Schema 验证、I/O 与隔离 fixture**

每例即时临时文件+fsync+原子 rename，成功行不可重复追加；失败尝试单独 errors.jsonl。每例使用独立用户/课程或经资源前缀断言的严格清理；trace 默认 Git ignore。manifest/annotations 指纹独立，资料哈希与原冻结值一致。

- [ ] **Step 3: 写并验证错误/摘要语义**

API/DB/ES/MinIO/模型 401/429/5xx/timeout/解析失败进 errors；无评分输出不当普通 0 分；合理拒答是可评分结果，`OUTPUT_TRUNCATED` 标 TRUNCATED。summary 记录样本、缺失、重试、usage/费用（若提供）、方差/区间和 `NOT_RUN/N/A`；配置 actual_model 不符标配置错误。

- [ ] **Step 4: 实现分类与摘要并提交**

运行 `.venv/bin/python -m pytest evaluation/tests/unit evaluation/tests/contract/test_dataset_schemas.py -q && .venv/bin/python scripts/check_evaluation.py`，预期全绿。evaluation README 记录无成本校验命令，不宣称正式评测已执行。

```bash
git add evaluation scripts .gitignore
git commit -m "feat: define auditable evaluation run outputs"
```

### Task 2: 真实课件标注与检索/入库基线

**Files:**
- Create: `evaluation/datasets/software-testing/annotations/v1/{ingestion.json,retrieval.jsonl,rubrics.json,approval.md}`
- Create: `evaluation/runners/{ingestion,retrieval}.py`
- Create: `evaluation/tests/unit/{test_retrieval_metrics,test_annotation_integrity}.py`
- Create: `evaluation/tests/integration/test_retrieval_runner.py`
- Modify: `evaluation/datasets/software-testing/manifest.json`、`evaluation/README.md`

**Interfaces:**
- Consumes: T06 稳定 parser/chunk/ACTIVE 版本、T07 RetrievalService、Task 1 运行器 I/O。
- Produces: `evidence_recall_at_k(retrieved: Sequence[UUID], gold_sets: Sequence[set[UUID]], k: int) -> float`；`mrr_at_k(...) -> float`；`ndcg_at_k(..., graded_relevance) -> float`；`run_retrieval(config: RunConfig) -> RunSummary`；经用户审核的标注版本。

- [ ] **Step 1: 写手算指标和证据完整性失败测试**

必要证据全集在 k 内才 Recall=1，命中部分明确按设计的全集指标为 0；单/多证据分别统计，MRR 只表示首个必要证据，nDCG 仅在分级相关性存在时报告。无候选、重复 retrieved、gold 为空、跨课程/版本 gold 拒绝；同时报告上下文精确率和延迟。先运行红测。

- [ ] **Step 2: 实现指标、数据绑定与三组检索运行器**

固定 fixture、Embedding profile、top-k 和上下文预算，BM25/vector/hybrid 通过同一业务 RetrievalService 执行。每条 gold chunk 校验属于指定 course fixture/document version；acceptable regions 可映射多个合法 chunk，不能任意相关段落充数。支持 fake provider 回归，但真实检索质量需要批准的真实 Embedding。

- [ ] **Step 3: 从真实解析结果起草标注并提交用户审核**

对六份软件测试 PPTX 运行已验证 parser/chunker，按概念、计算、决策表、逻辑覆盖、数据流、跨文档、不可回答/澄清选择必要 chunk。每题保存输入、tags、reference/rubric、全部必要证据、answerability、annotator/reviewer、日期；数值题保存输入/计算/预期。不得先让被测模型回答当金标准，不把课件反推题冒充真实学生提问。

- [ ] **Step 4: 用户审核后才划分并运行基线**

向用户展示全部小规模输入或完整标注清单、代表性/缺失场景、Rubric 和证据；用户批准写入 `approval.md` 后才分层 dev/test（建议 60/40，最终按实际数量记录）。正式完整集目标 80–120 QA（≥20 多证据、≥15 不可回答/澄清），不是未审核时的凑数任务。真实付费/Embedding 调用前再确认模型、次数、预算；未批准保持 `NOT_RUN`。

- [ ] **Step 5: 运行无成本与获批基线验证**

运行 `.venv/bin/python -m pytest evaluation/tests/unit/test_retrieval_metrics.py evaluation/tests/unit/test_annotation_integrity.py evaluation/tests/integration/test_retrieval_runner.py -q`，预期全绿。真实基线仅在批准后执行 `scripts/run_evaluation.py retrieval --config <approved-config>`，输出 config/results/errors/summary/report；无标注/未运行时不生成数字报告。

- [ ] **Step 6: 提交**

```bash
git add evaluation scripts
git commit -m "feat: evaluate course evidence retrieval baselines"
```

### Task 3: 回答、记忆、复习、UI 与评审器校准

**Files:**
- Create: `evaluation/datasets/software-testing/annotations/v1/{qa.jsonl,memory.json,review.json}`
- Create: `evaluation/fixtures/judge_calibration/{human.jsonl,rubric.json}`
- Create: `evaluation/runners/{qa,memory,review,ui,report}.py`
- Create: `evaluation/tests/unit/{test_answer_metrics,test_memory_assertions,test_judge_smoke}.py`
- Create: `evaluation/tests/integration/{test_qa_runner,test_memory_runner,test_review_runner}.py`
- Create: `evaluation/reports/README.md`
- Modify: `evaluation/datasets/software-testing/annotations/v1/approval.md`

**Interfaces:**
- Consumes: T08–T11 真实 API/服务、Task 1/2 数据与运行器。
- Produces: `run_qa/run_memory/run_review/run_ui(config: RunConfig) -> RunSummary`；`citation_validity(...) -> CitationChecks`；`assert_memory_state_and_next_context(...)`；`oracle_null_smoke(judge: Judge, calibration: CalibrationSet) -> SmokeReport`；`compare_runs(baseline: Path,candidate: Path) -> ComparisonReport`。

- [ ] **Step 1: 写确定性回答/引用/记忆/复习失败测试**

引用编号映射/ID/course/version/locator 程序验证，无效编号不作为引用且最终正文清理；首版不检查 quote/offset。通用补充分区/无课程引用；不可回答正确拒答与可回答错误拒答分开。记忆检查真实 PG 状态和下一请求 context，覆盖偏好、纠正、遗忘、课程/用户切换、重复事件和无关记忆插入。复习验证来源、FSRS 固定时钟、事务幂等、来源失效；UI 验证白名单/注入/断流/真实操作。先运行红测。

- [ ] **Step 2: 实现各业务运行器与逐例输出**

每例保留 retrieved/gold/selected chunks、citation checks、memory assertions、latency、actual model/usage/stop_reason、错误和 trace 路径。配对有/无记忆使用独立用户/课程 fixture，随机左右顺序且允许平局/两者都差；UI 对比固定布局降级，不只比较视觉。完整记忆场景 20 组、复习卡 20–30 张需人工设计与用户审核，未批准标 NOT_RUN。

- [ ] **Step 3: 写并运行 oracle/null 和评审校准测试**

人工独立标注 20–30 个好/坏/边界输出，包括空答案、不知道、自信错答、答非所问、无/错引用；参考答案高分、空/常数低分，禁记忆后行为差异消失。LLM judge 按 correctness/completeness/groundedness/support/coverage 原子 Rubric 输出，引用有效性绝不让 LLM 猜。重复评分测方差，清晰案例目标约 90% 一致；失败案例评审错误过高暂停比较。

- [ ] **Step 4: 用户批准后运行真实比较**

正式运行前审核完整 QA/记忆/复习输入、评分方法、被测/评审模型、重复次数和预算；不得暗中换用户凭据或模型。至少比较 BM25/向量/混合、无检索风险对照、有/无记忆、固定 UI 降级；一次只改一个主要变量。两次以上报告波动/配对区间，至少 10 个典型失败，不能删失败样例或只报最佳。

- [ ] **Step 5: 运行可用验证并保留真实状态**

运行 `.venv/bin/python -m pytest evaluation/tests/unit/test_answer_metrics.py evaluation/tests/unit/test_memory_assertions.py evaluation/tests/unit/test_judge_smoke.py evaluation/tests/integration -q`，预期全绿。没有真实模型/审核标注时只交付 fake/oracle/null 工具测试和报告模板，所有真实质量指标保持 `NOT_RUN`。

- [ ] **Step 6: 提交**

```bash
git add evaluation
git commit -m "feat: add calibrated learning quality evaluations"
```

### Task 4: F14 完整部署、代理链路与最终验收报告

**Files:**
- Create: `deploy/{compose.yaml,backend.Dockerfile,frontend.Dockerfile,nginx.conf}`
- Create: `deploy/env/{backend.env.example,frontend.env.example}`
- Create: `deploy/scripts/{wait_for_dependencies.py,run_migrations.py,smoke_deployment.py}`
- Create: `backend/tests/contract/test_production_settings.py`
- Create: `evaluation/tests/integration/test_deployment_smoke.py`
- Create: `evaluation/reports/2026-12-23-final-acceptance.md`
- Modify: `README.md`、`AGENTS.md`、`docs/superpowers/specs/10-platform/f01-f14-infrastructure-deployment-design.md`

**Interfaces:**
- Consumes: T00–T12 已集成的开发功能与验证命令。
- Produces: `docker compose -f deploy/compose.yaml ...` 完整部署；一次性 migration job；API/Worker/Web 独立进程；Web `/api`/SSE 代理；部署 smoke 与最终验收报告。

- [ ] **Step 1: 写部署静态/安全失败测试**

检查基础设施精确镜像/pull_policy never，应用非 root、锁定 Python/Node 基础镜像和依赖，前端构建无秘密，后端/Worker 不自动迁移，Nginx SSE 关缓冲/请求体上限/安全头。错误凭据/端口冲突/依赖失败有界，不无限重启或泄漏秘密。先运行红测。

- [ ] **Step 2: 实现 Dockerfile、Compose 和迁移 job**

后端多阶段镜像供 API/Worker 不同 command 使用，前端构建静态产物由 Nginx 托管；Compose 复用基础设施约束，部署端口默认不公网暴露。秘密只运行时后端注入。`run_migrations.py` 在独立一次性 job 执行 Alembic upgrade head；服务依赖 readiness，而不是只依赖容器 started。

- [ ] **Step 3: 写完整部署浏览器/API 失败测试**

通过 Web 代理执行：迁移→健康→注册/登录→建课→上传/等待 ACTIVE→SSE 问答/引用→记忆纠正遗忘→制卡复习→小测→删除清理；断流、失败上传和 Worker 重启也覆盖。使用 fake provider 验证部署链路；真实 BYOK/Embedding 仅在已批准配置下单独运行。测试结束仅清理本任务创建的 `zhiyi` 部署资源。

- [ ] **Step 4: 构建、启动并运行真实部署验证**

执行 `docker compose -p zhiyi -f deploy/compose.yaml --env-file .env config` 检查无秘密，构建项目应用镜像，启动知忆完整 Compose 并等待本任务服务。运行 `.venv/bin/python deploy/scripts/smoke_deployment.py` 与 Playwright 部署配置；保存实际输出/失败，不以容器 Up 或 `/health/ready` 替代业务验收。

- [ ] **Step 5: 汇总 G0–G4 证据和最终报告**

最终报告列出实际功能、测试命令/数量/结果、硬件/软件/Git/数据/模型指纹、真实质量/延迟/用量（若已批准运行）、基线/消融、至少 10 个典型失败、评审一致性与限制。任何未运行标 `NOT_RUN`，无数据 `N/A`；没有真实质量结果时明确“功能与部署验收，不构成质量达标结论”。README/AGENTS 更新为实际验证命令和已知限制，不删除仍未覆盖的边界。

- [ ] **Step 6: 运行最终检查并提交**

运行后端/前端/评测全量测试、前端构建、OpenAPI/UI Schema drift、`git diff --check` 和敏感文件/secret 扫描；检查原始课件 manifest 哈希，确认无 `.env`、trace、数据库/ES/MinIO 数据或临时产物被暂存。只暂存本任务文件并提交：

```bash
git add deploy backend evaluation README.md AGENTS.md docs/superpowers/specs/10-platform/f01-f14-infrastructure-deployment-design.md
git commit -m "feat: verify complete deployment and acceptance"
```
