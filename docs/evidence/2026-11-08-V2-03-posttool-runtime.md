# V2-03 实际后置 Hook await 与反馈定向验证

- 日期：2026-11-08，Asia/Shanghai；目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 用户已写入 run_posttool_hook 及 asdict 导入。审查确认归属核验、真实结果读取、开始提交、外部 await、返回提交、报告及反馈的顺序与交付一致；本轮没有修改业务源码、SQL 或配置。

## 最少必要验证

在 `tests/v2/test_posttool_runs.py` 复用原 completed_call 夹具，只新增以下两个场景，无参数化；没有重跑原存储场景或旧模块：

1. `test_runtime_hook_commits_start_and_return_before_reporting_feedback`：调用真实 run_posttool_hook 及 HookEngine.run，保留引擎的注册筛选、任务调度、聚合和 JSON 解释，只替换 `_run_one` 的外部进程边界。受控返回阻断、通知和额外上下文。在受控执行内独立读取确认开始记录已提交，输入来自最终快照与原始持久工具结果；report 回调内独立读取确认完整 HookOutcome 已保存。返回反馈及 HookBlocked 顺序与 Session 原规则一致，工具事实不变。
2. `test_runtime_hook_cancellation_keeps_pending_and_saved_tool_result`：真实引擎进入受控异步等待后取消。CancelledError 传播，受控任务 finally 已执行，重开后仅有开始事件、无确认返回或完成时间；report 和阻断事件均未发生，工具完成快照及真实结果保持。

既有两个存储场景分别覆盖重复／冲突登记及完成 outbox 回滚，仍有独立价值；本轮新增场景覆盖实际运行时 await、报告顺序及取消，不新增重复事务用例。归属拒绝、捕获范围及无反馈分支通过源码审查，不展开矩阵。

```powershell
$testRoot = 'D:\My\MO-Harness\.local\test-tmp\v2-03-posttool-runtime-20261108-01'
if (Test-Path -LiteralPath $testRoot) { throw '本次 basetemp 已存在，停止运行' }
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/v2/test_posttool_runs.py::test_runtime_hook_commits_start_and_return_before_reporting_feedback tests/v2/test_posttool_runs.py::test_runtime_hook_cancellation_keeps_pending_and_saved_tool_result --basetemp $testRoot
```

沿用已确认的临时目录权限限制，获准提升权限后执行。实际 **2 passed in 0.32s**，退出 0；[原始输出](2026-11-08-V2-03-posttool-runtime.txt)。本轮无失败重跑。

未启动外部 Hook 进程或业务工具，没有模型、MCP、审批 UI、真实进程资源清理或跨进程中断验收。全新临时库不代表生产库升级。取消场景不替代独立进程崩溃证据。

## 文件身份及清理

验证前后 SHA-256 一致：executor.py 为 `46f9db2a17bd7d6753c46bed884aa192d040b5afb5be17579dba69826331c2bf`；execution_store.py 为 `d18e230efddf039d608d44a680dd6eedfdfd6582cd1a29812319632c42154d27`。

获准提升权限后，核对唯一 basetemp 的绝对边界、全部目录链及 4 个子项均无 ReparsePoint，仅删除本轮目录并确认不存在。HEAD `34fac813160fd571d6cc26626d8239911ed0900c`，改动未提交；未执行 Git 写入、安装、构建、全量检测或旧测试重跑。

## 下一批的实际依据与边界

Session._turn 先调用 _add 写完整助手消息，再调用 _run_tools。Transcript.append 已返回成功写入记录的 UUID，但 _add 返回 None；模型 call.id 只留在内存 call 与模型结果消息中，tool_invocations 没有原助手消息位置。仅有工具结果不能可靠重建与原调用的关联；换随机 invocation_id 重建意图还可能形成同一消息的重复执行入口。

下一批在聊天交付版本 7 tool_message_links、record_intent 的可选 message_ref 及按消息读取方法。消息绑定与意图／tool_proposed／outbox 共用原事务，不新增通用检查点服务、运行授权或恢复调度。只保存现有转录 UUID、模型调用 ID 和批次位置；不复制消息或结果正文。该批代码尚未写入、尚未执行迁移或验证。

待交付已有文件补丁已做仅内存替换与 AST 核对：七处旧片段各唯一匹配；存储模块只修改 record_intent 并新增消息查询方法，其余 AST 不变；迁移登记按版本 7 追加。新增 SQL 只核对完整语句边界，未执行。对照内容已读回，未做浏览器渲染验收。Session 接线、消息配对检查点、未知结果恢复、受控文件回退及整阶段验收仍未完成。
