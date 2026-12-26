# 前端界面与动效

```mermaid
flowchart LR
  Shell[应用导航与主题] --> Library[课程画廊或列表]
  Shell --> Settings[模型设置]
  Shell --> Memory[记忆管理]
  Library -->|按需加载| Workspace[课程工作区]
  Workspace --> Stream[SSE 文本预览]
  Stream -->|普通回答| Answer[按需加载 Markdown]
  Stream -->|验证后的题目| Deck[交互练习]
```

- App.tsx 按路由高亮导航。桌面左侧导航，780px 及以下改用顶部导航，资料与练习各自使用内容区。主题默认深色，主题和课程视图偏好分别写入浏览器本地的 `zhiyi-theme` 和 `zhiyi-view`。
- Motion.tsx 使用 GSAP 3 与 Lucide React。页面入场使用局部选择器，切换或卸载时撤销动画和指针监听。封面用四组参数曲线生成 SVG，共享路径数据。鼠标悬停只改变视角，大图缓慢旋转。系统减少动态效果时关闭装饰动效。
- 列表和对话继续使用原有 API，流式正文按帧追加。GSAP 不处理逐词输出。Markdown 和练习协议见 [课程回答和练习](study.md)。
- 验证使用 `npm run build` 和 Node 24 的 `node --test tests/stream.test.mjs`。浏览器检查可覆盖深浅主题、系统动效开关、桌面和窄屏布局、练习提交及流式中止。
