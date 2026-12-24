# F13 评测数据、运行器与报告实施技术方案

- 状态：已批准待开发（2026-12-23）；真实资料已归档，未标注或运行评测
- 日期：2026-12-23
- 前置：F06–F12 按层接入
- 责任：评测负责人，课程标注与模型预算需用户/架构审核

## 1. 目标与边界

通过真实业务链路验证解析、检索、回答、引用、记忆、复习、UI、权限和性能，输出逐例证据和可复现配置。不另写简化问答替代被测系统，不编造基线或把未运行写成通过。

## 2. 数据目录与版本

```text
evaluation/
  datasets/
    software-testing/
      manifest.json
      source-documents/v1/         # 已授权的六份 PPTX
      annotations/v1/
        ingestion.json
        retrieval.jsonl
        qa.jsonl
        memory.json
        review.json
        rubrics.json
        approval.md
    software-project-management/  # 独立 PDF，解析前不生成金标准
    easyv-engineering/            # 独立 Markdown 资料集
  fixtures/                       # 合成损坏文件、DOCX 等格式覆盖
  runners/
  baselines/<run_id>/
  comparisons/<comparison_id>/
  reports/
```

原始资料版本和标注版本独立。改变原文件、解析/切分/Embedding、必要证据或 Rubric 都要产生对应新指纹；不能覆盖历史分数。真实课件已有用户项目管理授权，其他个人数据仍需单独授权。

## 3. 标注 Schema

每条 QA：

```json
{
  "case_id": "st-qa-0001",
  "dataset_version": "v1",
  "split": "dev",
  "course_fixture_version": "source-v1+parser-v1+chunking-v1+embedding-v1",
  "input": "……",
  "conversation_script": [],
  "tags": ["boundary_value", "multi_document"],
  "difficulty": "medium",
  "reference_answer": "……",
  "grading_rubric": {
    "required_points": ["……"],
    "forbidden_claims": ["……"]
  },
  "gold_chunk_ids": ["uuid"],
  "acceptable_source_regions": [{"document_version_id":"uuid","locator":{}}],
  "answerability": "ANSWERABLE",
  "annotation_source": "HUMAN_VERIFIED",
  "annotator": "internal-id",
  "reviewed_by": "internal-id",
  "created_at": "RFC3339",
  "updated_at": "RFC3339"
}
```

`answerability ∈ ANSWERABLE/INSUFFICIENT/NEEDS_CLARIFICATION`。多证据题必须列出全部必要证据；允许多个可接受区域但不接受“任意相关段落”充数。数值题保留输入、计算过程和预期结果。

标注顺序：冻结原始资料→真实解析/索引→选择稳定 chunk→写问题/答案/Rubric→第二人复核→用户审核→分层划分开发/保留测试集。不能先让被测模型答一遍再当金标准。

## 4. 软件测试首批覆盖

建议 80–120 QA，其中至少 20 多切片/多文档、15 不可回答/澄清；20 组多会话记忆场景、20–30 来源复习卡。真实学生提问优先，尚未收到的不能冒充真实提问。

- 概述：错误→缺陷→失效→事故，静态/动态测试、原则与局限。
- 实例：三角形、NextDate、佣金、SATM 的输入规则和预期结果。
- 边界值：最小/最大/越界组合、等价类配合与计算。
- 决策表：条件桩、动作桩、规则合并与不可达组合。
- 逻辑/路径：语句、判定、条件、组合覆盖与路径判断。
- 数据流：定义/使用、定义清除、du 路径与覆盖。
- 跨文档：同一案例比较不同测试方法，引用所有必要证据。
- 负例：课件未覆盖、缺少输入、要求读取不可见图像、跨软件项目管理/EasyV 诱导。

项目管理 PDF 在 PyMuPDF 核验后另建数据；不能与软件测试拼成一门“综合课”。EasyV 笔记可用于跨课程隔离与独立工程问答。

## 5. 运行器架构

```text
runners/
  common/       # 数据读取、配置指纹、原子写入、时钟、重试
  ingestion.py
  retrieval.py
  qa.py
  memory.py
  review.py
  ui.py
  report.py
```

- 通过业务 API/服务用例执行，保留真实权限、检索、引用校验、记忆和调度；必要时用测试专用 fixture 创建接口。
- 每例独立用户/课程或严格清理 fixture，记忆场景不能串污染。
- 固定模型、参数、prompt 版本、应用 Git commit/脏标记、数据/文档/索引 profile。
- 支持模型桩用于无成本回归；真实模型运行单独批准并记录实际模型、usage、价格信息（若提供）。
- 重试只针对网络/限流且有上限，失败尝试和最终可评分输出分开记录。

## 6. 输出契约

每次运行：

```text
config.json
results.jsonl
errors.jsonl
summary.json
report.md
traces/               # 默认忽略，可能含个人数据
```

`results.jsonl` 每个 `(case_id,repetition)` 一行，字段：状态、split/tags、grades、retrieved/gold/selected chunks、citation_results、memory_assertions、latency、model/usage、judge_model/usage、stop_reason、trace_path、error_count。

- 每例即时原子落盘，重跑幂等恢复；错误响应、超时、基础设施失败进 errors.jsonl，不当普通 0 分。
- `TRUNCATED` 单独统计；合理拒答是可评分结果，不是系统错误。
- `summary.json` 记录样本数、缺失数、方差/区间、token/费用和 `NOT_RUN/N/A`。
- 配置指纹不包含 API Key、Authorization、主密钥、URL secret query 或可还原凭据。

## 7. 指标实现

- 检索：Evidence Recall@5/10 要求必要证据全集；MRR@10；nDCG（有分级相关性时）；上下文精确率。
- 回答：Rubric 原子属性 correctness/completeness/groundedness；引用程序检查 validity，论断级 support/coverage 用评审。
- 拒答：不可回答正确拒答、可回答错误拒答分别统计。
- 记忆：真实 DB 状态、下一请求上下文与行为、有/无记忆配对、无关记忆插入率。
- 复习：来源质量、FSRS 固定时钟/参考向量、事务幂等、来源失效。
- UI：Schema/白名单/注入/断流/降级、真实操作和可访问性。
- 安全：跨用户/课程/版本泄漏、密钥泄漏、伪引用、未发布文档使用硬门槛零违规。

## 8. 评审器与实验纪律

先人工独立标注 20–30 个好/坏/边界输出，校准 LLM 评审；清晰案例目标约 90% 一致，失败案例评审错误过高则暂停全量比较。空答案/不知道/自信错答/答非所问低分，参考答案通过；重复评分测方差。

正式运行前 oracle/null smoke：参考答案高分、空/常数低分、禁记忆后行为差异消失。比较组固定 BM25/向量/混合、无检索（仅风险对照）、有/无记忆、固定布局/UI。一次只改一个主要变量，报告质量、代价和失败案例。

质量阈值在真实基线后与用户确认；付费运行前审核数据、评分方法、模型、重复次数和预算。保留测试集不能反复调参，否则转开发集并补新样例。

## 9. 验收

1. manifest、标注、文档版本、chunk 和 Rubric 校验器通过，抽样人工复核。
2. 每组基线、逐例结果、错误、配置和报告可复现，无密钥泄露。
3. 中断恢复不重复写成功行，失败与正常低分分开。
4. oracle/null 和评审校准通过才允许正式比较。
5. 报告含绝对值、样本量、方差、基线/消融、至少 10 个典型失败与已知限制。
6. 当前未标注、未运行、PDF 未解析状态均如实保留 `NOT_RUN`。
