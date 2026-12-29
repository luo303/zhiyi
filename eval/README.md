# 检索评测资料索引

本目录保留课程资料 RAG 检索评测的黄金集、评测脚本和结果。评测版本不会被覆盖，便于后续对比追溯。

## 版本

| 版本 | 黄金集 | 评测脚本 | 结果 | 报告 | 说明 |
| --- | --- | --- | --- | --- | --- |
| v1（基线，保留） | [retrieval_golden.json](retrieval_golden.json) | [run_retrieval_eval.py](run_retrieval_eval.py) | [results/retrieval_eval.json](results/retrieval_eval.json) | [../docs/retrieval-eval.md](../docs/retrieval-eval.md) | 40 题，84 条 gold 证据；9 份课件；章节级召回 |
| v2（当前） | [retrieval_golden_v2.json](retrieval_golden_v2.json) | [run_retrieval_eval_v2.py](run_retrieval_eval_v2.py) | [results/retrieval_eval_v2.json](results/retrieval_eval_v2.json) | [../docs/retrieval-eval-v2.md](../docs/retrieval-eval-v2.md) | 120 题 = v1 的 40 题 core + 32 多跳/跨节 + 28 口语化 + 20 不可回答；100 可回答 / 20 不可回答；253 条 gold 证据 |

v1 基线文件的 SHA-256（在 v2 开始时记录，未被修改）：

- `retrieval_golden.json`: `0261b503316e1cce6982f5a5667cc0787e886add30c24d4661b11c2d8ec7681f`
- `results/retrieval_eval.json`: `475b1c47cdd18b135f43f63a2656c761297f92d870c5069ccd236168c7887603`
- `docs/retrieval-eval.md`: `f766e53a862f4faa733a1dda64509fb8b9f3606459bfd252d0f3d21848900d5c`

v1 对应提交：`40acafd`（黄金集/评测器/结果）、`f23a3a7`（v1 报告）。v2 追加文件，不覆盖 v1。

v2 文件 SHA-256：

- `retrieval_golden_v2.json`: `5906f2ff82401ff6c01789c6bf34e50a0bd7df49d06392cc65079c91bd952f21`
- `results/retrieval_eval_v2.json`: `b32782e96536409f87f2aa603ea64008bafc5872033a5bc5432ecbbdbd1beb9b`
- `run_retrieval_eval_v2.py`: `c2c42af680407851bedeeddb7fad3dc3c510066a331401fd047c34fd9cccebac`

## 命令

两个评测器都使用隔离的临时 PostgreSQL 数据库、ES 索引和 MinIO bucket；真实调用平台 `BAAI/bge-m3`；不调用对话 LLM；运行结束自动清理，不触碰开发库用户数据。`--run` 才会真正联网并消耗平台 Embedding 额度；不带 `--run` 只校验黄金集。

```bash
# v1 基线（保留，可重现）
# 显式输出到新文件，避免覆盖保留的 v1 基线结果
PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval.py --run --output eval/results/retrieval_eval_v1_rerun.json

# v2 当前评测（默认读取 v2 黄金集）
PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval_v2.py
PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval_v2.py --run

# 只跑单个数据集（调试用；仍会校验全部黄金集）
PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval_v2.py --run --dataset-id easyv-engineering
```

## 视觉样例

[visual_probes_v1.json](visual_probes_v1.json) 单独保留 12 道人工读图样例。按指定页和区域核对 11 道可回答题的全部事实及引用原图，剩下 1 道只在指定表格内不可回答。此集合用于人工验收，不混入 v1/v2 指标。旧版黄金证据仍按文字转写匹配，实际入库采用保留空单元格的表格布局。

## 版本规则

- 修改检索、切分、Embedding 或索引 mapping 后，如要重跑评测，应使用新版本文件名/报告，保留旧记录；不要覆盖既有 golden 集与结果。
- v2 保留 v1 的 40 题并标记 `origin: "v1"`、`focus: "core"`；v1 基线可用于对照，但不能把 v2 全量指标与 v1 直接当成“检索提升”，因为题目构成不同。
- 不可回答题单独统计，不进入可回答题 Hit@k / MRR / 证据召回的分母；它们用于检查检索是否有弃答能力、以及是否为生成层提供拒答边界。
- `abstention_analysis` 中的 top1 向量相似度与阈值扫描是**探索性离线分析**，当前产品没有弃答阈值；不能直接当作生产配置。
