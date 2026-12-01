---
name: "MO-Harness · Compact Developer Workspace"
description: "纵向窄侧栏、圆角主区与紧凑输入的 Agent 开发工作台"
colors:
  surface-rail: "#eee5d7"
  surface-rail-dark: "#191815"
  surface-canvas: "#fcf8ef"
  surface-canvas-dark: "#211e1b"
  surface-panel: "#f4ebdd"
  surface-panel-dark: "#2a2520"
  surface-raised: "#fffbf4"
  surface-raised-dark: "#2f2823"
  surface-hover: "#eadecd"
  surface-hover-dark: "#342c25"
  surface-selected: "#ead9c3"
  surface-selected-dark: "#3d3026"
  surface-pressed: "#e0cdb4"
  surface-pressed-dark: "#47382d"
  surface-user: "#f0e4d3"
  surface-user-dark: "#302821"
  text-primary: "#2c251f"
  text-primary-dark: "#eee5d9"
  text-secondary: "#655749"
  text-secondary-dark: "#c7b8a7"
  text-tertiary: "#6b5c4d"
  text-tertiary-dark: "#a99a88"
  border-subtle: "#e3d7c6"
  border-subtle-dark: "#42382e"
  border-control: "#9a8571"
  border-control-dark: "#847363"
  accent: "#944831"
  accent-dark: "#e2a78d"
  accent-hover: "#783a27"
  accent-hover-dark: "#ecc0ad"
  on-accent: "#ffffff"
  on-accent-dark: "#281a15"
  status-success: "#28664e"
  status-success-dark: "#81c6a4"
  status-warning: "#75521e"
  status-warning-dark: "#debc80"
  status-error: "#a33549"
  status-error-dark: "#ec9ba6"
  success-bg: "#e7f2eb"
  success-bg-dark: "#203329"
  warning-bg: "#f9efdc"
  warning-bg-dark: "#342b1d"
  error-bg: "#fae9ed"
  error-bg-dark: "#362329"
  code-keyword: "#615291"
  code-keyword-dark: "#baa8de"
  overlay: "#30251e49"
  overlay-dark: "#0f0c0a96"
typography:
  welcome:
    fontFamily: "\"Segoe UI Variable Text\",\"Segoe UI\",\"Microsoft YaHei UI\",\"Microsoft YaHei\",\"PingFang SC\",sans-serif"
    fontSize: "24px"
    fontWeight: 500
    lineHeight: "32px"
    letterSpacing: "-.02em"
  heading:
    fontFamily: "\"Segoe UI Variable Text\",\"Segoe UI\",\"Microsoft YaHei UI\",\"Microsoft YaHei\",\"PingFang SC\",sans-serif"
    fontSize: "20px"
    fontWeight: 600
    lineHeight: "28px"
  title:
    fontFamily: "\"Segoe UI Variable Text\",\"Segoe UI\",\"Microsoft YaHei UI\",\"Microsoft YaHei\",\"PingFang SC\",sans-serif"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: "24px"
  body:
    fontFamily: "\"Segoe UI Variable Text\",\"Segoe UI\",\"Microsoft YaHei UI\",\"Microsoft YaHei\",\"PingFang SC\",sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "24px"
  control:
    fontFamily: "\"Segoe UI Variable Text\",\"Segoe UI\",\"Microsoft YaHei UI\",\"Microsoft YaHei\",\"PingFang SC\",sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: "20px"
  navigation-label:
    fontFamily: "\"Segoe UI Variable Text\",\"Segoe UI\",\"Microsoft YaHei UI\",\"Microsoft YaHei\",\"PingFang SC\",sans-serif"
    fontSize: "14px"
    fontWeight: 500
    lineHeight: "24px"
    letterSpacing: "0.035em"
  control-medium:
    fontFamily: "\"Segoe UI Variable Text\",\"Segoe UI\",\"Microsoft YaHei UI\",\"Microsoft YaHei\",\"PingFang SC\",sans-serif"
    fontSize: "13px"
    fontWeight: 500
    lineHeight: "20px"
  caption:
    fontFamily: "\"Segoe UI Variable Text\",\"Segoe UI\",\"Microsoft YaHei UI\",\"Microsoft YaHei\",\"PingFang SC\",sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: "18px"
  mono-source:
    fontFamily: "JetBrains Mono, Consolas, Microsoft YaHei UI, Microsoft YaHei, monospace"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "22px"
  mono-fallback:
    fontFamily: "Consolas,\"JetBrains Mono\",\"Microsoft YaHei\",monospace"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: "22px"
  mono-data:
    fontFamily: "Consolas,\"JetBrains Mono\",\"Microsoft YaHei\",monospace"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: "20px"
rounded:
  radius-small: "4px"
  radius-control: "8px"
  radius-panel: "12px"
  radius-composer: "20px"
  radius-workspace: "20px"
  radius-round: "50%"
spacing:
  space-1: "4px"
  space-2: "8px"
  space-3: "12px"
  space-4: "16px"
  space-6: "24px"
  space-8: "32px"
  space-12: "48px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.on-accent}"
    rounded: "{rounded.radius-round}"
    width: "36px"
    height: "36px"
  button-primary-hover:
    backgroundColor: "{colors.accent-hover}"
    textColor: "{colors.on-accent}"
  button-primary-disabled:
    backgroundColor: "{colors.surface-hover}"
    textColor: "{colors.text-tertiary}"
  button-secondary:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-control}"
    typography: "{typography.control-medium}"
    padding: "8px 12px"
  button-secondary-hover:
    backgroundColor: "{colors.surface-hover}"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.text-secondary}"
    rounded: "{rounded.radius-small}"
    typography: "{typography.caption}"
    padding: "4px 8px"
  button-ghost-hover:
    backgroundColor: "{colors.surface-hover}"
    textColor: "{colors.text-primary}"
  button-stop:
    backgroundColor: "{colors.error-bg}"
    textColor: "{colors.status-error}"
    rounded: "{rounded.radius-control}"
    typography: "{typography.control-medium}"
    padding: "8px 12px"
  composer:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-composer}"
    typography: "{typography.body}"
    padding: "{spacing.space-4}"
  navigation:
    backgroundColor: "transparent"
    textColor: "{colors.text-secondary}"
    rounded: "{rounded.radius-control}"
    typography: "{typography.navigation-label}"
    padding: "6px 10px"
    height: "40px"
  navigation-active:
    backgroundColor: "{colors.surface-selected}"
    textColor: "{colors.text-primary}"
  navigation-hover:
    backgroundColor: "{colors.surface-hover}"
    textColor: "{colors.text-primary}"
  navigation-pressed:
    backgroundColor: "{colors.surface-pressed}"
  tool-status:
    backgroundColor: "{colors.success-bg}"
    textColor: "{colors.status-success}"
    rounded: "{rounded.radius-small}"
    padding: "2px 8px"
  tool-status-running:
    backgroundColor: "{colors.surface-selected}"
    textColor: "{colors.accent}"
  tool-status-error:
    backgroundColor: "{colors.surface-selected}"
    textColor: "{colors.text-primary}"
  tool-card:
    backgroundColor: "{colors.surface-panel}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-control}"
    typography: "{typography.control}"
  approval-card:
    backgroundColor: "{colors.warning-bg}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-panel}"
    padding: "{spacing.space-4}"
  user-message:
    backgroundColor: "{colors.surface-user}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-panel}"
    typography: "{typography.body}"
    padding: "12px 16px"
  choice-menu:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-panel}"
    padding: "{spacing.space-2}"
    width: "300px"
  choice-row:
    backgroundColor: "transparent"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-control}"
    typography: "{typography.control}"
    padding: "{spacing.space-2}"
  choice-row-selected:
    backgroundColor: "{colors.surface-selected}"
  usage-popover:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-panel}"
    typography: "{typography.control}"
    padding: "{spacing.space-4}"
    width: "320px"
  recent-session:
    backgroundColor: "transparent"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-control}"
    typography: "{typography.control}"
    padding: "6px 12px"
    height: "34px"
  workspace:
    backgroundColor: "{colors.surface-canvas}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-workspace}"
  chat-error:
    backgroundColor: "transparent"
    textColor: "{colors.text-secondary}"
    typography: "{typography.body}"
    padding: "0"
  workspace-menu:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.radius-panel}"
    typography: "{typography.control}"
    padding: "{spacing.space-4}"
    width: "320px"
---

# Design System: MO-Harness

## Overview

**Creative North Star: "Compact Developer Workspace"**

窄侧栏稳定承载导航与最近会话，圆角主区承载当前操作。浅色用暖纸，深色用暖墨，陶土承载当前操作和焦点。侧栏图标使用与村庄地物相近的线描，文件、扩展、任务、设置和菜单共享平面底色与轻分隔。

界面保持清晰、克制、合理密度。中文工程内容、源码与真实状态是主体；图标已能明确表达的操作不再附加重复解释，风险与统计含义仍保留文字。系统字体承担实用层级，不借装饰、虚构用量或云端身份制造产品能力。

**Key Characteristics:**

- 默认展开的纵向窄侧栏、单行最近会话和固定的一行本地入口／用量。
- 侧栏切换会话、文件和扩展页面，本地设置使用居中小浮窗。
- 主导航使用14px／500文字、0.035em字距和21px线描图标；主入口当前项以细陶土标记突出，普通会话单行，空态标题使用24px。
- 模型选择位于聊天顶部，阅读与 Composer 共享 760px 上限。
- 首条消息从阅读区顶部开始；助手无重复身份标识，聊天错误以中性状态和折叠详情呈现。
- 圆角主区与输入保持平面层次；柔和阴影只用于轻菜单、提示与窄屏文件目录。

规范从 [实际页面](frontend/index.html) 提取；工作区依据见 [compact direction](.impeccable/review/compact-workspace-20261031/direction.md)，聊天呈现采用用户后续选择的 [A direction](.impeccable/review/chat-render-a-20261031/direction.md)。用户已授权更新现有设计系统。frontmatter 是基础令牌的规范层；无后缀为浅色，`-dark` 为深色同角色值。旧 `pane`、`cyan` 等仅为源码兼容别名。

当前展示源 SHA256：`E5A3289F7EE0AA04DC621B7B51A95EAF5B4FA05330DCCC9BDE050E5A13D9256C`。连续工具跨审批合并修复见 `.impeccable/review/tool-batch-approval-20261101/evidence.md`；消息定位及其8px版本证据见 `.impeccable/review/message-index-scrollbar-20261101/evidence.md`，思考开合生命周期见 `.impeccable/review/thinking-lifecycle-20261101/evidence.md`；工具摘要与折叠侧栏见 `.impeccable/review/tool-summary-rail-20261101/evidence.md`；回复操作悬停行为见 `.impeccable/review/reply-hover-20261101/evidence.md`；思考与工具状态见 `.impeccable/review/tool-state-icons-20261101/evidence.md`；子面板与统一审批入口见 `.impeccable/review/child-panel-approval-20261101/evidence.md`；品牌布局及会话动画见 `.impeccable/review/brand-rail-motion-20261101/evidence.md`；审批及过程密度见 `.impeccable/review/approval-dock-20261101/evidence.md`；侧栏字形见 `.impeccable/review/sidebar-type-20261101/evidence.md`；中央品牌图见 `.impeccable/review/welcome-logo-20261101/evidence.md`；此前自动更新逻辑见 `.impeccable/review/frontend-reload-20261031/evidence.md`。工作区既有执行记录与截图见 [compact evidence](.impeccable/review/compact-workspace-20261031/evidence.md)；聊天 A 记录归 `.impeccable/review/chat-render-a-20261031/`，后续导航重复点击修复见 `.impeccable/review/navigation-toggle-20261031/evidence.md`；工作区浮窗居中和详情隐藏见 `.impeccable/review/centered-workspace-20261031/evidence.md`；首问创建及命名见 `.impeccable/review/lazy-session-20261031/evidence.md`。各轮 evidence 与 finish-review 仅覆盖对应源码和范围，不转记旧轮通过结论。本文件不固定运行通过数量或最终 disposition。聊天 A 以获批图作参考，未启动整图像素门禁。工作区 seed 为 none；Operate 界面按 Impeccable `reference/new-work.md:55` 采用 code-led，误启动的单图 SPEC 未完成记录已完整归档。两张获批图仍是分区视觉标准，不宣称机械整图像素验收通过。

## Colors

暖纸浅色与暖墨深色承担面积，陶土色承载交互。两种主题按角色成对替换。

### Primary

- **陶土 / 浅陶土**（`accent`）：发送、确认、焦点、链接与当前选项标记。
- **深陶土 / 亮陶土**（`accent-hover`）：主要动作悬停；`on-accent` 保证按钮图标与文字可读。

### Neutral

- **侧栏底 / 阅读底 / 内嵌面 / 抬升面**（`surface-rail`、`surface-canvas`、`surface-panel`、`surface-raised`）：分别用于导航、主区、工具与代码块、输入和轻浮层。
- **悬停 / 选中 / 按下**（`surface-hover`、`surface-selected`、`surface-pressed`）对应交互状态；用户消息另用 `surface-user`。
- **正文 / 辅助 / 次级文字**及**轻分隔 / 控件边界**组织密度。局部 `overlay` 只用于窄屏文件目录。

### Status and source semantics

源码差异及非聊天区域继续使用既有成功、警告、错误色；源码关键字和区段头使用 `code-keyword`，不是第二品牌色。聊天失败、结束提示和失败设置回执使用中性文字与透明底；工具成功、运行中、失败均以中性文字表示，失败保留“执行失败”；审批采用中性直接操作行。非聊天状态色不变。

**The Semantic Pair Rule.** 状态色必须与文字或明确的状态标记同时出现；成功、待确认和失败不只靠颜色区分。

sidecar 八阶 `tonalRamp` 是从规范色推导的面板预览色带，不是新增业务令牌；半透明遮罩色带表示基础色相，不模拟叠加效果。

### 观星台与村庄令牌

浅色使用暖纸、墨线与陶土强调，深色使用夜空和暖星光。两种主题共享地形、笔触和几何。画布直接读取 [base.css](frontend/assets/styles/base.css) 的 `--world-*`，以 `data-theme` 切换并重绘。

| 令牌 | 用途 |
| --- | --- |
| `sky-top`、`sky-bottom`、`sky-haze`、`canvas-text` | 画布天空、地平线过渡、叠层标题 |
| `star`、`star-*`、`constellation`、`trajectory-*` | 未知星、任务结果、运行状态、星座连线及轨迹 |
| `ground-1` 至 `ground-4` 及其 `-base`、`-edge` | 远坡至前景四层地形 |
| `ink-*`、`wood-*`、`clay-*`、`leaf-*`、`lantern-*` | 村庄笔触、地物材料和灯光 |
| `pen-width`、`pen-jitter` | Canvas 与 SVG 共用线宽和笔触变动幅度 |
| `scene-*` | 文件页可选的 3D 运行视图的材质、灯光和背景 |

装饰渐变、玻璃与发光仅限**观星台画布和小型插画**。文件页 3D 运行视图使用平面背景及数据材质，侧栏、聊天、文件、扩展和任务壳层继续使用实色表面及轻分隔。真实运行、题目结论、首轮读数和示例须有文字标记。

## Typography

**Body Font:** Segoe UI Variable Text → Segoe UI → Microsoft YaHei UI → Microsoft YaHei → PingFang SC → sans-serif。

**Label/Mono Font:** 普通代码与文本回退为 Consolas → JetBrains Mono → Microsoft YaHei → monospace；Monaco 独立使用 JetBrains Mono → Consolas → Microsoft YaHei UI → Microsoft YaHei → monospace。沿用现有本地字体声明，不增加字体依赖。

### Hierarchy

| 角色 | 实际用途 |
| --- | --- |
| `welcome` | 空态“从一个想法开始”，窄屏改用 heading 尺寸。 |
| `heading` | 主页面与 Markdown 一级标题。 |
| `title` | 分组、用量、结果及 Markdown 二／三级标题。 |
| `body` | 对话、输入与主导航；窄屏输入单独增至 16px。 |
| `control` / `control-medium` | 单行会话、菜单、工具摘要与选择器。 |
| `caption` | 最近会话标题、状态、辅助说明与计数。 |
| `mono-source` | Monaco 只读源码。 |
| `mono-fallback` | 文本源码回退、正文代码与命令输出。 |
| `mono-data` | 工具原始参数／结果及错误原文。 |

正文段落下距使用 space-4，标题前后距使用 space-6 / space-2；首项不增加额外顶部空白，列表项使用 space-1。用量与计数采用等宽数字，路径和原始数据允许换行或独立滚动。

**The Reading Hierarchy Rule.** 以已实现的字阶组织阅读与操作；普通最近会话不再叠放模型副标题，风险说明仍使用清楚的文字。

Monaco 为 14px / 22px，文本回退为 13px / 22px；此差异仅记录现状，不推广为新增阅读面的规则。

## Layout

主壳使用 `100dvh` 两列布局。桌面侧栏宽（200px），折叠（64px）；主区四角圆角（20px），顶部、右侧、底部外距（8px），左侧接侧栏网格。侧栏由品牌、纵向主要入口、最近会话、固定footer组成；组间8px。最近会话标题为固定的折叠按钮，数量源于实际列表；列表单独滚动和折叠，本地偏好独立于整栏展开状态。鼠标展开220ms、收起160ms，使用透明度和6px上收位移，箭头200ms旋转；连续点击从当前画面反向接续，不跳回动画起点。逻辑和可访问状态立即更新，退场列表不可交互，焦点回到开关；键盘与减少动画偏好即时切换，保存阅读位置。

主导航行最小（40px）、图标（20px）、文字14px／500，与品牌共用正文UI字体和24px行高；导航标签统一0.05em（0.7px）字距，行间4px。新建默认使用较浅的中性surface-hover底色，悬停使用surface-selected，按下使用surface-pressed。2026-11-01用户要求侧栏字体与其他区域统一，此条替代此前15px／600及新建单独0.12em字距的规则，证据见 `.impeccable/review/sidebar-type-20261101/evidence.md`。折叠整栏沿用紧凑图标行；列表与底部入口以细分隔建立分组。收起双箭头朝右、展开朝左。文件／扩展首次点击打开，再次点击当前入口返回对话；不同入口直接切页。切换保留草稿、消息、文件阅读位置和功能页标签。普通会话最小（34px）、单行省略，执行中与待确认保留文字；整栏展开且无待确认时隐藏重复“会话”导航。

会话顶栏高 48px。中央的「对话／任务」共用一个输入框，用同名原生单选按钮表达互斥选择，Tab 进入选中项，左右方向键切换，焦点环与选中态分别显示。[GitHub Copilot Dashboard](https://docs.github.com/en/copilot/how-tos/use-copilot-agents/cloud-agent/use-cloud-agent-on-github) · [W3C 单选组键盘规范](https://www.w3.org/WAI/ARIA/apg/patterns/radio/)

对话模式在顶栏左侧显示模型选择。对话与Composer共用（760px）上限，横向留白默认（24px）。任务内消息间距使用space-1（4px）；首条消息从阅读区顶部按时间顺序排布。Composer保持底部，长对话沿用日志区滚动与原有跟随行为。连接或会话快照未就绪时，在输入区显示对应状态并保留草稿。用户消息最大（88%）；助手不显示重复MO标识或左侧身份缩进，正文、工具、推理和错误共用阅读轴。空态标题与输入成组置于主区中部偏上。

文件、扩展和任务使用既有 DOM 切换，导航保留侧栏。Agent／MCP／接入说明继续使用扩展页内标签。本地入口和用量位于同一 footer 行；本地设置采用居中小浮窗，不切换主页面。扩展页面外宽上限为 888px。任务工作区见[后台任务](#后台任务)。

文件页保留目录、多标签、只读 Monaco、文本回退、差异与结果。目录默认（236px）、树行（32px）、缩进 space-4；页头提供「文件／结果」入口，标签可横向滚动，状态区保留当前文件的完整路径，更多菜单承载阅读选项。

### Responsive behavior

- 视口不超过（1100px）：主区留白缩至（16px），文件目录缩至（212px）。
- 主区容器不超过（600px）：输入操作保持单行；助手、工具、推理沿用全宽阅读轴，不增加身份缩进。
- 视口不超过（720px）：固定（56px）图标栏；展开时临时覆盖主区，宽度最多（224px）。选择工作区或会话、点击遮罩、按 Esc 均可收起。窄窗开合不写入桌面侧栏偏好。主区外距为上方0、右侧和底部4px，圆角（16px）。
- 同一窄屏断点：留白（12px），普通导航／会话与主要触屏控件目标（44px），用户消息上限（94%），空态标题（20px / 28px），输入字号（16px）。文件目录默认隐藏，按需以局部目录和遮罩打开，宽度 `min(272px,95%)`。
- 高度不超过（640px）：收紧外边距；最近会话和页面继续各自滚动，输入底部照顾安全区域。
- 原生外壳显示（36px）标题栏及（44×36px）窗口按钮；浏览器不显示不可用窗口动作。

页面往返保留当前草稿、阅读位置和文件标签；会话切换遵循既有清理语义。关闭有执行、待确认操作或未发送草稿的会话时先确认，再提交关闭。侧栏与主题的本地 UI 偏好不等于新增会话持久化。

### Motion

按2026-11-09要求，现有详情、浮层、面板均具有双向过渡，快速反向开合从当前画面接续。命令／参数／思考／计划／诊断等原生details共用220ms高度与160ms透明度过渡；轻浮层200ms入场、130～160ms退场，位移不超过6px，保留display及overlay退场。子面板260ms网格调宽并淡入淡出，直接拖动时关闭网格过渡以保持跟手；较窄桌面仍保留主输入与审批。页面交接、审批停靠、斜杠补全、提示及窄窗目录抽屉都有退场，关闭状态立即不可交互并正确恢复焦点；目录异步返回按实测高度展开，旧退场回调不能删除重开的列表。原生标题栏的关闭／最小化在原桥接调用前提供120ms页面淡出，失败／恢复后清理透明度和inert；不改变OS窗口协议。颜色／边界反馈140ms、侧栏宽度200ms、空态输入FLIP 300ms保留。位移采用 `cubic-bezier(.16,1,.3,1)`；减少动画时包括 `::details-content` 在内关闭空间过渡，保留可见最终状态。当前精确值以index.html为准；验证与原生平台边界见 `docs/evidence/2026-11-09-web-surface-motion.md`。

### 流式回复与滚动

2026-11-09，针对持续输出期间滚不到后续内容的反馈，长代码块纵向随回复自然展开，取消480px内部纵向滚动上限，保留横向滚动，由主／子聊天各自的日志承接上下滚动。Markdown先在DocumentFragment中完整组装再一次替换；文字增量渲染前记录当前滚动位置，原本接近底部才跟随新增内容，手动阅读上文时保留位置。此处不改变Markdown语法、消息内容或服务端流式事件。定向复现及验证见 `docs/evidence/2026-11-09-web-stream-scroll.md`。

## Elevation & Depth

工作台通过底色与细分隔建立深度。输入为实体抬升面，聚焦使用强调色边界及（1px）同色轮廓，不投影。全局键盘焦点为（2px）强调色轮廓、偏移（2px）；文件标签及部分窗口控件向内偏移。

### Shadow Vocabulary

轻菜单、用量、Tooltip 与窄屏文件目录使用统一 `floating-shadow`，准确原值见 sidecar；主导航页面不使用遮罩或焦点锁定。

**The Flat Workspace Rule.** 主工作区、侧栏和输入容器不使用卡片投影；只有脱离文档流的辅助浮层使用统一柔和阴影。

## Shapes

小状态与轻操作使用 radius-small，导航／按钮／工具块使用 radius-control，用户消息／审批／浮层使用 radius-panel，输入与主区使用各自的20px圆角令牌；发送使用圆形。窄屏主区使用16px圆角。边线通常（1px），不添加彩色粗侧边或装饰轮廓。用量圆环和差异符号辅助真实含义，不给普通会话添加装饰圆点。

## Components

### Buttons

发送为陶土色圆形主动作，桌面（36px），按下轻移（1px），禁用取消位移并采用中性底色。审批主操作为中性反色、次操作为细描边、拒绝为透明轻操作，复制等轻操作使用透明底，停止保留错误语义和文字。普通图标控件（32px）、轻操作最小（28px），窄屏主要动作（44px）。图标操作保留可访问名称与必要提示。

### Inputs / Fields

Composer 使用抬升面、轻边界和 composer 圆角，内距 space-4、内部间距 space-2；textarea 最小（40px）、最大（180px），内容自动增长。桌面完整输入容器初始约（118px）；窄屏内距 space-3，textarea 最小（48px）。对话模式下，命令、权限、停止和发送留在底行；模型仅位于聊天顶部，原隐藏 select 保留兼容契约。

### Navigation

纵向入口为轻量铅笔新建、文件、扩展。选中、悬停、按下分别采用语义底色；最近会话为单行轻选中面。折叠时隐藏文本和列表，保留图标、Tooltip 与可访问名称。会话更多按钮在悬停／聚焦时出现，触屏常显。最近会话标题不参与列表滚动。

最近会话按创建顺序最新在上；前端复制服务端列表后倒序，不原地改写事件数据。Alt+数字、方向键与行操作按显示顺序映射；切换历史会话不改变创建顺序。工具／审批按用户选择采用无框工具行与 A 直接操作审批，见 `.impeccable/review/tool-approval-directions-20261031/direction.md`。

新建按钮先进入空白草稿，不产生侧栏条目；对话模式下，首条非空提交确认创建后才出现会话，以问题压缩空白后的前18个Unicode字符加必要省略号命名。完整问题保持原文发送，后续消息不改标题。创建中保持输入可见并暂时禁用发送、编辑、模型／模式／命令选择；失败解除等待并保留问题。页内切换历史会话可恢复各自未发送输入，不把后台新建确认强行切回正在浏览的会话；不宣称刷新后的草稿持久化。

聊天响应等待使用与助手正文对齐的一行状态：14px中性旋转指示、8px间距、13px／24px次要文字，无外框或底色。提交立即“正在发送…”，收到TurnStarted后“等待响应”，停止请求后“正在停止…”。首个非空正文／推理、工具或审批内容替换等待行；命令回执、错误、结束和断线解除等待。状态按会话隔离，重连按busy快照恢复；不写入历史或假装有模型内容。role=status礼貌播报，减少动态时停用旋转；执行中阻止重复发送，保留下一条可编辑草稿。实际页面检查见 `.impeccable/review/response-status-20261031/evidence.md`。

### Cards / Containers

工具收起为28px无框单行：16px线性图标、动作状态、命令或参数简写与展开箭头。展开才显示12px圆角中性区域，完整输入、原始输出与错误分别滚动；Shell的其他参数仍可展开。失败明确显示“执行失败”，无彩色徽标。按2026-11-01最新反馈，主／子审批统一固定在主输入框上方；显示中性盾牌、“需要确认”和允许一次／本会话允许／拒绝，子请求在标题附带真实Agent名称。关闭或切换子面板不隐藏或切换队首审批。按钮32px，快捷键留在title和aria-keyshortcuts；不重复命令、参数或请求原因。完整操作仍在原工具详情，修改保留“查看修改”，计划保留折叠查看与批准／拒绝，不提供always。原yes／always／no授权语义、队列、取消与会话状态保持。用户消息为右侧轻背景块；助手正文无外框、无重复MO标识，与工具和推理左边缘对齐。

### Chat feedback

聊天错误默认只显示中性图标、简短状态和“查看详情”；诊断说明、完整原始错误以及紧随错误的结束事件置于默认折叠的 details。详情入口支持键盘，展开内容允许换行与独立滚动；不删去错误信息，也不在默认视图重复宣告失败。其他聊天失败／结束提示和失败设置回执使用中性色。源码差异、停止按钮及非聊天区域的既有状态配色保持；审批已按后续批准改为中性操作行。

### Menus and local workspace

模型按配置顺序平铺，不分类、搜索或重复模型标题。菜单点击打开、再次点击关闭，外部点击与 Esc 关闭；长菜单受触发器上下空间约束，所在区域滚动时跟随触发器。普通权限选项去除重复解释，自动编辑与跳过确认继续保留风险说明。

本地工作区浮窗宽（320px），在整个应用视口居中，窗口缩放后重新居中，四周至少保留（12px）。显示实际工作区名称、太阳／月亮主题图标、模型设置齿轮和关闭图标，齿轮位于主题与关闭之间；会话名称、轮次和详情暂时隐藏，保留原节点与数据绑定。图标操作保留可访问名称与必要提示；支持入口再次点击、关闭按钮、Esc和外部点击关闭，不切换主页面或清空草稿。该入口不代表云端账户、登录或订阅。

模型设置使用原生模态对话框，桌面左右分列，窄窗按模型列表、配置字段顺序阅读，标题和关闭操作保持可见。列表按顶部模型下拉框的同源顺序排列，编辑选中态与“使用中”标识分别表达。表单包含模型名、Base URL、API Key 和图片输入。底部区分“保存配置”与“保存并使用”，前者不切换会话模型或默认模型；切换编辑项有未保存修改时先确认，取消切换保留输入。API Key 默认不回显，只显示配置状态，留空保留，眼睛按钮只显示本次新输入。保存中禁用表单操作，执行中禁用“保存并使用”，仍可单独保存配置；旧服务缺少当前使用模型回执时禁用编辑并提示首次重启。Tab在首尾可操作元素间循环，Esc取消，关闭时清空密钥输入并将焦点返回本地工作区入口。

### Usage and file reading

用量圆环不常显数字，以统一1M（1,000,000 Token）上下文窗口为容量基准，悬停／聚焦提示及详情显示真实消耗；（320px）详情按最近调用／会话累计对齐输入、缓存子项和输出，未知值保持未知，不重复累加缓存。文件阅读保留目录、多标签、只读源码、差异、结果、空态及失败原因。

### 后台任务

新建和详情共用 `--task-width`。新建把目标置于上方，输入下方展示工作目录、模型及折叠的高级设置。详情使用吸顶状态头与一个可用主操作，审批置于结果之前，侧栏展示用量、文件检查点与子任务，窄窗口按主栏、侧栏顺序阅读。状态来自任务快照，结果复用对话 Markdown 渲染。执行过程以相对时间定位，同一执行尝试的领取记录及同一工具调用按持久身份聚合。诊断、历史和更多操作保持键盘可达，状态星点沿用语义令牌和减少动画偏好。

首次快照到达前显示加载状态。长结果和执行过程各自滚动，短内容按需占用高度，结果空态随任务状态变化。

### 观星台、航行日志与村庄插画

评测的透明标题层与星图共用工作区圆角。右上角保留工作台菜单，中央留给天空和村庄。星图默认读取所选数据源的最新运行，从航行日志查看某次运行时同步定位。点地面进入村庄，点天空返回星图。键盘焦点在画布时，按回车切换视角。「新建测试」和「航行日志」打开铺满评测工作区的内容页，新建表单位于运行记录上方，顶部可返回观星台。评测和会话使用同一份模型候选及顺序。村庄地物的提示显示指标名和当前值，任务菜单提供详细数据的文字入口。日志和对话框关闭后将焦点交回对应控制。

运行详情先展示状态、评分、整轮耗时、费用、已结算 Token 和答卷。执行记录、指标明细和原始报告按需展开。多列数据可在所属表格区域内横向滚动，答卷使用无描边的独立滚动区域。

评测空态为树苗，文件空态为路牌，扩展空态为在建小屋，聊天空态为村口提灯人。提灯状态来自当前会话的真实运行、审批及失败回执；流式正文旁的提灯只跟随实际正文增量，进入工具、审批或结束时收起。回复操作里的「返回本轮提问」走消息星图的同一定位路径。共享帧调度器随页面隐藏暂停，减少动画偏好下保留静态轮廓、状态和即时切换。

## Do's and Don'ts

### Do:

- **Do** 使用200px纵向侧栏、可独立折叠和滚动的会话列表与固定的一行本地入口／用量。
- **Do** 复用明暗语义色与状态，保留悬停、选中、按下、禁用和键盘焦点。
- **Do** 将模型选择放在聊天顶部，阅读与输入共享760px上限。
- **Do** 从顶部排布消息，让助手、工具、推理和错误对齐；以中性简短状态和可展开完整详情呈现聊天失败。
- **Do** 以图标承担明确的操作表达，同时保留可访问名称、权限风险和统计含义。
- **Do** 保留完整文件工作区及可展开的工具原始参数、结果和错误。
- **Do** 尊重减少动画偏好，区分展示样例与真实服务验证。

### Don't:

- **Don't** 恢复横排侧栏工具区、双行普通会话、普通会话装饰圆点或整页本地设置。
- **Don't** 在输入框重复模型选择，或在聊天顶部堆叠权限、用量与运行状态条。
- **Don't** 用底部自动外距、重复助手标识或彩色错误大块增加聊天负担，不要将中性聊天／审批规则扩展到源码差异和非聊天状态。
- **Don't** 在工作台壳层使用装饰渐变、玻璃和发光，或在任意区域使用无意义卡片及重复菜单解释。
- **Don't** 虚构云账户、附件上传、统计能力或跨重启会话持久化。
- **Don't** 把设计文档、截图或模型调用为零的 UI 检查表述为业务验收或双图机械像素门禁通过。

结果元信息的既有 `kicker` 类名与少量文字关闭／更多符号继续作为现有页面细节。Monaco 与文本回退的字号见上文。

### 子智能体聊天 C（2026-10-31）

用户选择第三版，并要求与主聊天完全同构。主对话采用18px线性图标＋Agent名称＋中性状态入口，关联Task节点保留数据但隐藏重复摘要；点击名字打开右侧，重复点击、关闭或Esc返回。按2026-11-09反馈，宽窗主／子区域初始为35:65，中间12px分隔条可左右拖动，也支持方向键、Home／End及双击恢复默认；主区域至少300px，子区域网格列至少340px。比例只保留在当前页面，关闭再打开沿用；释放、取消、关闭或切换窄布局时清理拖拽。工作区不超过850px时隐藏分隔条，上方显示子过程、下方保留原主输入和审批，返回恢复主聊天阅读，不新增子追问。侧栏继续常驻。

子面板使用20px圆角、1px轻边框，顶部／右侧／底部8px外距。顶部48px单行显示真实Agent（14px／500）与模型（12px次色），没有标题栏分隔线或重复机器人图标；与日志共用24px左右对齐。鼠标打开或审批自动打开不抢焦点，键盘打开才将焦点交给返回按钮并保留可见焦点提示。主模型派发的prompt是第一条用户气泡；正文、ReasoningDelta、工具输入输出、错误和审批复用主聊天函数与样式，各有独立滚动、流式节点和工具映射。所有审批操作统一位于主输入上方，关闭子面板仍可处理。不使用活动分类、时间线或虚构思考。当前子会话为执行过程查看，不新增追问输入框。最新证据见 `.impeccable/review/child-panel-approval-20261101/evidence.md`。

思考过程文字右侧使用14px细线箭头；展开旋转90度，主子会话一致。按2026-11-01最新反馈，每个任务开头的唯一入口在生成时默认展开，后续真实推理继续追加其中；生成中手动收起后不被后续增量强制展开。整轮结束时自动收起，正文开始或中间工具结束不提前收起；结束后仍可手动展开，重复收尾不覆盖手动选择。已结束历史默认收起，执行中快照默认展开，子会话独立遵守相同规则，保留键盘操作与流式跟随。减少动画模式取消旋转过渡。

真实过程通过每次调用唯一run_id隔离；State恢复本次服务运行中的过程，审批仍按原请求ID与yes/always/no处理。过程不混入父模型消息、不重复累计用量。截图、范围与边界见 `.impeccable/review/subagent-chat-20261031/evidence.md`。

### 任务过程、复制与总用时

用户选择第一版无框单行，保留无数量、无缩进、双层展开。两段正文之间连续普通工具达到2次时合为默认折叠摘要；单次保持原单行。审批已停靠主输入框，弹出、批准及队列刷新不切断连续工具组；正文、新任务、诊断和子任务入口仍保持各自边界。按2026-11-01最新反馈，无编辑分组固定“运行了命令”及圆角终端图标，编辑与命令混合固定“编辑了文件运行了命令”及铅笔图标，纯编辑为“编辑了文件”。Read／Grep／Glob／Bash使用同一终端路径，Edit／Write／MultiEdit使用同一铅笔路径；内层恢复对应图标，与外层左边缘对齐，执行／完成／失败均不替换图标。Shell不通过命令字符串猜测是否改文件，具体动作及完整输入输出继续保留在各条工具详情中。

按最新反馈，工具分组最外层只显示动作摘要，去掉执行中／失败／停止／断线等后缀。按2026-11-09反馈，执行时用600字重和更明显的1.35秒扫光提示，保留aria-busy；分组外层及展开后仍在运行的内层命令均扫光，已完成行保持静态，主子会话共用。减少动画时静态呈现。完成后撤下run／aria-busy；取消、结束但未返回结果或断线时停止动态状态。具体执行状态、失败及完整错误继续显示在各条工具记录中，单次工具的状态仍保留，不伪造成功结果。真实迟到结果会替换未知状态。不将审批、诊断或子任务名字入口折入组内。旧展示证据见 `.impeccable/review/tool-summary-rail-20261101/evidence.md`；11月9日范围与验证见 ADR-0008 对应补充。

总用时只在任务结束后显示一次，放在真正位于任务末尾的最终回复下方28px操作行中，与16px复制图标并排、12px文字。按最新反馈，该操作行默认透明，悬停整条回复或键盘聚焦时显示；复制反馈短暂显示后恢复。保留行高以避免悬停造成正文跳动。如果正文之后还有工具或结束提示，则在任务最后显示独立总用时，不能挂回前面的正文。后续又出现正文／推理／工具时撤下旧结束行，等再次结束；历史恢复共用规则。中间正文的复制按钮在段落右侧按需显示，不为每段保留计时空行。复制该段原始Markdown，排除思考、工具、计时和按钮；代码块右上角使用16px线性复制图标及28px按钮，成功后显示勾选，2.2秒后恢复；悬浮提示和可访问名称保留中文，剪贴板失败时仍选中代码供手动复制。

任务内思考／回复／工具之间的块间距为4px；思考入口24px，工具与分组摘要28px。用户问题前后单独保留12px／8px，第一条问题没有额外顶部空隙。输入区有审批时上方留8px，审批条与输入框相距8px。最新几何、审批与计时验证见 `.impeccable/review/approval-dock-20261101/evidence.md`。

计时继续使用服务端整轮记录，覆盖开始处理至最终回复结束及工具／审批等待；取消和错误明确标记。无正文但有时钟的结束任务可显示独立总用时。未知旧历史与断线时不伪造时间，不新增后端字段。主子会话共用渲染，任务之间时钟独立，State按用户正文边界恢复，工具结果不产生新任务。用户明确本轮按桌面端完成，不要求新增手机版适配。最新证据见 `.impeccable/review/task-flow-sidebar-20261031/evidence.md`；旧回复操作证据作为历史保留。

### 多轮对话与输入区间隔

聊天非空时，固定Composer上方保留space-8（32px），窗口宽度不超过720px时保留space-6（24px）。空隙属于固定输入区，不在可滚走的消息内容里；消息滚动到底时叠加原日志内边距，桌面最后一项距输入边缘为56px，窄窗40px。空白欢迎页不新增该间隔。实际截图与几何检查见 `.impeccable/review/composer-clearance-20261031/evidence.md`。

### MO 应用图标

使用用户确认的 MO 线条标记与暖灰圆角方底；沿用已有 SVG 路径，底色 #eeede9、线条 #292723，透明外角，无阴影与渐变。图标在明暗主题中保持相同品牌颜色。侧栏顶部品牌32px，桌面标题栏28px；侧栏底部本地工作区采用路牌线描。相邻文字或按钮的可访问名称承担标签，装饰图片使用空alt，不重复朗读。

空会话欢迎区以提灯人插画配「从一个想法开始」，共享原输入区的对齐轴。首条消息后收起欢迎区，执行、审批或失败时在聊天标题边缘保留小提灯与可访问状态。侧栏、浏览器及系统窗口继续使用 MO 应用图标。旧欢迎标记的历史证据见 `.impeccable/review/brand-rail-motion-20261101/evidence.md`。

唯一矢量源为 `frontend/logo.svg`，另导出512px PNG和16/20/24/32/40/48/64/128/256px多图层ICO。Windows窗口图标使用ICO，网页标记与浏览器优先使用SVG；ICO采用32位DIB，规避WinForms缩放读取压缩PNG图层的异常。源码从顶层 `frontend/` 读取图标，wheel 安装后从 `share/mo-harness/frontend/` 读取。证据见 `.impeccable/review/app-icon-20261031/evidence.md`。

### 用户消息定位与对话滚动条

主／子对话使用6px圆角原生滑条、透明轨道并隐藏上下箭头。主对话右侧收录用户提问和已收到失败结果的工具，分别呈星点和红星，相邻点以淡虚线相连。保留28px定位条、240px摘要浮层、28px行高和256px最大高度。当前阅读项放大。点击读取实时位置并对齐，目标工具在折叠组内时先展开该组。键盘支持上下、Home、End及Enter，减少动画偏好下即时定位。空会话或主阅读区隐藏时隐藏定位条，切会话重新生成。子过程使用其原有阅读入口。
