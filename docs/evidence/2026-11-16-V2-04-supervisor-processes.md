# V2-04 Supervisor 独立进程验证及启动器身份问题

- 日期：2026-11-16；目录：`D:/My/MO-Harness`；Windows PowerShell，项目 `.venv/Scripts/python.exe`，Python 3.12.14。
- 最新 progress 仍为 [0105](../progress/0105-2026-11-10-V2-03-file-checkpoints-p0.md)。Supervisor 已由用户落盘，但本轮异常退出验证失败；同一模块返工不另建 progress，V2-04 未达 P0。
- HEAD：`e1ffc7f31d63d6141acb747b0166fba08ef246f0`。未执行 Git 写操作；业务源码、SQL、配置及依赖未由 AI 修改。

## 验证选择与边界

新增 `tests/v2/test_background_supervisor.py`，只补三个非参数化 Windows 独立进程场景。实际通过 CLI 初始化、登记、提交、启动及查询；使用真实 Supervisor、Worker、Provider HTTP／SSE 解析、SQLite、Session、Write 和文件事实。Provider 服务为测试进程内的回环 HTTP 替身，配置及假密钥均隔离在指定 basetemp，关闭外部 Hook／MCP。不调用真实远程模型，不安装依赖，不全量检测，不重跑此前 Worker 用例。

1. `start` 命令退出后，独立 Supervisor／Worker 在受控 HTTP 等待中继续存活；释放响应后保存真实文件、两次请求／50 Token、paused 及 background_turn_finished，原 CLI 可查询。
2. 首个 Supervisor 运行期间，另一 Supervisor 和直接 Worker 命令均因进程锁被拒绝；只有一个 attempt 和一个在途模型请求。释放响应后首个任务正常 paused。
3. 真实 Write、工具结果和文件检查点保存后，在第二次模型请求等待中，通过预先打开的 Windows 进程句柄终止该实际 Worker；预期 Supervisor 保存 needs_review、保留已确认结果和消耗、阻止后续重跑。该高风险场景不能由前两个正常／竞争场景或此前同进程取消证据替代。

测试收尾先使用真实取消入口并释放受控 HTTP 等待，等待／必要时只终止已持有句柄的测试进程，关闭句柄及回环服务；不存在外部 Hook／MCP 子进程。没有根据后来查询的裸 PID 终止任意本机进程。

## 实际命令与结果

执行前确认下面的独立 basetemp 不存在；由于已知项目测试目录在默认沙箱下有权限限制，获准提升后运行：

```powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_supervisor.py -q -p no:cacheprovider --basetemp=.local/test-tmp/supervisor-20261116-a
```

实际 **1 failed, 2 passed in 11.35s**，退出 1。前两项通过；第三项的 Supervisor 退出 1，stdout 为空，测试解析 JSON 失败。

仅为失败断言补充 stderr 诊断，不改变业务或弱化断言。确认新 basetemp 不存在后，只重跑该失败场景：

```powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_supervisor.py::test_worker_exit_preserves_confirmed_write_and_blocks_replay -q -p no:cacheprovider --basetemp=.local/test-tmp/supervisor-20261116-b
```

实际 **1 failed in 2.91s**，退出 1。真实 stderr：`mo-harness supervisor: 退出进程与持久 Worker 身份不一致`。不是受控 HTTP 替身或测试消息格式问题。

只读核对失败隔离库：task 仍为 running／version 2；background_runs 的 requests_used=2、tokens_charged=4121、uncertain=0、finished_at=NULL、result_json=NULL；工具调用为 succeeded，file checkpoint 为 written，tool_results 仍有 1 条。已经确认的工具／文件结果没有丢失，旧执行槽未释放；尚未进入 needs_review，后续重跑拒绝断言还没有执行，不能宣称该场景通过。原始运行输出保留在聊天工具记录。

进程及服务收尾并记录证据后，获准提升清理本次 a／b 两处 basetemp；先核对绝对路径位于项目 `.local/test-tmp/`、目录链及子项均无 ReparsePoint，再用 PowerShell `Remove-Item -LiteralPath` 删除。未清理其他任务目录，未删除或改写历史执行证据。

## 根因与最小修正方向

本机只读进程探针实际启动同一 `.venv/Scripts/python.exe`，Popen.pid=25728，内部 os.getpid()=33936，退出 0。当前 Windows 虚拟环境启动器与实际 Python 运行进程 PID 不同。

WorkerOwner.claim 保存 os.getpid()；Supervisor.run 却将 child.pid 作为 expected_pid 传给 _review_unfinished。正常完成时 unfinished 为空，没有触发比较；异常退出后该比较错误地拒绝同一次启动，事务未进入恢复核对。

修正通过本次 Supervisor 启动前生成并保留 worker_id，交给 Worker.claim 原样保存于已有 background_runs.worker_id；退出后核对这个固定身份。PID 保留作启动器／运行进程诊断，不能简单删除实例身份检查，也不换解释器、重建虚拟环境或增加迁移。

三个已有业务文件的具体修改仅在当前聊天提供，未写入源码。已逐段核对旧片段与现文件唯一匹配，并只在内存组装候选源码后解析 AST；这是语法及替换位置检查，不是修复已落盘或运行通过。原进程锁、Popen 等待、任务／attempt／token／租约核验、未知槽位、预算与结果保持。

## 接续

先由用户落盘 Supervisor → Worker → WorkerOwner 的固定启动身份补丁，再读取实际文件，仅重跑异常退出场景。通过且无待处理问题后继续接进程树收敛及审批回答；前两项独立进程证据无需因普通修正机械重跑，只有实际改动影响其结论时再补必要验证。跨平台、真实 Provider／MCP、外部 Hook 与强制退出后的完整进程树收敛仍未验收。
