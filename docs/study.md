# 课程回答和练习

```mermaid
flowchart LR
 Q[问题与可选模式] --> R[原混合召回]
 R --> L[一次 BYOK 流式回答]
 L --> M[Markdown]
 M --> C[后端映射引用]
 C --> P{表格结构和来源有效}
 P -->|是| S[同事务存消息与练习]
 P -->|否| T[仅存原回答]
 S --> D[done 返回 items]
```

消息体 mode 可选 auto、compare、steps、cards、quiz。只影响格式指令，不改写用户发言或记忆证据。客户端按 Markdown 表格、有序列表和已验证 items 使用固定组件，不运行模型代码。流式阶段先展示正文，练习表格在完成后交互。非标准格式保留为 Markdown。

0007 study_items 关联消息与真实切片。每组最多十题，来源编号必须属于本次映射。验证不能保证模型选项、解析或引文语义正确。GET /api/v1/courses/{id}/study 汇总当前版本的练习，POST 同路径追加 /{item_id}，单选提交从零开始的 choice，卡片提交 remembered，后端记录最近一次掌握状态。练习面向自学，答案下发客户端。历史会话保留旧版本练习，删除资料级联删除题目，消息和引用快照保留。
