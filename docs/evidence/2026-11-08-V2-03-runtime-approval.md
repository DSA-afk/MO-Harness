# V2-03 异步审批与授权提交定向验证

- 日期：2026-11-08，Asia/Shanghai；目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 核对范围：当前 executor.py 的 request_tool_approval／authorize_tool_call，execution_store.py 的 commit_authorization，及直接调用的审批存储、权限和事务边界。用户已写入这些业务代码；AI 本轮没有修改业务源码、SQL 或配置。
- 本轮新增 `tests/v2/test_runtime_approval.py`，没有参数化，只有两个独立测试场景，没有重跑旧文件或测试矩阵。

## 实际结果

成功命令：

```powershell
$testRoot = 'D:\My\MO-Harness\.local\test-tmp\v2-03-runtime-approval-20261108-02'
if (Test-Path -LiteralPath $testRoot) { throw '本次 basetemp 已存在，停止运行' }
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/v2/test_runtime_approval.py::test_human_answer_commits_authorization_without_running_tool tests/v2/test_runtime_approval.py::test_cancelled_human_wait_stays_unknown_and_cannot_be_omitted --basetemp $testRoot
```

结果 **2 passed in 0.39s**，退出 0；[原始输出](2026-11-08-V2-03-runtime-approval.txt)。

1. 正常 PermissionRequest 无明确允许后转人工：两个外部入口都通过独立数据库连接读到已提交请求；Hook 参数副本变化不污染人工输入；回答保存后仍为 proposed。使用真实 Permissions 和 Write 参数校验提交授权后，调用变为 authorized、版本递增，重开可读，tool_authorized 事件和 outbox 存在；没有运行 Write 或创建目标文件。
2. 人工等待实际被 asyncio 取消：取消继续传播，重开后人工回答／完成时间仍为 NULL。即使当前同一模式的策略已因 session_allow 变成 allow，漏传未知人工请求的授权提交仍被拒绝，没有授权事件，调用保持原 proposed 版本。

版本／输入变化、模式变更与事务机制复用前批证据及当前源码审查，不重复运行；本轮没有枚举全部授权拒绝分支或给未测分支宣称运行通过。

## 环境失败及清理

首次普通沙箱运行使用独立 `v2-03-runtime-approval-20261108-01`，因创建 basetemp 的 `PermissionError: [WinError 5]` 得到 **2 setup errors in 0.34s**，退出 1；业务场景未开始，不计业务失败或通过。确认该目录未建立。获准提升执行权限后，仅重新执行上述两项，得到成功结果。

成功后的普通沙箱不能枚举临时目录，没有据此执行删除。获准提升权限后重新核验绝对目标、全部目录链和 4 个子项均无 ReparsePoint，只删除本轮 `v2-03-runtime-approval-20261108-02`，确认不存在。未删除其他产物、失败历史或旧进度。

## 代码身份及边界

核对时 HEAD 为 `34fac813160fd571d6cc26626d8239911ed0900c`，相关变更未提交，无 Git 写操作。验证后的 SHA-256：

- executor.py：`4f326c9492306582d764d244b9e7fe8e7200a811579cb6da326eea2c921fc87e`。
- execution_store.py：`9d903c81ffaf7e4c7423e953479af56d77b2e62612b40fc0112fb5ceb28b1407`。
- test_runtime_approval.py：`5f8613766db9c93ef7fc5e43450d1a3540c91cfb0f22349aaffc89af2be60228`。

Hook.run 与 Approver.ask 为可控替身，SQLite、权限计算及存储入口是真实实现；不是外部 Hook 进程、人工 UI、模型、MCP 或跨进程中断验收。Session 仍未调用这些持久入口；没有运行工具、构建、安装或全量检测。后续 running 接缝本轮只在聊天交付，尚未写入业务文件或运行验证。V2-03 整阶段未完成。

聊天交付的 begin_tool_run／prepare_tool_run 已做仅内存的目标文件替换及 AST 解析：两处旧代码各匹配一次，新增函数语法有效、没有 await，剔除新增函数后 AST 与当前文件一致。该检查没有导入或执行待交付代码，也没有写回业务文件。随后再次核对上述三份文件哈希一致；不能把此静态检查写成 running 行为已验证。
