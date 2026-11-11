# V2-03 显式受管理轮次入口联调

- 日期：2026-11-09，Asia/Shanghai；执行目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 用户已写入 send／_turn／_run_tools 接线、批次护栏拒绝及受管理取消结果处理。本轮 AI 未修改业务源码、SQL、依赖或配置。
- 本次验收对象是已约定的后端显式受管理 `Session.send` 轮次；调用方已登记所属 Session、Task 和 Attempt，不是 CLI／Web 自动创建或执行任务。

## 实际链路与最少证据

将 `tests/v2/test_managed_session_tool.py` 原来两个直接调用单次辅助方法的场景，替换为两个完整入口场景；没有增加数量，没有合并无关测试以压缩数量。原先的最终输入重写和强制拒绝断言保留在实际顺序批次中，新增入口独有的模型配对及公开取消证据。

1. `test_send_runs_ordered_calls_persists_denial_and_returns_paired_results_to_model`：Session.start → send → 受控 Provider 的 OpenAI 风格流 → 真实 StreamAssembler → 三项有序批次 → 下一次模型请求 → 最终回答 → Session.close。第一项和第三项按 Hook 重写后的输入执行；中间一项重写为凭据路径，即使 Hook allow 也由真实权限拒绝且持久化 denied／tool_rejected。工具内独立读库确认 running。下一次 Provider 请求看到按模型调用 ID 配齐的三个结果，错误标记为正常／拒绝／正常；真实正文、后置反馈、消息 UUID、批次位置和 initial 输入哈希均对应持久记录。
2. `test_send_cancel_during_posttool_preserves_real_result_and_stops_remaining_calls`：从相同 send 入口开始，在第一项真实结果已保存、实际 HookEngine 聚合仍等待受控进程返回时调用 Session.cancel。轮次正常收敛为 cancelled，当前结果保留真实正文及非错误标记，后置记录保持无确认返回；第二项没有 ToolStarted、工具执行或调用意图，仅补未执行的模型配对消息，也没有下一次 Provider 请求。关闭后 _turn_task 清空。

Session、工具定义组装、模型流组装、权限、SQLite、转录、HookEngine 调度／聚合和结果消息写回均使用真实实现；只替换网络 Provider、业务 Tool.run 和 Hook 外部进程边界。没有直接调用 _run_managed_tool 充当入口验收，没有新增组件矩阵或重跑旧模块。

## 失败与修正

首次 shell Set-Content 写测试文件时遇到权限拒绝，改用项目补丁工具写入；未据此改变业务文件。

首次测试实际为 **2 failed in 5.53s**：受控工具夹具缺少 Tool.spec 所需 description，主路径在组装模型工具定义时抛 AttributeError；取消路径也在到达 Hook 等待前遇到相同错误，随后等待标志超时，并暴露测试任务异常未取走。失败不是业务执行链或取消分支的验证结果。

补齐受控工具 description，并在取消测试 finally 中取走等待任务结果。没有修改业务实现、削弱断言或扩大运行范围。保留[首次失败原始输出](2026-11-09-V2-03-managed-round-failed.txt)。

## 实际命令及通过结果

```powershell
$testRoot = 'D:\My\MO-Harness\.local\test-tmp\v2-03-managed-round-20261109-02'
if (Test-Path -LiteralPath $testRoot) { throw '本次 basetemp 已存在，停止运行' }
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/v2/test_managed_session_tool.py::test_send_runs_ordered_calls_persists_denial_and_returns_paired_results_to_model tests/v2/test_managed_session_tool.py::test_send_cancel_during_posttool_preserves_real_result_and_stops_remaining_calls --basetemp $testRoot
```

沿用已确认的临时目录权限限制，获准提升权限后运行。首次使用同一命令和 `-01` basetemp；修正夹具后改用事先确认不存在的 `-02`。实际 **2 passed in 0.46s**，退出 0；[通过原始输出](2026-11-09-V2-03-managed-round.txt)。满足本批入口验收后停止检测。

## 范围、身份与清理

验证前后业务 SHA-256 一致：

- runtime/loop.py：`7c24645840deccea5bd11c1f038bad49121c0c6ea314439c37ca1750fa6a5761`。
- storage/execution_store.py：`818c3cef14875b281816824526f5d4c18747d75c86d294931ce83226848365e1`。

获准提升权限后，先核对失败与通过两次 basetemp 的绝对边界、全部目录链和各 16 个子项均无 ReparsePoint，再仅删除两次临时产物并确认不存在。原始失败／通过输出和旧进度保留。HEAD `34fac813160fd571d6cc26626d8239911ed0900c`，相关改动未提交；无 Git 写入、安装、构建、全量检测或旧组件重跑。

没有真实 Provider 网络请求、业务文件读取、外部 Hook／Shell 进程、MCP、审批 UI 或独立进程崩溃验收；受控 Hook finally 不是实际进程清理证据。新临时库不是生产库升级证据。CLI／Web／REPL 仍使用普通 send，Task 终态和 Worker 执行控制不由本轮伪造。受控入口 P0 不等于这些界面的受管理 P0，也不代表 V2-03 整阶段完成。

## 下一模块的实际接缝

已读取实际恢复路径：Session(resume_from) 会创建新 Transcript，并调用 load_messages；load_messages 丢弃外层 UUID，再由 repair_history 为缺结果调用填入“结果未知”的说明。该路径尚未查询持久工具／后置事实，因此已有结果无法在该入口复用。下一模块围绕这个真实消费者保留原 Session／助手消息／模型调用身份，在通用修复之前核对数据库，明确复用已确认结果和停止未知副作用；不重做工具或 Hook。该恢复路径尚未实现或验证。
