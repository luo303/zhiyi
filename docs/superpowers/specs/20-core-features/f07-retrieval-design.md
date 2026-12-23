# F07 课程混合检索与证据选择技术方案

- 状态：已批准待开发（2026-12-23）；尚未实现或取得检索分数
- 日期：2026-12-23
- 前置：F06/F11
- 下游：F08 问答、F10 卡片、F13 检索评测

## 1. 目标

在当前用户、当前课程、当前活动文档版本内，以 BM25 + 向量 + 应用层 RRF 找出可回答问题的必要证据，并保留可复现追踪。记忆、通用模型知识和跨课程资料不进入证据集合。

## 2. 输入与输出

```python
class RetrievalRequest(BaseModel):
    owner_id: UUID
    course_id: UUID
    original_query: str
    retrieval_query: str
    active_version_ids: list[UUID]
    mode: Literal["bm25", "vector", "hybrid"] = "hybrid"
    candidate_limit: int = 40
    final_limit: int = 8

class RetrievedChunk(BaseModel):
    chunk_id: UUID
    document_version_id: UUID
    ordinal: int
    text: str
    locator: dict
    bm25_rank: int | None
    vector_rank: int | None
    rrf_score: float
    expanded_from: UUID | None
```

`owner_id/course_id/active_version_ids` 由服务端生成，不能由请求覆盖。课程无 ACTIVE 文档、Embedding 配置不符或索引一致性异常时返回明确状态，不静默查询其他索引。

## 3. 查询改写

仅对存在指代/省略的多轮问题调用用户生成模型，将近期消息和当前问题改写为独立查询。原问题始终保留；改写失败使用原问题，不让改写扩大课程范围。改写 prompt 不包含密钥，输出为短文本并限制长度。首轮无指代问题直接使用原问题，避免不必要调用。

## 4. 两路召回

### BM25

- 通过课程 alias 查询，filter：`owner_id + course_id + terms(active_version_ids)`。
- `match(text + heading_path)`，默认 top 40，记录 `_score` 和 rank。
- 首期使用 ES 自带标准分析器建立基线；中文分析器只有在镜像实测后才作为独立 profile 比较，不安装插件。

### 向量

- 对 `retrieval_query` 使用当前课程 embedding_profile 同配置生成 1024 维向量。
- `knn` 过滤同样约束 owner/course/版本，candidate/top-k 有界。
- 校验响应模型、维度、数值有效；不能混用其他 profile 的索引。

### RRF

```text
score(chunk) = Σ 1 / (60 + rank_in_channel)
```

只统计实际返回的通道，按 rank 从 1 开始；平分时 rank 按下游稳定规则固定。排序为 `rrf_score DESC, best_single_rank ASC, chunk_id ASC`。同 chunk 两路命中累加，不重复上下文。

## 5. 扩展与最终上下文

- 对高分候选可按同文档 ordinal 补前后各 1 个 chunk，记录 `expanded_from`；扩展块也必须属于活动版本。
- 去重后按 RRF 主块排序，优先保留覆盖不同必要文档/章节的证据；不为了多样性删除唯一关键证据。
- 默认 top 8，受最大总 token 和单 chunk 长度限制；截断规则记录在 trace，不把截断后的不完整证据当作完整可答。
- 相同内容多版本重复只保留当前活动版本；冲突资料保留冲突来源。

## 6. 可答性判定

分为确定性预检和生成器证据判断：

1. 无活动版本/无候选/候选低于阈值/索引不一致 → 返回拒答或配置错误。
2. 将候选证据交生成器输出 `answerable / needs_clarification / insufficient` 与使用的 chunk IDs。
3. 服务端验证使用 IDs 属于本次候选；资料不足不能用通用先验补齐。
4. 阈值只在开发集调参并记录 profile，同时报告可回答题错误拒答和不可回答题误答。

“向量 cosine 高”不是必然可答；不能固定一个未测的阈值。冲突证据回答差异并引用双方，不按最新上传时间无提示覆盖。

## 7. 检索追踪

```text
retrieval_traces
  id UUID, message_id UUID NULL, owner_id, course_id,
  original_query, rewritten_query,
  active_version_ids_json, embedding_profile, chunking_profile,
  bm25_candidates_json, vector_candidates_json,
  fused_candidate_ids, selected_chunk_ids,
  parameters_json, abstention_reason,
  timings_json, created_at
```

候选记录限制条数、字段和总字节；默认不记录完整上下文或密钥。模型调用用量与实际模型另存 F11 追踪。开发/评测可查看逐例候选，普通用户只见已选来源。

## 8. 接口与缓存

内部服务接口供 F08/F10 调用；可选只读调试 API `POST /courses/{id}/retrieval-preview` 仅开发环境开放。缓存（若后续增加）必须包含 owner/course/活动版本/profile/查询指纹，首期不引入 Redis。活动版本改变后旧缓存不得使用。

## 9. 验收

1. 固定输入比较 BM25、向量、RRF，RRF 手算样例和稳定排序通过。
2. 跨用户/课程/归档版本/未发布索引无召回；活动版本过滤不能省略。
3. 多证据召回、相邻扩展去重、token 截断和冲突来源行为正确。
4. Embedding 失败、空课程、索引不一致、改写失败分别可解释。
5. 固定课件上报告 Evidence Recall@5/10、MRR@10、nDCG（适用时）、上下文精确率与延迟；未执行标 NOT_RUN。
