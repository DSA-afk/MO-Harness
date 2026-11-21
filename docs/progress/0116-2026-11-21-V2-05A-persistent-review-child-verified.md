# 0116 后台复核子任务的登记、结果提交与中断核对

- **日期与阶段**　2026-11-21，V2-05A 子 Agent 与工作流增强。
- **里程碑**　后台 CLI 下的串行 `review` 已能通过 SQLite 追踪父子任务，并在独立 Worker 返回、取消或被强制终止后得到可核对的状态。该小功能已完成，V2-05A 整体未达 P0。
- **上一条**　[0115](0115-2026-11-21-V2-05A-managed-agent-result-verified.md)。

## 项目进度

V1-00～09 已完成冻结源码对照，未运行 V1 测试。V2 全局未达 P0，V3／V4 未启动。未涉及模块沿用上一条记录的证据。

| 核心模块 | 成熟度及证据 | 待接续 |
| --- | --- | --- |
| 基础安全与进程 | 本机执行锁、固定身份和 Windows Job 已由独立进程验证 | 完整 OS／网络隔离与跨平台 |
| 本机任务与事件存储 | CLI／Web 消费持久任务事实。本次 CLI 增加子任务、会话、尝试与结果引用 | 生产升级及完整控制面 |
| 受管理轮次与工具执行 | 既有后端 P0，父模型继续前可另开连接读到已提交的父工具结果与子终态 | 真实 Provider／MCP 及完整交互 |
| 中断恢复、文件回退与产物 | 既有后端 P0，复用文件核对、单 JSON 验收与完成 Hook。新增在途子复核中断证据 | 显式未知核对、回退 UI 及断电验证 |
| 后台调度与任务 API | Windows 单机受控链路已覆盖提交、启动、审批、观察、取消及单 JSON 验收 | V2-04 整阶段、完整控制面 |
| 子 Agent 与工作流增强 | 未达 P0。固定 isolated 复核已有持久父子关系、独立转录、结果提交及中断核对，共用父执行槽 | 等待与唤醒、Fork、并发、工作区策略及 V2-05B |
| 上下文与请求控制增强 | V2-06 未达 P0，沿用持久预算与模型设置证据 | 重试、熔断及指标 |
| 完整隔离、网络与验收 | 本机基础边界与单 JSON 验收已有证据 | V2-07 综合验收 |
| 综合运行与平台验收 | V2-08 未启动 | 长任务、其他平台和真实环境联调 |

## 关键验证

在 `D:/My/MO-Harness` 使用项目 venv 执行[独立进程用例](../../tests/v2/test_background_supervisor.py#L482)，经实际 CLI、Windows Supervisor／Worker、本地受控 HTTP／SSE 和 SQLite。工作区 HEAD 为 `5d1d614`，本批未提交。

```powershell
& '.venv/Scripts/python.exe' -B -X utf8 -m pytest 'tests/v2/test_background_supervisor.py::test_managed_review_task_in_independent_worker' -q --tb=short -p no:cacheprovider --basetemp=$caseDir
```

首次运行在临时目录创建时遇到 WinError 5，未进入业务用例。以新的项目临时子目录运行后得到 **3 passed in 9.43s**，随后只读核对三个测试库。

| 场景 | SQLite 与调用方可见结果 |
| --- | --- |
| 正常交付 | 第三次模型请求抵达时，独立连接已可读到子任务 `succeeded`，子事件与父工具结果共享 `result_ref`。父任务最终 `paused`，3 次请求共结算 75 Token。 |
| 在途取消 | Worker 将未确认子任务及父任务转入 `needs_review`。工具仍为 `running`，结果引用为空，执行槽未关闭。 |
| 在途强制结束测试 Worker | Supervisor 凭固定启动身份与锁核对同一父尝试。父子同为 `needs_review`，无取消确认或已保存结果。两种中断均只发出 2 次请求，账本保留 1,000,025 Token，含未结算预留。 |

[子任务存储](../../src/mo_harness/storage/managed_child_store.py)使用两个短事务边界：发请求前登记身份，交付父轮前随父工具结果提交子终态。JSONL 文件由 Worker 在事务外写入。未验证远程 Provider、其他平台及 Web 子任务展示。

## 唯一下一步

按[队列与额度设计](../V2-能力完善开发文档.md#63-队列与额度)，将这条已持久化的委派接到 `waiting_children`，实现父任务让出执行槽、子任务取得执行权、结果提交后幂等唤醒父任务。
