# V2-04 固定启动身份补丁的异常退出补证

- 日期：2026-11-16；执行目录：`D:/My/MO-Harness`；Windows PowerShell，项目 `.venv`，Python 3.12.14。
- 前置失败及根因保持于[原始记录](2026-11-16-V2-04-supervisor-processes.md)，没有改写此前失败结论。
- 用户已落盘 Supervisor → Worker → WorkerOwner 的固定 worker_id 补丁；本轮读取实际调用链确认一致，未由 AI 修改业务文件、SQL、配置、依赖或执行 Git 写操作。

## 本次验证

Supervisor 在启动前生成身份，经命令传入领取入口，退出后用保留的 worker_id 核对；启动器与运行 PID 分别记录。原执行锁、attempt／token／租约、状态条件更新、未知槽位及消耗账本保持。

执行前确认 `.local/test-tmp/supervisor-20261116-c` 不存在。获准提升后仅重跑此前失败的一个场景：

```powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_supervisor.py::test_worker_exit_preserves_confirmed_write_and_blocks_replay -q -p no:cacheprovider --basetemp=.local/test-tmp/supervisor-20261116-c
```

实际 **1 passed in 3.75s**，退出 0。真实 Write、工具结果和文件检查点保存后，在第二次模型请求等待期间通过已持有句柄终止真实 Worker；Supervisor 成功转 needs_review，保持 finished_at=NULL／uncertain=1、两次请求及 4121 Token，已确认工具结果和文件事实未丢失。新提交任务被旧槽位拒绝，没有第二个 attempt 或额外模型请求。

复用此前已经通过的独立启动及竞争启动两项证据，未机械重跑；本次不声称一次运行获得 3 passed。真实进程与受控 HTTP 服务已收尾；没有全量检测或无关回归。

结果记录后，仅清理本次 `supervisor-20261116-c` 临时目录：核对绝对路径位于项目 `.local/test-tmp/`、目录链及子项均无 ReparsePoint 后，获准提升使用 PowerShell `Remove-Item -LiteralPath` 删除；其他任务目录与历史失败证据保持。

## 验证边界与接续

这是 Windows 实际 CLI／独立进程与本机受控 HTTP／SSE Provider；未调用真实远程模型，未启用外部 Hook／MCP。正常单轮 paused、未知停止核对及首批 Bash／Judge／子 Agent 限制保持。完整后台 P0 尚未达成，强制退出后的进程树收敛与人工审批回答入口仍待接通。

下一批接已登记工具人工审批的查看／明确回答入口，复用已有 approval_requests、完成记录幂等和运行时权限复核；不为该消费者新增独立回答表或迁移。业务补丁继续由用户落盘后再核对与最少必要验证。
