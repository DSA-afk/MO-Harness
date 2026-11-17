# 页面启用后台运行与统一 1M 上下文

- 日期：2026-11-17；目录：D:/My/MO-Harness；HEAD：e1ffc7f31d63d6141acb747b0166fba08ef246f0；未提交。
- 用户明确要求页面按钮启用后台运行、上下文统一 1M；经 AGENTS 分工核对后，用户另明确授权本次必要后端／配置修改和定向验证。没有操作用户真实服务、密钥、数据库、依赖或 Git。

## 修改范围及行为

- server 默认装配后台 API，任务库固定为初始 cwd/.local/tasks.db；task-db 仍可覆盖。router 只读探测现有库，GET context 增加 enabled，不隐式建库；鉴权后的 POST enable 空正文才复用原 initialize、库身份核对及升级备份。HTTP 不能提供路径，未启用拒绝其他操作，重复启用不创建会话或任务。
- index 在未启用状态显示“启用后台运行”。点击后使用相同令牌，启用未确认时允许重新检查；恢复仍只读，不自动提交／启动。按钮准备期间阻止页面热重载，准备完成将键盘焦点交给新建任务。CLI 帮助和原错误提示同步，启动器无需新增参数。
- config 定义统一窗口 1,000,000、压缩软阈值 800,000；模型加载后统一覆盖旧 context_window／soft_budget 值，两个仓库模型表移除这些项。ModelSpec／ContextMeter／set_model／后台 Worker 继续消费原字段；框架本地策略不代表远程模型实际支持同等容量。
- Worker 按整窗口保守预留的逻辑不变，默认三次请求总额度调整为 3,000,000；否则旧默认不足以预留一次 1M 请求。用量仍按真实回执结算，缺失用量不退回预留。未改 Worker、数据库迁移或权限／预算保护逻辑。
- V2 测试夹具及相关断言同步 1M；V1 旧测试未修改、未运行。旧后台配置身份不自动迁移，配置变化后仍由原指纹核验拒绝静默换配置或重跑。

## 实际验证

均使用项目 .venv、Windows 及独立新临时目录，经自动审批执行；没有全量测试或无关扫描。

```powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_api.py -q --basetemp=.local/test-tmp/page-enable-api-20261117-a -p no:cacheprovider
```

实际 **5 passed in 5.37s**。新增验证覆盖：默认无 task-db 时只读 context 不建库；无令牌／不可信 Origin 不得启用；未启用不得登记；额外路径字段被拒绝；明确启用及重复启用保持同一上下文且任务／会话仍为零；外来数据库原数据保持且无任务表；两个模型及默认段的旧上下文配置均被统一策略替代。既有两项实际 API 消费用例继续覆盖提交重试、任务隔离、取消及独立执行／人工审批。

```powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_supervisor.py::test_worker_exit_preserves_confirmed_write_and_blocks_replay tests/v2/test_background_supervisor.py::test_cli_cancel_is_observed_and_finished_by_independent_worker -q --basetemp=.local/test-tmp/page-enable-budget-20261117-a -p no:cacheprovider
```

实际 **2 passed in 5.66s**。这两项独立进程用例直接核对本次变更的未知用量边界：已确认写入保持、未知请求保留整 1M 窗口及禁止重跑；在途取消完成仍保留整窗口预留。

```powershell
& ./.venv/Scripts/python.exe -B -m tests.v2.background_browser_fixture --root D:/My/MO-Harness/.local/test-tmp/page-enable-browser-20261117-a --page-enable
```

实际浏览器地址 `http://127.0.0.1:53486`，正常 create_app 不传 task-db，受控本机 HTTP/SSE Provider，使用实际 API、数据库、Supervisor／Worker：

1. 进入模块显示启用按钮，初始零任务／零模型请求。启用前不创建默认任务库已由 API 用例证明。
2. 第一次 POST enable 在服务端实际成功后故意丢弃响应，页面显示“启用未确认”。仅点击重新检查 GET context 即恢复可编辑表单，焦点为 bg-goal；只有一次启用 POST，仍零任务／零模型请求。
3. 默认 3M 额度提交 `68b22b668fac4660abd12e5ff0a711fb`，明确启动前零请求；明确启动后等待审批，允许 Write 后正确保存 `独立进程已保存的正文\n`，paused、两次请求、实际结算 50 Token。页面 27 事件及结果保存，刷新后仍为原任务。
4. 实际 State 用量为 context_window=1000000、soft_budget=800000、context_used=0；面板显示 `0 / 1M Token`。浅色1440×950、深色900×800无横向溢出；最终运行控制台仅保留既有 three.min.js 404，故意丢回执的网络失败属于注入。
5. 首张900深色截图被 finish reviewer 判为切页过渡帧，已等待500ms并核对 chat.hidden=true、chat opacity=0、panel opacity=1 后重拍。补拍只使用原完成临时库的观察服务，没有重复模型、Worker、启用或提交；重新启动时现有库自动识别为 enabled。

原夹具及只读观察服务均正常停止并退出0，浏览器已关闭。相关 Diff 检查通过。finish reviewer 在有效完整桌面截图组上给出 ship；没有需要修改的界面问题。

## 截图

- [页面启用按钮](../../.playwright-mcp/background-page-enable.png)
- [启用后实际执行结果](../../.playwright-mcp/background-page-enabled-result.png)
- [统一1M用量](../../.playwright-mcp/context-unified-1m.png)
- [深色稳定完成态](../../.playwright-mcp/background-page-enabled-dark.png)

## 交付边界

首次载入本次后端更新需重启一次现有工作台，之后沿原 start.cmd 即可使用页面启用，不再要求手工初始化任务库或输入 task-db 命令。没有代用户重启实际服务。真实远程 Provider／MCP、既有旧库升级、业务成功验收及跨平台未在本次复验；paused 不转为 succeeded。现有任务配置指纹及未知副作用限制保持。
