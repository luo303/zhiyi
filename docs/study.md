# 课程回答和练习

```mermaid
flowchart LR
 Q[问题与可选模式] --> R[CourseAgent 多工具循环<br/>按需检索/浏览/连续阅读]
 R --> L[BYOK 流式生成最终回答<br/>工具前言不进正文]
 L --> M[Markdown]
 M --> C[后端映射 EvidenceRegistry 真实切片]
 C --> P{表格结构和来源有效}
 P -->|是| S[同事务存消息与练习]
 P -->|否| T[仅存原回答]
 S --> D[done 返回 items]
```

消息体 mode 可选 auto、compare、steps、cards、quiz。只影响格式指令，不改写用户发言或记忆证据。客户端按 Markdown 表格、有序列表和已验证 items 使用固定组件，不运行模型代码。流式阶段普通回答展示打字机平滑后的 Markdown，复习卡/小测只预览题干，练习表格在后端校验完成后才挂载 `<Deck>` 交互。非标准格式保留为 Markdown（非标准表格校验失败时 `items` 为空，显示原 Markdown）。

0007 study_items 关联消息与真实切片。每组最多十题，来源编号必须属于本次映射。验证不能保证模型选项、解析或引文语义正确。GET /api/v1/courses/{id}/study 汇总当前版本的练习，POST 同路径追加 /{item_id}，单选提交从零开始的 choice，卡片提交 remembered，后端记录最近一次掌握状态。练习面向自学，答案下发客户端。历史会话保留旧版本练习，删除资料级联删除题目，消息和引用快照保留。


## 前端与流式输出

参考 [OpenAI 的智能界面设计](https://openai.com/zh-Hans-CN/index/how-we-built-intelligent-ui/)，保留课程领域的固定交互。react-markdown 与 remark-gfm 处理表格和列表，禁用 HTML、外部图片和模型链接，Lucide 提供图标。表格点击聚焦列，有序列表可切换步骤。只有后端映射过的编号会渲染成可点击的引用角标 `[n]`，点击后弹出浮层引用卡片展示来源与切片原文（默认不展示底部引用列表），新消息记录版本号及完整命中切片。

SSE 客户端按 UTF-8 解码并支持 CRLF，兼容跨块拆分的事件与多行 `data:`，收到 `done` 即结束读取。思考过程（`reasoning`）在独立面板流式展示并在完成后收起，不进入正文与引用；正文经打字机平滑与 Markdown 55ms 限帧渲染，组件映射为模块常量，保证流式中点击步骤/表格不丢状态。上滑时停止跟随并显示“回到底部”按钮。

停止生成或关闭页面断开连接时，后端会立即关闭上游对话模型 HTTP 连接；若已有非空正文，以 `status='stopped'` 落库部分回答、思考与引用（**不生成练习题**），前端随后从后端同步持久化消息，刷新后仍可见；若正文尚未开始则只保留用户发言。只有 `status='completed'` 的回答参与记忆提炼。完整流式协议与性能设计见 [chat-streaming.md](chat-streaming.md)。协议与流式状态回归测试位于 `frontend/tests/stream.test.mjs`、`chat-state.test.mjs`、`run-stream.test.mjs`、`typewriter-preview.test.mjs`、`throttle.test.mjs`（统一命令 `node --test tests/*.mjs`）。
