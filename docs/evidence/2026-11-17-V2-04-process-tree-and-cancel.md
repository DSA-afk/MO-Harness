# V2-04 Windows 进程树收敛与独立进程取消

- 日期：2026-11-17；执行目录：D:/My/MO-Harness；Windows PowerShell，项目 .venv。
- 用户已落盘 security/windows_job.py，以及 Worker 加入／收尾检查、Supervisor Job 持有／终止接线。读取实际源码后确认与已交付行为一致；AI 未改业务源码、SQL、配置、依赖或 Git。
- HEAD：e1ffc7f31d63d6141acb747b0166fba08ef246f0；相关业务文件及测试仍未跟踪／未提交。

## 实际验证

复用 tests/v2/test_background_supervisor.py 的真实 CLI、独立进程和本机 HTTP／SSE 测试入口，只增加本批需要的进程树及取消证据。测试所需配置、脚本、数据库和文件均在本次独立 tmp_path；没有改写业务文件。测试进程提升经自动审批后执行，两个 basetemp 均在运行前确认不存在。

### 进程树

~~~powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_supervisor.py::test_forced_exit_converges_owned_hook_tree_and_preserves_review tests/v2/test_background_supervisor.py::test_start_command_exits_while_detached_worker_finishes -q -p no:cacheprovider --basetemp=.local/test-tmp/job-tree-20261117-a
~~~

实际 **3 passed in 10.16s**，退出 0；强杀场景参数为 worker／supervisor，另复用一个普通完成场景。[原始日志](2026-11-17-V2-04-job-tree.txt)。

- 强杀前真实 PreToolUse Hook 启动测试后代，两者均持有可等待的进程句柄并确认存活。Supervisor 测试引导只记录实际解释器 PID，再运行同一 CLI 模块，避免把虚拟环境启动器 PID 当作 Supervisor。
- 分别通过已持有句柄强杀实际 Worker、实际 Supervisor；Worker、Hook 和后代均在测试夹具清理之前确认退出。Supervisor 存活时自行核对；Supervisor 被强杀时，下一启动先核对未完成旧槽。
- 原 worker_id、请求／Token 账本和 pending_hooks=1 保留；原任务 needs_review，finished_at=NULL、uncertain=1。工具保持 proposed，没有文件或伪造结果；后续任务被旧槽拒绝，没有第二个 attempt 或模型请求。
- 普通完成场景重新覆盖本批新增的 Job 加入、只剩自身检查及 Job 清空路径：独立执行、真实 Write、paused、两次请求及已保存结果保持。

### 独立进程取消

~~~powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_supervisor.py::test_cli_cancel_is_observed_and_finished_by_independent_worker -q -p no:cacheprovider --basetemp=.local/test-tmp/background-cancel-20261117-a
~~~

实际 **1 passed in 4.18s**，退出 0。[原始日志](2026-11-17-V2-04-background-cancel.txt)。这是单独一次运行，不与上次描述为一批 4 passed。

首份模型响应仍被受控服务阻塞时，从独立 CLI 提交取消。取消请求事件、Worker 观察事件和最终停止事件分别保存；Worker／Supervisor 正常收尾，任务 cancelled，finished_at 已保存，无在途工具／Hook 或文件。一次已发出请求及 4096 Token 保守预留保持，没有因取消退款或追加请求。

## 验证边界

本批只证明本机 Windows Supervisor 路径、普通 CreateProcess 后代及上述取消安全边界；启用的是本次生成的受控 Hook，未接真实远程 Provider、用户外部 Hook／MCP、代理服务或其他平台。不是完整 OS 隔离或任意外部副作用验收；Job 对象查询／终止失败、自然遗留后代等其他分支没有另铺矩阵。

0106 的竞争、固定 worker_id 异常退出与已确认结果保持、0107 的审批 allow／deny／幂等及待审批取消证据继续复用，未机械重跑。普通完成 paused、未知副作用停止核对、未回答审批保持待处理以及 Bash／Judge／Task 首批限制保持。

测试夹具已收回服务、已持有句柄及启动进程；临时文件保留在上述任务目录。没有执行完整测试文件、全量检测或无关回归。

## 接续

Windows CLI 后台路径的本批进程树与独立取消证据已补齐，整体后台 P0 尚未验收。下一步核对并接入适用的后台任务 Web／API 消费入口，复用现有任务、审批、取消及监督事实；业务实现继续由用户写入。
