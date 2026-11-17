# V2-04 Worker 落盘接线的定向验证

- 日期：2026-11-13；执行目录：`D:/My/MO-Harness`；Windows PowerShell，项目 `.venv/Scripts/python.exe`。
- 当前最新 progress 仍为 [0105](../progress/0105-2026-11-10-V2-03-file-checkpoints-p0.md)。本次是同一后台模块内的审查和定向验证，不新增 progress，不将 V2-04 标记为 P0。
- HEAD：`e1ffc7f31d63d6141acb747b0166fba08ef246f0`。Worker 与 Session／Transcript 接线尚有未提交内容；未执行 Git 写操作。

## 审查范围和结论

核对 0010 迁移及登记清单、`storage/worker_store.py`、`tasks/worker.py`、Session／Transcript 改动，并沿实际消费者核对 TaskService、配置采集、受管理执行、恢复与 Hook／进程收尾。没有全量检测。

实际链路为 TaskService 显式登记／提交 → Worker 固定配置复核 → 条件领取 → OwnedDatabase／受保护转录 → Session.start／send → 已确认结果及后置记录 → 清理 → WorkerOwner.finish。主 Provider 和压缩调用消费同一预算包装器。普通完成保存 paused；未确认调用、文件、后置或 Hook 事实以及清理失败保留 needs_review／旧执行槽。人工审批器等待明确回答，不制造拒绝或同意；Bash、Judge、Task 在首批 Worker 中不开放。

本次未发现需要先修改业务源码才能继续接 Supervisor 的问题。此结论仅覆盖审查范围与下面的受控场景，不是全部后台安全、并发或平台验收。

## 最少新增证据

测试文件：`tests/v2/test_background_worker.py`，三个非参数化场景；不重跑旧模块。真实使用 Worker.run_one、Session、内置 Write、SQLite、转录及文件检查点；替换网络 Provider，隔离配置、假密钥，关闭 MCP／外部 Hook 及无关 Skill／命令发现。

1. 主路径：显式登记和提交后执行真实 Write；确认原会话身份、两次请求及 Token 结算、结果消息配对、工具成功、写后文件事实、后置完成以及 paused／background_turn_finished，重开数据库核对。验证模型可见工具不含 Bash、Judge、Task。
2. 失效提交：事务中改变执行身份使提交前复核失败，整个事务回滚；随后使租约过期，转录和迟到结果提交被拒绝，执行槽仍保留，其他任务不能越过旧记录领取。该场景有独立价值，不能由主路径或取消场景替代。
3. 待审批取消：从真实默认权限进入人工审批等待，观察持久请求后通过 request_cancel 保存取消意图；Worker 不执行 Write，审批保持没有回答，调用仍为 proposed，任务转 needs_review，取消观察已记录而执行槽未释放。

## 命令、失败及实际结果

首次执行前确认 `.local/test-tmp/worker-20261113-a` 不存在：

```powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_worker.py -q -p no:cacheprovider --basetemp=.local/test-tmp/worker-20261113-a
```

- 默认沙箱：三个 setup 均在创建 basetemp 时触发 `PermissionError: [WinError 5]`，结果 **3 errors in 0.45s**，退出 1；业务场景尚未执行。
- 同一命令获准提升后：**2 failed, 1 passed in 0.64s**，退出 1。失效身份场景已通过；另两项是测试替身错误地按网络层 `function.name` 读取内部工具定义，触发 `KeyError: 'function'`，并非业务失败。实际内部定义由 Tool.spec 返回顶层 name。
- 仅修改测试替身，改读顶层 name；不修改业务源码。确认新的 basetemp 不存在后，仅重跑两项失败场景：

```powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_worker.py::test_worker_runs_real_session_and_persists_paused_turn tests/v2/test_background_worker.py::test_cancel_waiting_approval_keeps_unanswered_fact_and_review_slot -q -p no:cacheprovider --basetemp=.local/test-tmp/worker-20261113-b
```

实际 **2 passed in 1.54s**，退出 0。结合上一轮独立通过的失效身份场景，三个场景均已获得通过证据；没有伪称一次完整运行得到 3 passed，也未重复运行已经通过且未受测试修正影响的场景。原始执行输出保留于当前聊天工具记录。

运行结束并记录结果后，仅清理上述两处本次临时目录。默认沙箱读取被拒绝，获准提升后核对绝对路径均在项目 `.local/test-tmp/` 内、目录链和全部子项没有 ReparsePoint，再使用 PowerShell `Remove-Item -LiteralPath` 删除；未清理其他任务目录或改写历史执行证据。

## 边界与下一步

这是同进程真实 Worker 后端接线，未执行 Worker.main 的独立进程锁竞争，也未证明观察进程退出、Supervisor 双启动、子进程异常退出／进程树收敛、真实 Provider／MCP、外部 Hook 或其他平台。审批回答与人工核对入口仍未接通；本次未放宽首批工具限制。没有新增或修改业务实现、SQL、工程配置或依赖；测试临时配置仅位于指定 basetemp。

继续按 [V2-04](../stages/V2-04.md) 接入显式单任务 Supervisor；复用现有 Worker，不复制 Session 循环。业务代码由用户落盘后再核对及按独立进程的实际风险补证。本次代码交付与单次定向验证均不单独形成项目里程碑。
