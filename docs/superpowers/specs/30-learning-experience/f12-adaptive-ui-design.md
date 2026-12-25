# F12 智能界面与固定组件协议技术方案

- 状态：已批准待开发（2026-12-23）；尚未实现页面；2026-12-25 对齐 F08 的 API 直连流式与编号引用
- 日期：2026-12-23
- 前置：F05/F08/F10/F11
- 责任：前端与学习体验负责人

## 1. 目标与取舍

在对话主区呈现回答、引用、对比、小测、复习预览、文档进度和学习摘要。采用固定组件注册表 + 版本化 Schema，不执行模型生成的 HTML/JS/React/事件代码，不追求任意开放 Agent UI。

模型可以建议块类型，后端基于用户意图、可用证据和业务数据决定是否生成；普通回答不强行加表格。

## 2. 通用块协议

```json
{
  "block_id": "uuid",
  "type": "comparison_table",
  "version": 1,
  "data": {}
}
```

后端 Pydantic 与前端 Zod/等效 Schema 双重校验。公共约束：字符串长度、数组长度、总字节、course/owner、引用 ID、纯文本内容。未知 type/version 或非法 data 渲染文本降级并记录原因，不执行任何内容。

前端注册表：

```text
blockRegistry: Record<`${type}@${version}`, Component>
```

注册表由代码维护，模型不能新增组件、传入函数、style 字符串、事件处理器、iframe、自动 URL 跳转或 raw HTML。Markdown 仅支持安全子集，禁用原始 HTML 和危险链接协议。

## 3. 组件 Schema v1

### `answer@1`

`{text, citation_ids: string[]}`。普通回答主锚点，文本来自课程回答 `content`，不混入 general_content；正文中的 `[n]` 由服务端映射到引用列表，前端按编号高亮，不依赖服务端偏移；通用补充使用独立界面区域而非 citation answer。

### `citation_list@1`

`{citation_ids: string[]}`，所有 ID 必须属于当前消息。来源详情从已验证 citations 读取，不由模型传 URL。

### `comparison_table@1`

```json
{
  "title": "边界值与等价类",
  "columns": ["比较维度", "边界值分析", "等价类划分"],
  "rows": [{"label": "关注点", "cells": ["文本", "文本"]}],
  "citation_ids": ["uuid"]
}
```

最多 5 列、12 行；窄屏横向滚动或转列表，单元格不渲染脚本。

### `key_points@1`

`{title, items:[{text,citation_ids[]}]}`，最多 12 项，事实项必须能关联有效课程引用。

### `quiz@1`

`{quiz_id}` 为唯一业务引用，前端通过 GET 获取公开题目/选项；块、SSE、HTML 和客户端状态中均不包含 correct_answers/explanations。提交后单独展示反馈。

### `review_card_preview@1`

`{card_id}`；通过 API 获取 DRAFT 的问题、答案、来源、状态，确认按钮调用 activate。模型不能直接使卡片 ACTIVE。

### `document_progress@1`

`{document_id}`；状态通过文档 API/事件读取真实阶段和错误码，模型不能构造完成百分比。

### `learning_summary@1`

`{course_id, memory_ids: string[]}`；复习计数、记忆内容从本人 API 读取，不接收模型编造数字。无权限/关闭个性化时隐藏或显示设置提示。

## 4. 生成与保存

- F08 课程正文流与 UI 生成路径分离；课程正文不要求 JSON，避免任意 JSON 打断回答。
- 服务端先保存 quizzes/cards 等实体，再发送只含 ID 的 UI 块。
- 块事实只能使用本次 F07 候选与已验证引用；后端再次检查课程/owner/版本。
- 非法 JSON/未知组件/引用错误：丢弃该块，保留普通回答和引用，记录 `UI_BLOCK_INVALID`；只有块失败不将整条消息判失败，也不得把课程回答降级为未校验文本。
- `ui_blocks` 表：`id, message_id, owner_id, course_id, type, version, data_json, status, fallback_reason, created_at`，同 message/block_id 幂等。

## 5. SSE 与客户端状态

按 F08 顺序接收 message_started、retrieval_completed、answer_delta(course/general)、citation、ui_block、message_completed/error。块必须完整发送，客户端不拼接半个 JSON。

- sequence 去重，block_id 幂等更新，缺序号时拉取最终消息。
- 课程和通用区域分别渲染；通用区固定标注，不能制卡或继承课程引用。
- 卡片/小测/记忆/遗忘等操作使用普通 HTTP + CSRF/幂等，模型不暗中执行。
- 断流时保留已显示文本但标未完成；服务端最终状态为 `CANCELLED`/`FAILED`/`INTERRUPTED`（若已完成则 `COMPLETED`），以 GET 最终状态为准。

## 6. 页面组成

```text
应用壳：课程导航 / 设置（模型） / 会话
课程工作台：文档管理 / 对话 / 引用抽屉 / 今日复习 / 学习记忆
模型设置：配置列表 / 编辑密钥 / 测试连接 / 能力状态
复习页：卡片题目 / 翻转答案 / 四评价 / 到期时间
```

桌面主区 + 可折叠上下文侧栏；移动端单栏抽屉。加载、空课程、无文档、无模型、资料不足、错误/取消、未知组件降级均有明确界面状态。

## 7. 安全与可访问性

- 键盘可操作导航、引用、弹层、卡片评价；焦点返回触发按钮。
- 不仅用颜色表示正确/错误/加载；状态用文本，流式区域有适当 aria-live，避免每 token 打断阅读。
- 流式回答不导致主要按钮持续位移；长表格、长引用、代码块有小屏降级。
- 引用点击只打开同用户/课程固定版本；禁止 `javascript:`、data HTML、未知协议链接。
- 具体视觉风格在前端实施任务中单独评审，不能用样式美观替代协议/业务正确性。

## 8. 验收

1. 每 type/version 的合法、缺字段、额外字段、超长、未知枚举测试。
2. XSS/HTML/脚本/危险 URL/伪造引用 ID 不执行，文本降级可用。
3. 小测答案在提交前无泄漏，操作按钮真实调用业务 API。
4. SSE 断流、重复/乱序事件、UI 失败保留普通回答；课程回答不因 UI 失败降级。
5. 桌面/移动、键盘、焦点、缩放和可访问性浏览器验收。
6. 通用知识分区与制卡边界、历史消息重渲染和版本引用正确。
