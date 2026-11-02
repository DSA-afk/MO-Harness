# 0044：Web 展示改版已写入，浏览器效果待确认

- 日期：2026-10-30；上一条：[0043](0043-2026-10-30-V1-09-complete.md)。V1-00～09 的历史源码复现完成记录保留；本次是用户另行授权的 Web 展示任务，见 [ADR-0008](../decisions/ADR-0008-web-visual-redesign.md)，V2/V3 未启动。
- 在 `D:/My/MO-Harness` 直接修改 `src/mo_harness/interfaces/web/static/index.html`，参考 AiXLink 对话模块完成蓝灰主题、系统深色适配、对话居中与资源/执行工作区重排；保留原有组件。常用 Markdown、代码复制、工具状态摘要与完整参数/结果展示已写入；交易时钟和图表占位归入次要分组，澄清原版预设计时文案。使用 setup、frontend-design、typeset、hierarchy、polish，设计上下文保存于根目录 `.better-web-ui.md`。
- 静态核对：原有 54 个 DOM ID 保留且无重复，定位引用无缺失，权限模式值和场景/工作区控件值保持；HTML 标签结构、JavaScript Acorn AST 与 PostCSS 语法解析通过。57 个原顶层函数中 52 个 AST 不变，5 个有展示差异（tick、renderMarkdown、toolStarted、toolFinished、loadState），新增 5 个渲染辅助函数；函数外顶层 AST 保持。WebSocket、审批/取消、会话切换、流式状态、工具统计与三维计算未改动。当前 HTML 有已接受的展示差异，不宣称与冻结原版完全一致。
- 未运行测试（继续遵守 ADR-0007）；未启动应用、浏览器、模型或真实服务，未安装依赖、构建或操作 Git。JavaScript/CSS 仅使用本机已有解析器静态读取，未执行目标脚本。Markdown 为常用语法子集，不宣称完整 CommonMark/GFM；浏览器布局、复制与交互、运行集成仍未验证。项目未初始化 Git，原测试及冻结快照保留。
- 唯一下一步：由用户确认浏览器中的新版视觉与阅读体验，再根据具体反馈在本次授权的展示范围继续调整；不自动恢复运行测试或切换 V2。
