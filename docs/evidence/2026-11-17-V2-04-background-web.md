# V2-04 后台任务页面实际消费验证

- 日期：2026-11-17；目录：D:/My/MO-Harness；Windows，项目 .venv，Playwright Chromium。
- 用户明确授权 AI 直接修改前端。本批新增 static/background.html，修改 static/index.html 的任务页入口、令牌片段接线及后台任务占位项；后端 context／background 路由已由用户落盘，AI 未修改后端、SQL、配置、依赖或 Git。
- HEAD：e1ffc7f31d63d6141acb747b0166fba08ef246f0；本批源码、测试和文档未提交。

## 环境与执行入口

新增测试专用 tests/v2/background_browser_fixture.py，复用既有 prepared 夹具。以新的 `.local/test-tmp/background-web-20261117-a` 启动真实本机 Web 服务，使用实际 create_app、页面及 API；普通工作台使用真实 Session，后台运行实际独立 Supervisor／Worker。Provider 为本机受控 HTTP/SSE，所有配置、转录、数据库和 Write 产物都在本次临时目录，不调用真实远程 Provider 或 MCP。

~~~powershell
& ./.venv/Scripts/python.exe -B -m tests.v2.background_browser_fixture --root D:/My/MO-Harness/.local/test-tmp/background-web-20261117-a
~~~

因普通沙箱此前已拒绝测试目录写入，本次夹具启动经自动审批提升执行权限。服务实际地址为 `http://127.0.0.1:62910`，仅用于本批验证，已停止并退出 0。Browser 插件未提供，使用现有 mcp__playwright 工具，没有安装浏览器或项目依赖。

从真实工作台点击“任务 → 打开后台任务”，新窗口进入 `/background`，令牌由片段接收后从地址栏移除。使用 browser_run_code_unsafe 操作真实 DOM，并结合测试夹具只读任务／运行事实断言结果；没有用前端模拟响应替代真实执行。

## 实际通过的关键链路

1. **提交响应丢失与重试**：Playwright 先让服务端完成真实提交，再故意丢弃 HTTP 响应。页面保留原正文及请求键；刷新没有自动提交。点击“重试原提交”后，同目标仅一个任务，模型请求仍为 0，直到明确点击启动。首次测试驱动使用无 base_url 的相对 API URL 导致 Invalid URL，仅修正驱动读取地址后从原任务继续；没有改业务实现或另建任务。
2. **独立执行、关页重连与审批**：任务 `cbc8bfa25f7d4acfb65abae877d80e43` 明确启动后等待人工审批；允许按钮聚焦后跨两次轮询仍保持焦点。关闭实际后台页、再打开新页，原任务、请求键和审批 ID 保持，模型请求没有因重连增加。明确允许后，Write 保存预期正文，任务 paused，页面展示“独立后台轮次结束”，共两次模型请求。
3. **在途取消及持久恢复**：新建任务 `9e83ffa608004b12b2fdb47845533eb1`，受控模型响应阻塞期间点击“请求取消”，最终 cancelled，finished_at 已保存。一次请求和 4096 Token 保守预留保持。刷新后原任务及取消请求键保持，没有再次启动。
4. **界面与控制台**：浅色完成页 1280×900、深色取消页 900×700 均无横向溢出；待审批截图为 1280×720。后台页最终控制台为 0 errors／0 warnings。故意丢弃提交响应产生的网络失败属于测试注入。工作台原有 `/vendor/design/three.min.js` 404 保留，未扩大修复范围。

## 本批发现及修正

只读轮询不禁用审批按钮，写操作仍串行；避免每次轮询让键盘焦点丢失。真实浏览器已确认跨两轮轮询保持焦点。

完成截图中，顶部虽已显示 paused，下方仍残留“执行器将继续复核当前权限”的过程提示。finish reviewer 定位同一问题后，refresh 在终态或 needs_review 时清空 notice；其他状态及结果保持。原截图保留，没有覆盖失败证据。

仅针对该修正，用同一已完成临时库启动只读观察服务，不启动 Worker、不重复模型请求；临时填入原过程提示后，实际 GET paused／cancelled 任务并确认 notice 清空、正文保持、页面无溢出。观察服务也已停止，退出 0。reviewer 对唯一修复判定 resolved／ship，范围仅限此修复。

## 截图

- [待审批](../../.playwright-mcp/background-approval.png)
- [原完成页，保留过程提示问题](../../.playwright-mcp/background-completed.png)
- [修正后完成页](../../.playwright-mcp/background-completed-final.png)
- [深色取消页](../../.playwright-mcp/background-cancelled-dark-fixed.png)

截图由工具限定写入 `.playwright-mcp`，未提交。测试临时文件保留；夹具及只读观察服务均已关闭，原受控进程和句柄已收尾。

首次只读重拍时，测试驱动恢复原任务身份却保留了另一任务的本地启动日志字段；补拍时按原任务重建只读引用，不补造未知诊断日志位置，并再次确认终态清理。相关前图保留，最终完成页以 `background-completed-final.png` 为准；没有为补拍重新执行模型。

## 边界

本批证明 Windows 本机受控环境中的真实浏览器 → HTTP → 持久事实 → 独立后台执行链，以及上述审批／取消和重连行为。不是远程 Provider、用户外部 Hook／MCP、业务成功验收或跨平台证明。正常轮次仍 paused，不伪装 succeeded；未知副作用仍需人工核对，Bash／Judge／Task 限制保持。既有 API、竞争、强杀及预算证据复用，没有重跑全量检测或无关用例。

设计 Hook 要求同步过期侧车后，documenter 仅更新 `.impeccable/design.json` 中与既有 DESIGN.md 冲突的导航样例／元数据、四处叙述和两项过时动效说明及时间戳；保留其余色带和无关组件，没有改 DESIGN.md、PRODUCT.md 或业务源码。该文档同步不作为业务验证证据，也没有将后台页两列布局推广为全局设计规则。
