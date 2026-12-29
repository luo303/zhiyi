# 前端界面与动效

```mermaid
flowchart LR
  Shell[应用导航与主题] --> Library[课程画廊或列表]
  Shell --> Settings[模型设置]
  Shell --> Memory[记忆管理]
  Library -->|按需加载| Workspace[课程工作区 CoursePage]
  Workspace --> LiveStore[按会话 live store<br/>useSyncExternalStore]
  LiveStore --> Stream[打字机平滑 ~60fps<br/>练习题干预览]
  Stream -->|异步加载| Answer[Answer chunk<br/>react-markdown 55ms 限帧]
  LiveStore --> Reasoning[ReasoningPanel<br/>思考与工具时间线交错]
  Answer --> Cite[点击引用角标<br/>CitationCard 浮层卡片]
  Workspace -->|完成后 items| Deck[异步加载交互练习 Deck]
```

- App.tsx 按路由高亮导航。桌面左侧导航，780px 及以下改用顶部导航，资料与练习各自使用内容区。主题默认深色，主题和课程视图偏好分别写入浏览器本地的 `zhiyi-theme` 和 `zhiyi-view`。
- Motion.tsx 使用 GSAP 3 与 Lucide React。页面入场使用局部选择器，切换或卸载时撤销动画和指针监听。`useEntrance(selector, key, { y = 15 })` 支持关闭纵向位移：`App.tsx` 对 `main` 调用时传 `{ y: 0 }`（只做透明度淡入），因为 `main` 高度本身就是 `100dvh`，若做 `y: 15` 下移会把文档高度短暂撑出视口（约 0.48s），导致每次切换页面右侧闪现窗口滚动条；同时在路由 `pathname` 变化时执行 `window.scrollTo(0, 0)` 回到顶部。工作区内部网格补齐 `grid-template-rows: minmax(0, 1fr)` 与 `.workspace aside { min-height: 0 }`，确保长会话列表只在侧栏内部滚动而不撑破整页高度。封面用四组参数曲线生成 SVG，共享路径数据。鼠标悬停只改变视角，大图缓慢旋转。系统减少动态效果时关闭装饰动效。
- 全局滚动条样式（`styles.css`）：使用主题变量 `--scrollbar-thumb` / `--scrollbar-thumb-hover`（深浅主题分别调透明度）定义 `::-webkit-scrollbar`（8px 宽/高、999px 圆角、2px 透明边框 + `background-clip: padding-box` 形成内缩留白效果，hover/active 加深，轨道与角落透明）；Firefox 标准属性 `scrollbar-width: thin; scrollbar-color: var(--scrollbar-thumb) transparent` 仅包在 `@supports (-moz-appearance: none)` 内（避免 Chrome 因非 `auto` 的 `scrollbar-width` 忽略 `::-webkit-scrollbar` 圆角样式）；内部滚动容器（`.workspace aside`、`.scroll`、`.review-scroll`、代码块/对比表）设置 `scrollbar-gutter: stable`，减少内容增减时滚动条出现/消失造成的横向抖动。
- 会话切换加载态（`src/chat/conversation-view.ts` 纯函数 `resolveConversationView`）：`welcome` 欢迎页只在用户主动处于“新会话”状态（`active === undefined`）且初始课程加载完成时显示；点击某个尚未加载过历史的已有会话时，`active` 立即更新，若本地无该会话缓存（`history[active] === undefined`）且无正在进行的 `liveTurn`，显示轻量加载占位（`.chat-history-loading`，文案“正在加载会话记录…”），接口返回后直接渲染历史消息；已有缓存的会话立即展示缓存内容并在后台静默刷新。请求详情带每会话递增序号（`fetchSeq`），快速连续点击多个会话时过期响应不会覆盖新选择或同一会话更新的结果，接口失败时显示错误横幅而不是永久卡在加载态。
- 课程工作区（`pages/CoursePage.tsx`）：通过 `lazy` 分别按需加载 `./Answer`（含 `react-markdown` + `remark-gfm` 与流式正文渲染）和 `./Study`（`Deck`/`Review`），保持 `CoursePage` 入口包轻量。`Source` 独立在 `pages/Source.tsx`，仅供 `Study` 内的练习卡片来源复用；回答不再默认展示底部引用长列表，点击正文角标改为由 `CitationCard.tsx`（Portal 浮层）展示引用原文，思考面板 `Reasoning.tsx` 按 `reasoning-timeline.ts` 把思考文本与工具调用按时间顺序交错渲染。
- Mermaid 图（`pages/MermaidBlock.tsx` + `src/chat/mermaid-block.ts`）：`Answer` 的 `pre` 组件识别 `language-mermaid` 代码块。流式阶段和渲染失败时显示原样源码（失败附“Mermaid 语法无法渲染”提示）；非流式后按需动态 `import('mermaid')`（v11，`securityLevel: 'strict'`、`suppressErrorRendering: true`）串行渲染为 SVG，按“源码+主题”在内存缓存最近 60 个结果，切换深浅主题或变更源码时重渲染。SVG 的根 id、marker 引用与内嵌 `<style>` 选择器按实例重写为 `mermaid-<useId>` 命名空间，避免同页重复图 id 冲突；渲染结果仅由 Mermaid 自身输出注入，失败回退为纯文本代码块。块顶部工具栏支持复制源码和打开 `<dialog>` 放大预览（支持“原始大小/适应窗口”切换）。
- 系统提示要求模型画流程图、时序图、状态图、用例图或知识关系图时输出 ` ```mermaid ` 源码（节点文字加引号，引用编号标在图外正文），不再用 ASCII 字符画箭头。后端 `_extract_citations` 在映射 `[n]` 前先移除围栏代码块（`` ``` `` / `~~~`）与行内代码，避免 Mermaid 节点编号或代码片段被误判为引用。
- 流式与并发：对话流式状态存放在模块级 `live` store（`src/chat/live.ts`），组件通过 `useSyncExternalStore` 订阅当前会话的 `LiveTurn` 与正在生成的会话 ID 列表；切换会话、资料/复习面板不中断在途流，不同会话可并发。打字机与 Markdown 限帧放在被 `memo` 的 `Answer` 子组件内部，历史气泡不参与逐 token 重渲染。具体协议、停止落库、思考面板和限帧策略见 [对话流式技术方案](chat-streaming.md)。
- 消息列表滚动由 `pages/MessageViewport.tsx` 负责：仅在用户距底 72px 内自动跟随，`ResizeObserver` 监听内容变化，上滑超过 160px 显示“回到底部”按钮；尊重 `prefers-reduced-motion`。
- 验证：在 `frontend/` 下执行 `npm run build`（含 `tsc --noEmit`）和 `node --test tests/*.mjs`（Node 24 原生 TS 测试，共 47 个，覆盖 SSE 协议、live store、停止/错误同步、思考-工具时间线构建、思考计时整数秒格式化（`duration.ts`）、会话视图状态判定 `conversation-view`、引用卡片定位 `citation-placement`、打字机、限帧、练习防剧透和 Mermaid 源码提取/主题缓存键/实例 id 命名）。浏览器检查覆盖深浅主题、系统动效开关、桌面与窄屏布局、引用卡片开关与切换、练习提交、流式中途停止与切会话后台生成。另在隔离无头 Chrome（CDP）实测：12ms 间隔采样下首页/记忆/模型设置/课程页来回路由切换与工作区“会话/资料/复习”切换全程 `document.documentElement.scrollHeight - innerHeight === 0`（无瞬时溢出）；用 Fetch 拦截人为延迟未加载会话详情接口 900ms，10ms 采样全程无 `.welcome` 出现；点击正文引用角标后 `.citation-card` 以 `position: fixed, z-index: 120` 紧贴角标下方 10px 弹出，锚点滚出滚动区自动关闭，`390px` 移动视口左右严格保持在 `[12px, 378px]`；Mermaid 流程图在深浅主题切换后正确重渲染、非法语法与流式阶段回退显示源码、放大 dialog 生效且无残留临时 DOM。
