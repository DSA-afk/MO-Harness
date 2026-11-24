# 0117 单条后台复核的独立执行与父轮接续

- 日期与阶段　2026-11-21，V2-05A。Supervisor 启动的单调用 isolated review 已完成本机 Windows 受控验收。V2-05A 整体未达 P0。
- 上一条　[0116 后台复核子任务的登记、结果提交与中断核对](0116-2026-11-21-V2-05A-persistent-review-child-verified.md)。
- 工作区　`D:/My/MO-Harness`，分支 `main`，基准 `d08146d`。本次业务实现、测试及记录未提交。

## 项目进度

| 模块 | 当前成熟度与证据 | 待完成 |
| --- | --- | --- |
| V1 与基础安全 | V1-00～09 已完成冻结源码对照，未运行 V1 测试。Windows 固定执行身份、进程锁及 Job 已被真实 Worker 消费 | 完整 OS／网络隔离及其他平台 |
| 任务、事件与受管理轮次 | 本机持久层和既有受管理后端 P0 路径已接入。子结果、关槽、父唤醒同事务，原工具回复与调用配对 | 真实 Provider／MCP 与完整控制面 |
| 中断恢复、回退与产物 | 既有后端 P0。串行委派在干净等待点可接续，未知子请求保留核对槽，跨父尝试 JSON 验收已验证 | 显式未知核对、回退 UI 与断电验证 |
| 后台调度与任务 API | Windows 单机 CLI 本轮验证了父、子、恢复父三个执行身份及独占槽；既有 CLI／Web 能力见 0116 | V2-04 整体验收、Web 子任务呈现 |
| 子 Agent 与工作流增强 | 单条 isolated review 已可独立领取、受根额度约束、响应根取消、返回原父轮。多工具批次和直接 Worker 默认沿用进程内路径 | V2-05A 整体未达 P0，Fork、嵌套、并发和工作区策略待实施，V2-05B 未启动 |
| 上下文与请求控制、隔离与整体验收 | V2-06 未达 P0，已有持久预算和模型设置。V2-07 综合隔离验收、V2-08 平台验收未完成 | 重试、熔断、网络与跨平台实测 |
| V3／V4 | 未启动 | 按版本设计接续 |

## 关键验证

使用项目 venv 的 `python -B -X utf8 -m pytest`、`-q --tb=short -p no:cacheprovider` 及每次新的项目临时目录。首次沙箱运行在创建 pytest 临时目录时遇到 WinError 5。首次进入业务用例后正常和强制退出通过，取消场景暴露 Supervisor 再次迁移已核对父状态的问题；已改为按同一子 token 幂等核对。

- [独立进程用例](../../tests/v2/test_background_supervisor.py)的 `test_managed_review_task_in_independent_worker` 三个场景和 `test_restart_from_released_review_slot` 两个场景，加上[未知副作用恢复回归](../../tests/v2/test_session_recovery.py)的 `test_resume_stops_after_process_dies_with_unconfirmed_side_effect`，共 **6 passed in 22.16s**。数据库与转录位于 `.local/test-tmp/review-handoff-b74d24653d39424681d409c57f710986/`。
- 正常路径在请求到达时用独立连接读取执行槽。子请求期间父为 waiting_children、父槽已关；恢复请求期间子槽已关、新父槽独占。三个 worker_id 不同。原目标只出现一次，UserPromptSubmit、PostToolUse 各返回一次。三次请求累计结算 75 Token。
- 子领取前取消，原调用取消且无结果引用。子请求在途取消或强制退出，父子均为 needs_review，未释放未知子槽，无第三次请求。新 Supervisor 从干净等待点接回时，首次父尝试写下的 JSON 在恢复父尝试中验收成功。
- 子模型发送前增加装配后的配置复核后，单独复跑正常场景 **1 passed in 4.72s**，目录为 `.local/test-tmp/review-handoff-f47b492dc4b349498ebc30322b66fb7b/`。模型响应来自受控本地 HTTP/SSE，未运行全量测试。

## 唯一下一步

按 [V2 子 Agent 设计](../V2-能力完善开发文档.md)接入单个 Fork 子任务的已完成历史边界及权限交集，复用本次已验证的调度交接。
