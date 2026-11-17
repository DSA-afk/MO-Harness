# V2-04 工具人工审批回答消费者验证

- 日期：2026-11-16；目录：D:/My/MO-Harness；Windows PowerShell，项目 .venv。
- 用户已落盘 executor.py 的 ask_registered 分支，以及 worker.py 的导入、等待消费和 approvals／answer CLI；AI 核对实际源码后仅维护本次必要测试与文档，没有代写业务源码、SQL、配置或执行 Git 写操作。
- HEAD：e1ffc7f31d63d6141acb747b0166fba08ef246f0；本批相关实现及测试仍存在未提交／未跟踪文件。

## 验证与结果

默认沙箱阻止 Tee-Object 创建证据日志，该次没有取得可用 pytest 结果，不计为通过或业务失败。随后经自动审批提升，仅运行以下三项直接受影响场景；测试临时目录执行前确认不存在：

~~~powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_supervisor.py::test_cli_answer_is_consumed_once_by_independent_worker tests/v2/test_background_worker.py::test_cancel_waiting_approval_keeps_unanswered_fact_and_review_slot -q -p no:cacheprovider --basetemp=.local/test-tmp/approval-20261116-b
~~~

实际 **3 passed in 14.35s**，退出 0；第一项为 allow／deny 两个参数场景。原始输出见 [approval-consumer.txt](2026-11-16-V2-04-approval-consumer.txt)。

- Windows 实际 CLI、独立 Supervisor／Worker、本机受控 HTTP／SSE：读取未回答审批时调用仍为 proposed，尚无文件。明确允许后真实 Write 成功且授权事件引用该审批；明确拒绝后调用 denied，没有文件。两种情况普通轮次均为 paused。
- 通过独立 CLI 重复相同回答：created=False，原完成时间不变；反向覆盖被拒绝。CLI 写入与执行器补存只生成一份该人工审批的完成事件；模型请求数保持两次。
- 复用真实 Session 的同进程待审批取消场景：取消后回答被拒绝；未回答记录没有 completed_at，工具未执行，取消观察事实存在，任务 needs_review 且旧槽未释放。

实际子进程、HTTP 服务及保留句柄由测试夹具收尾。没有运行完整测试文件、全量检测或无关回归；先前独立启动、竞争及固定 worker_id 异常退出证据继续复用。

## 边界与下一步

本次证明约定的 CLI 工具审批消费者，不代表普通提问、规划模式审批、Web 控制入口、真实远程 Provider／MCP 或完整后台 P0。普通完成 paused、未知副作用停止核对及 Bash／Judge／Task 首批限制保持。

下一步接 Windows 进程树归属与收敛。现有 Popen 等待及 Worker 锁不能证明强杀后 Hook／MCP 后代已经退出；进程树补丁仍由用户写入，落盘前不计为实现或验收。
