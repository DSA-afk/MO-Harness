# V2-03 Session 单次受管理执行定向验证

- 日期：2026-11-09，Asia/Shanghai；执行目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 用户已写入 Session._run_managed_tool、相关导入和 _add 返回转录 UUID。核对实际代码只有排版变化，顺序与交付一致；本轮 AI 未修改业务源码、SQL 或配置。

## 审查及最少必要验证

Task 绑定当前 Session，持久会话路径与实际目录／转录匹配；Attempt 归属继续由意图入口核验。意图／消息关联先提交，随后校验、前置 Hook、保存最终输入、initial 策略、合并和必要审批，再复用既有授权／running／工具 await／真实结果及后置入口。已有消息调用被拒绝自动重跑；没有直接重复实现 tool.run 捕获或跨轮次绑定字段。

新增 `tests/v2/test_managed_session_tool.py`，只有两个场景，无参数化：

1. 前置 Hook 将 original.txt 重写为 final.txt。真实 Session._add 写入助手转录并返回对应记录 UUID；PreToolUse 内可查到已提交 proposed；实际受控 Tool.run 内独立读库确认 running、最终参数及 active_tool_call。工具真实结果在 PostToolUse 前已保存，最终返回附加反馈而不覆盖原始结果；initial 策略事件绑定最终输入哈希。
2. 开启 hooks_may_approve，前置 Hook 将输入重写为 `.ssh/fixture-key` 并返回 allow。真实权限拒绝，工具和 PostToolUse 均未运行；initial 记录 deny，工具结果与后置记录均不存在。该场景验证 Session 组合顺序，不重复底层权限字段矩阵。

真实使用 Session、SQLite、Permissions、HookEngine.run 的筛选／调度／聚合及转录写入。只替换外部 Hook 进程边界和业务 Tool.run，Provider 为不会使用的占位对象，没有模型请求。配置及发现目录显式隔离到夹具；缩短 fixture project_slug 仅为避免 Windows 夹具路径重复嵌套，不替换消息写入。

本轮没有重复执行组件审批、取消、结果事务或消息绑定测试，没有全量／旧模块运行。Task／Attempt 门禁、捕获及拒绝分支按实际调用和既有证据审查，不另展开矩阵。当前两个组合场景分别覆盖完整成功执行和 Hook allow 不能覆盖真实 deny，有独立价值。

```powershell
$testRoot = 'D:\My\MO-Harness\.local\test-tmp\v2-03-managed-tool-20261109-01'
if (Test-Path -LiteralPath $testRoot) { throw '本次 basetemp 已存在，停止运行' }
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/v2/test_managed_session_tool.py::test_session_rewrite_reaches_running_and_persists_raw_result_before_posttool tests/v2/test_managed_session_tool.py::test_session_hook_allow_cannot_execute_rewritten_credential_path --basetemp $testRoot
```

沿用已确认的临时目录权限限制，获准提升权限后执行。实际 **2 passed in 0.39s**，退出 0；[原始输出](2026-11-09-V2-03-managed-tool.txt)。本轮没有失败重跑。

没有真实文件工具读写、凭据文件访问、外部 Hook／Shell 进程、MCP、审批 UI 或真实模型验收；没有跨进程中断。新库不是生产升级证据。Session.send／_turn／_run_tools 仍未接该入口，不能据此宣称完整会话链已验证。

## 文件身份及清理

验证前后 SHA-256 一致：

- runtime/loop.py：`4fc009f7c450d83bad6602babc7942040e1916af11ed1b9e7eb82467dfa59bd3`。
- runtime/executor.py：`46f9db2a17bd7d6753c46bed884aa192d040b5afb5be17579dba69826331c2bf`。
- storage/execution_store.py：`beb42cdf0bd71d32895ce774118d7b78cb9d1015b36bb1eee4babbb634f1bdcf`。

获准提升权限后，核对唯一 basetemp 的绝对边界、全部目录链及 16 个子项均无 ReparsePoint，仅删除本轮目录并确认不存在。HEAD `34fac813160fd571d6cc26626d8239911ed0900c`，相关改动未提交；无 Git 写入、安装、构建、全量检查或旧测试重跑。

## 待收口状态与下一批

本轮测试确认拒绝未进入执行；源码确认当前八条明确未执行分支仅返回展示 ToolResult，调用仍为 proposed。这是前批已声明的未完成项，不是原版缺陷，也没有本轮证据表明该入口会自动重跑已有调用。

接着在聊天交付 record_tool_rejection 及八条拒绝分支接线：按完整 proposed 快照提交 denied／版本和 tool_rejected 原因事件／outbox，不写 tool_results；等待后任务停止不抹掉明确拒绝，陈旧输入快照则拒绝覆盖。复用现有状态、事务和事件，不新增表、迁移或通用状态 setter。阶段与原因保存在必要拒绝事件中，供后续核对非执行结果。

补丁尚未写入或执行。只做六处旧片段在标明方法范围内唯一匹配、完整候选 AST 核对：存储只新增一个无 await 的方法，Session 只修改 _run_managed_tool；普通 _run_one_tool 及其他方法 AST 保持。对照已读回，未做浏览器渲染验收。

拒绝入口实际落盘及事务验证、顺序批次与显式轮次入口、取消配对、必要日志同步、结果消息检查点、未知结果恢复、文件快照／回退和整阶段验收仍未完成。
