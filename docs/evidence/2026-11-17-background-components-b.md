# 后台任务组件第二版

- 日期：2026-11-17；目录：D:/My/MO-Harness；HEAD：e1ffc7f31d63d6141acb747b0166fba08ef246f0；未提交。
- 用户选择第二版“折叠记录与紧凑工具栏”，并明确保留原有颜色风格。采用[选定参考图](2026-11-17-background-components-b-reference.png)。
- 本次业务源码仅修改 `src/mo_harness/interfaces/web/static/background.html`：紧凑操作栏、任务摘要与额度快照、原生可折叠结果／事件／身份区域，新建时显示原输入表单。原暖灰／陶土色、系统字体及深色主题保留。
- 源码片段核对确认 API／持久化、审批、提交／启动／取消处理保持原样；没有修改后端、配置、依赖或 Git。当前工作区其他改动不归入本次样式调整。

## 实际浏览器验证

复用既有 `tests/v2/background_browser_fixture.py`，在新的 `.local/test-tmp/background-components-b-20261117-a` 中运行实际页面、FastAPI API 和独立 Supervisor／Worker。Provider 为本机受控 HTTP/SSE；配置、数据库与 Write 产物位于临时目录。

```powershell
& ./.venv/Scripts/python.exe -B -m tests.v2.background_browser_fixture --root D:/My/MO-Harness/.local/test-tmp/background-components-b-20261117-a
```

实际地址 `http://127.0.0.1:65394`，使用现有 Playwright 工具，未安装依赖。夹具启动经自动审批；结束时通过测试专用 stop 入口关闭，进程退出 0，浏览器已关闭。

1. 新建页输入区可编辑；工具栏外置提交按钮通过 `form="task-form"` 正确关联原表单。
2. 服务端真实提交后注入响应丢失；刷新和重试保留原请求键，仅创建一个任务，明确启动前模型请求为 0。
3. 任务 `d6052ffc1bb549e8b5e2e82e1210fa7e` 明确启动后进入审批，轮询保持允许按钮焦点。允许后实际 Write 保存 `独立进程已保存的正文\n`，页面结果为“独立后台轮次结束”，状态 paused，共两次模型请求。“业务尚未验收”单独展示，未将 paused 改称成功。
4. 结果区域鼠标折叠和键盘 Enter 展开通过。恢复原任务完整本地记录后，页面事件行 27 条，与 API 的 27 条事件一致，保留序号、事件 ID、类型和时间。
5. 新建后恢复输入区；以 2／8192／45 的额度提交，摘要与原提交快照一致。排队任务 `b546ef0b82254b4b986dd2027f2ec542` 取消完成，没有增加模型请求，取消状态不显示“业务尚未验收”。
6. 浅色 1440×950、深色 900×800 均无横向溢出；最终控制台 0 errors／0 warnings。故意中断提交响应的网络失败属于测试注入。最后的帮助字 12px 调整仅重载核对，没有重跑模型。

## 截图与边界

- [浅色最终页](../../.playwright-mcp/background-b-final-light.png)
- [深色最终页](../../.playwright-mcp/background-b-final-dark.png)
- [新建任务](../../.playwright-mcp/background-b-draft.png)
- [折叠事件](../../.playwright-mcp/background-b-collapsed.png)

验证限于本机受控链路，不代表真实远程 Provider／MCP、业务成功或跨平台验收。未运行全量测试或无关检测。组件展示调整没有改变 0110 的阶段成熟度，不新增进度里程碑。

完成审查判定可交付；文档核对确认符合现有 DESIGN.md／PRODUCT.md，无需更新全局设计规则或侧车文件。
