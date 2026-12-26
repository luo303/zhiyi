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


## 前端与流式输出

参考 [OpenAI 的智能界面设计](https://openai.com/zh-Hans-CN/index/how-we-built-intelligent-ui/)，保留课程领域的固定交互。react-markdown 与 remark-gfm 处理表格和列表，禁用 HTML、外部图片和模型链接，Lucide 提供图标。表格点击聚焦列，有序列表可切换步骤。只有后端映射过的编号可以展开引用，新消息记录版本号及完整命中切片。

SSE 客户端按 UTF-8 解码并支持 CRLF。每帧至多追加一次文本，练习表格先预览题干。收到 done 后切换成最终组件，历史气泡通过 memo 跳过重复渲染。上滑时停止跟随，停止生成会中止浏览器请求，无法保证上游立即停止计费。未完成的片段仅临时显示，用户发言可能已经保存。协议回归测试位于 frontend/tests/stream.test.mjs。
