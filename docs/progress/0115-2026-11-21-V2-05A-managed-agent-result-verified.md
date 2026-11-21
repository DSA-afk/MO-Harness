# 0115 后台 Task 子 Agent 结果交付通过独立进程验证

- **日期与阶段**　2026-11-21，V2-05A 子 Agent 与工作流增强。
- **里程碑**　第一条串行 `isolated` 复核链路已落盘，Windows 本机独立 Supervisor／Worker 的结果交付和在途取消通过受控验证。V2-05A 整体尚未验收。
- **上一条**　[0114](0114-2026-11-21-V2-04-completion-hook-verified.md)。

## 项目进度

V1-00～09 保留冻结源码对照证据，未运行 V1 测试。V2 全局未达 P0，V3／V4 未启动。

| 核心模块 | 当前成熟度与证据 | 待接续 |
| --- | --- | --- |
| 基础安全与进程 | 沿用执行锁、固定执行身份、Windows Job 与任务完成 Hook 的本机进程证据 | 完整 OS／网络隔离及跨平台 |
| 本机任务与事件存储 | CLI／Web 已消费任务事实。受管理 `Task` 的子会话身份、父 attempt 和结果引用可从任务事件关联 | 生产升级及完整控制面 |
| 受管理轮次与工具执行 | 既有后端 P0。新增子结果先在 SQLite 提交、再交付父模型的独立进程证据 | 真实 Provider／MCP 及完整交互 |
| 中断恢复、文件回退与产物 | 既有后端 P0。沿用文件核对、单 JSON 产物和完成 Hook 证据。子请求在途取消保留未确认调用 | 显式未知核对、回退 UI、断电及跨平台 |
| 后台调度与任务 API | Windows 单机受控最小链路已接通提交、启动、审批、观察、取消及单 JSON 验收。CLI 入口新增串行子复核路径 | V2-04 整阶段、真实外部环境及完整控制面 |
| 子 Agent 与工作流增强 | 模块未达 P0。固定 `review` 可经后台 `Task` 独立请求、保存结果和子转录、回到父轮，共用父任务持久额度 | 持久子任务与等待关系、Fork、并发及工作区策略，V2-05B 工作流 |
| 上下文与请求控制增强 | V2-06 未达 P0。沿用 1M／800k、持久预算及模型设置证据 | 重试、熔断和指标闭环 |
| 完整隔离、网络与验收 | 本机基础边界与单 JSON 验收证据 | V2-07 隔离、网络及产物综合验收 |
| 综合运行与平台验收 | V2-08 未启动 | 长任务、其他平台及真实环境联调 |

## 本批关键证据

- [后台 `Task`](../../src/mo_harness/tasks/managed_agent.py) 从已授权的 `running` 调用创建独立子会话标识，保存父子关联事件和独立 JSONL 转录。程序校验复核响应后复用 `record_tool_result()`，再按原调用 ID 交付父轮。单次委派仅向子模型发送本次 `prompt`，共用父 Worker 的请求、Token 和时限。
- [独立进程用例](../../tests/v2/test_background_supervisor.py#L481) 通过实际 CLI 提交及 Windows Supervisor／Worker，模型端点为受控本机 HTTP／SSE。交付场景在父模型收到结果的请求抵达时，用另一 SQLite 连接读到同一已提交结果，并核对调用 ID、attempt、子转录和三次请求记账。取消场景在第二次请求等待响应时调用持久取消命令，确认 Worker 退出、无第三次模型请求、子调用仍为 `running` 且未保存结果，父任务进入 `needs_review`，执行槽和子请求预留 Token 均保留。
- 在 `D:/My/MO-Harness` 使用项目 venv 执行。`.local/test-tmp` 拒绝创建子目录，首次调用在夹具准备阶段报错，改用两个独立的系统临时目录。定向结果分别为 **2 passed in 6.56s** 和 **1 passed in 3.06s**。后者覆盖同一 HTTP 夹具的默认 Write／JSON 产物验收路径。

  ```powershell
  & '.venv/Scripts/python.exe' -B -X utf8 -m pytest 'tests/v2/test_background_supervisor.py::test_managed_review_task_in_independent_worker' -q -p no:cacheprovider --basetemp='<本次系统临时目录>'
  & '.venv/Scripts/python.exe' -B -X utf8 -m pytest 'tests/v2/test_background_api.py::test_http_json_artifact_acceptance[valid]' -q -p no:cacheprovider --basetemp='<另一系统临时目录>'
  ```

- HEAD `5d1d614`，本轮工作区未提交。独立进程证据覆盖 CLI 与本机受控 Provider。Web 子 Agent 专用展示、真实远程 Provider、MCP 和其他平台尚未验证。

## 唯一下一步

按 [V2 队列与额度设计](../V2-能力完善开发文档.md#63-队列与额度)，将这条 `Task` 委派接入持久父子任务与等待关系。先沿实际任务入口解决父任务等待时的执行槽释放和结果关联，再以同一条 `review` 链路检验父任务继续条件。
