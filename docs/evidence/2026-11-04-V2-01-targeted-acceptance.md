# V2-01 固定范围定向验收

- 日期：2026-11-04，Asia/Shanghai。
- 目录：`D:/My/MO-Harness`；Windows PowerShell，项目 `.venv/Scripts/python.exe`，CPython 3.12.14，pytest 9.1.1。
- 授权：用户明确允许执行 0079 固定清单的必要定向验收，禁止全量检测和扩展边界任务。
- 结论：固定范围验收完成。所选用例去重 150 项均获得最终通过结果；不是全项目、全平台或所有历史测试通过。
- Git：接续时为 `5e483b094119211c0c32549e0fe16893a8750785`；结束核对为 `e6d0089921ff76b2d494aaea71f0a47a936b4693`，既有改动在工作期间被另行提交。本轮未执行 Git 写入；Hook 修正、测试和本证据尚未提交。

## 实际执行结果

| 批次 | 实际结果 | 含义与日志 |
| --- | --- | --- |
| 路径／凭证、搜索候选、最终输入与 Hook 顺序 | 90 passed，1.73 s | [日志](2026-11-04-V2-01-path-input.txt)；含真实 Windows 目录联接、顺序 Hook 和虚构凭证环境的父子进程检查 |
| 既有真实生命周期首轮 | 10 passed / 2 failed，12.63 s | [日志](2026-11-04-V2-01-lifecycle-before.txt)；MCP 的 8 项通过；Hook／Shell 两项超时夹具在到达超时前先触发新增输出上限 |
| 新增用例及夹具适配后 | 40 passed，21.29 s | [日志](2026-11-04-V2-01-lifecycle-new.txt)；30 项新增，6 项凭证夹具回归，4 项真实树超时／取消，覆盖并修正上一批两项失败 |
| 重复取消及清理诊断 | 11 passed / 1 failed，1.39 s | [日志](2026-11-04-V2-01-diagnostics.txt)；Hook 内部采集取消的原消息被 shield 丢失，原断言未更改 |
| Hook 修复后的直接影响复验 | 18 passed，7.75 s | [日志](2026-11-04-V2-01-hook-final.txt)；覆盖上一批失败及直接受影响的取消、超时、输出预算、环境和顺序协议 |

合计 172 用例次，包含重叠复验和三次中途失败；去重 150 项最终通过。未把每轮通过数字直接相加为独立覆盖，未删除中途失败日志。首轮失败日志保留当时的控制台编码输出，最终复验以 UTF-8 记录。

## 覆盖与关键断言

- 路径／凭证：模式与临时允许不能绕过凭证拒绝；原生与正斜杠自定义规则保留；等价编辑路径、候选强制拒绝、外部搜索单次授权和候选检查失败均按既有契约处理。真实目录联接下的项目入口、搜索候选及搜索根边界通过。
- Hook 输入：前置顺序、输入版本、旧 allow 失效、后台输入副本与其他事件并行、最终必填／类型／权限复检通过；真实进程验证 stdin 的顺序输入。凭证仅用虚构变量，包含注册表缺当前模型、切换模型、前后台、Windows／POSIX 名称比较与真实父子进程继承，未访问真实密钥。
- 输出：原生 Python 进入实际 Shell 采集链，8 MiB 恰好上限成功、超出失败；Hook 两路共享实际 8 MiB 额度，超限不采纳有效 allow／updatedInput 前缀。EOF 不提前返回普通成功。MCP 的实际 StreamReader 行超限分支采用缩小测试阈值，stderr 使用实际 8 MiB，日志用缩小阈值验证前缀保留及写满后合法响应继续；多条合法 stdout 不累计为单行超限。
- 进程：既有 Windows 原生 Hook／Git Bash／本地 MCP 用例在夹具兜底前，持原始进程句柄确认父子／孙进程退出；MCP 单请求超时／取消后同服务进程仍可用。启动放弃使用延迟交付的真实 Process，Shell／Hook／MCP 的取消和最终关闭均不把迟到进程交给正常业务，产品收尾后主进程已退出且 owner 启动记录清空。
- 关闭：模拟当前轮次清理后再触发 SessionEnd；结束事件失败仍尝试 Hook、启动和 MCP 收尾，重试不重放结束事件。CLI 的提示词、REPL、Web、agent 失败均进入对应关闭入口；Web 生命周期启动失败、外部资源归属、待关闭会话、一项失败仍关闭其余资源，以及 serve 异常兜底均通过。此组使用模拟服务，不启动 HTTP 监听或浏览器。
- 诊断：重复取消不提前结束清理，首个取消消息保留，清理失败仍可见；Windows 清理工具启动失败、非零退出、旧 PID 禁用均保留诊断。POSIX 仅模拟组长退出后 TERM → KILL；继承管道的输出不完整标记仅模拟验证，不称为真实 POSIX 或强制关闭 transport 的全平台验收。

## 本轮修改与失败分类

1. 测试新增：`tests/v2/test_process_output_acceptance.py`、`test_process_startup_acceptance.py`、`test_exit_lifecycle_acceptance.py`，共 33 项；只服务固定清单。
2. 既有夹具：凭证进程改用 stdin／分块 reader；Hook／Shell 的取消注入改到当前采集／退出观察入口，原业务断言保留。真实超时用例输出速率从 65536 B / 2 ms 降至 4096 B / 20 ms，使三秒超时先于 8 MiB 超限；没有提高业务限额或放松树退出断言。
3. 唯一业务修正：`HookEngine._run_one` 原来等待 `wait_for(shield(collecting))`，内部采集任务抛 `CancelledError("original")` 后外层得到空消息，诊断批次实测失败。改成有界 `asyncio.wait`，超时显式进入原清理路径，完成时直接 `collecting.result()` 取得原异常。采集取消／等待、树清理、重复调用方取消保护、普通超时通知和超限不采纳保持。
4. 冻结来源：只读核对 `agentforge_harness/hooks.py`，SHA-256 为 `7a52cb13b36f51c260f94932da428a6a0eb2e4c3862b6a4710eb36f593de31d0`，与 manifest 一致。冻结原版直接等待 `process.communicate`，取消分支 `_kill(process); raise`；本次消息丢失属于 V2 有界采集改造的回归，不能说成冻结原版同样存在 shield 消息丢失。本轮未改或运行参考项目。
5. 阶段文档只将过时的“不运行测试”表述改为服从用户最新授权，未扩大阶段条件。`git diff --check` 及新文件空白／本轮文档链接核对仅限本轮文件；没有运行 Ruff、类型检查、构建或全量扫描。

## 实际命令

均在上述目录使用 PowerShell；每次运行先确认对应 basetemp 不存在，禁用 pytest cache。日志通过 `Tee-Object` 保存；后两组及新增组设置 `$env:PYTHONIOENCODING = 'utf-8'`。首次沙箱拒绝证据文件写入，随后使用相同限定范围的授权执行；不是测试失败，也未安装依赖。

```powershell
# 批次一；--basetemp=.local/test-tmp/v2-01-acceptance-20261104-path-input
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --basetemp=$runTemp tests/v2/test_permission_path_forms.py tests/v2/test_edit_path_policy.py tests/v2/test_search_candidate_policy.py tests/v2/test_final_tool_input.py tests/v2/test_hook_input_chain.py tests/v2/test_hook_credentials.py::test_real_hook_and_descendant_receive_only_filtered_environment tests/v2/test_windows_project_alias.py::test_project_junction_name_is_not_lost tests/v2/test_windows_project_alias.py::test_search_candidates_retain_project_alias tests/v2/test_windows_project_alias.py::test_real_junction_cannot_expand_search_root tests/v2/test_windows_project_alias.py::test_normal_project_alias_keeps_execution_and_permission_targets_aligned

# 批次二；--basetemp=.local/test-tmp/v2-01-acceptance-20261104-lifecycle-before
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --basetemp=$runTemp tests/v2/test_hook_process_cleanup.py::test_real_windows_hook_stops_shell_parent_child_and_grandchild tests/v2/test_shell_process_cleanup.py::test_real_bash_timeout_and_cancel_reap_owned_tree tests/v2/test_mcp_lifecycle.py::test_real_stdio_cancel_only_one_request_and_reuses_server tests/v2/test_mcp_lifecycle.py::test_real_stdio_close_reaps_parent_child_and_local_resources tests/v2/test_mcp_lifecycle.py::test_shared_server_handshake_and_manager_close_preserve_http_transport tests/v2/test_mcp_lifecycle.py::test_request_deadline_also_covers_stalled_write tests/v2/test_mcp_lifecycle.py::test_repeated_cancel_waits_for_notification_and_keeps_first_message

# 批次三；--basetemp=.local/test-tmp/v2-01-acceptance-20261104-new
.\.venv\Scripts\python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=$runTemp tests/v2/test_process_output_acceptance.py tests/v2/test_process_startup_acceptance.py tests/v2/test_exit_lifecycle_acceptance.py tests/v2/test_hook_credentials.py::test_session_filters_known_model_names_before_hook_spawn tests/v2/test_hook_credentials.py::test_name_comparison_follows_platform_without_scrubbing_hook_service_tokens tests/v2/test_hook_process_cleanup.py::test_real_windows_hook_stops_shell_parent_child_and_grandchild tests/v2/test_shell_process_cleanup.py::test_real_bash_timeout_and_cancel_reap_owned_tree

# 批次四；--basetemp=.local/test-tmp/v2-01-acceptance-20261104-diagnostics
.\.venv\Scripts\python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=$runTemp tests/v2/test_hook_process_cleanup.py::test_repeated_cancel_waits_for_cleanup_and_preserves_cancel_message tests/v2/test_hook_process_cleanup.py::test_cleanup_failure_is_visible_without_replacing_original_outcome tests/v2/test_shell_process_cleanup.py::test_repeated_cancel_does_not_interrupt_cleanup tests/v2/test_shell_process_cleanup.py::test_cleanup_failure_is_visible_and_output_pump_is_joined tests/v2/test_shell_process_cleanup.py::test_cancel_while_draining_output_is_not_swallowed tests/v2/test_process_startup_acceptance.py::test_windows_taskkill_keeps_diagnostics_without_reusing_exited_pid

# 批次五；--basetemp=.local/test-tmp/v2-01-acceptance-20261104-hook-final
.\.venv\Scripts\python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=$runTemp tests/v2/test_hook_credentials.py tests/v2/test_hook_input_chain.py::test_real_hook_processes_receive_sequential_json_inputs tests/v2/test_hook_process_cleanup.py::test_repeated_cancel_waits_for_cleanup_and_preserves_cancel_message tests/v2/test_hook_process_cleanup.py::test_cleanup_failure_is_visible_without_replacing_original_outcome tests/v2/test_hook_process_cleanup.py::test_real_windows_hook_stops_shell_parent_child_and_grandchild tests/v2/test_process_output_acceptance.py::test_real_hook_shares_stdout_stderr_budget tests/v2/test_process_output_acceptance.py::test_hook_overflow_never_adopts_truncated_allow_or_updated_input 'tests/v2/test_process_output_acceptance.py::test_output_eof_does_not_skip_registered_timeout[hook]'
```

本轮五个 basetemp 在测试结束后逐一核对绝对路径、祖先和全部子项链接，再以原生 PowerShell 仅清理对应目录；其他历史临时目录保留。

## 未验证与保留事实

- 未运行全量测试、全量静态检测、组合穷举、构建或依赖安装；未启动真实模型、用户 MCP、业务服务、浏览器或桌面应用。
- 真实 POSIX／WSL 跨边界、符号链接／UNC／跨盘实际 I/O、强制关闭 CPython 私有输出 transport 的跨实现适配均不因本轮变成支持已验收。目录联接不能代替符号链接，原生 Git Bash 不能代替默认 WSL。
- 宿主强杀、不合作底层取消、脱离进程树后代、Job Object 和完整隔离不自动成为当前新增开发任务。此处不提供操作系统级回收或隔离保证。
- 旧 PreToolUse 并行契约失败、默认 WSL 三项历史输出失败及 bubblewrap 跳过未重跑、未改弱或删除；当前必要范围通过不能称为所有历史测试全绿。审批持久化／恢复绑定留在后续任务契约。
