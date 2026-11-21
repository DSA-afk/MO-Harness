# 0113 工作台后台任务接入单 JSON 产物验收

- **日期与阶段**　2026-11-18，V2-04 后台执行与任务控制入口。
- **里程碑**　工作台可声明一个必需 JSON 产物。Windows 本机通过真实浏览器及独立 Supervisor／Worker 验证提交、Write 审批、文件核验与成功状态的落盘和回读，Provider 为本机受控 HTTP／SSE。
- **上一条**　[0112](0112-2026-11-17-V2-web-model-settings-verified.md)。

## 项目进度

V1-00～09 保留冻结源码对照证据，未运行 V1 测试。V2-00～03 沿用此前的局部验收口径。V2 全局未达 P0，V3／V4 未启动。

| 核心模块 | 当前成熟度与证据 | 待接续 |
| --- | --- | --- |
| 基础安全与进程 | 固定身份、执行锁及 Windows Job 既有证据。本批核实两个进程的成功退出码 | 完整 OS／网络隔离及跨平台 |
| 本机任务与事件存储 | CLI／Web 已消费任务事实。原提交事件固定验收路径，经定向核实重试及条件冲突 | 生产升级及完整控制面 |
| 受管理轮次与工具执行 | 既有后端 P0。本批浏览器再次观察到 Write 审批和持久轮次结果 | 真实 Provider／MCP 及完整交互 |
| 中断恢复、文件回退与产物 | 既有后端 P0。单 JSON 验收复用已确认的文件写入和内容哈希 | 显式未知核对、回退 UI、断电及跨平台 |
| 后台调度与任务 API | Windows 受控 Web 最小链路新增 JSON 验收。提交、启动、回读、审批和取消复用既有证据 | V2-04 整体待验收，独立任务完成 Hook 和真实外部环境尚未接通 |
| 子 Agent 与工作流增强 | V2 增强未启动 | 首条持久子 Agent 执行和结果交付 |
| 上下文与请求控制增强 | V2-06 未达 P0。既有 1M／800k、持久预算及页面模型设置证据沿用 | 重试、熔断和指标闭环 |
| 完整隔离、网络与验收 | 本机基础边界与单 JSON 证据 | V2-07 隔离、网络及产物综合验收 |
| 综合运行与平台验收 | V2-08 未启动 | 长任务、其他平台和真实环境联调 |

## 本批关键证据

- 可选相对路径在提交时固定并参与签名。正常轮次到达安全边界后，程序检查路径、读取权、本次执行确认写入、内容哈希和 UTF-8 JSON。成功状态与证据同事务写入，失败保留原因及 `paused`。未知副作用进入 `needs_review`。
- 在 `D:/My/MO-Harness` 使用项目 venv 执行以下定向选择。当前执行进程在仓库的 `.local/test-tmp` 创建子目录被拒，测试改用本次可写临时目录。实际 **5 passed in 8.67s**。

  ```powershell
  & '.venv/Scripts/python.exe' -B -X utf8 -m pytest 'tests/v2/test_background_api.py::test_http_json_artifact_acceptance' 'tests/v2/test_background_worker.py::test_worker_runs_real_session_and_persists_paused_turn' 'tests/v2/test_background_worker.py::test_lost_owner_rolls_back_transaction_and_refuses_transcript' -q -p no:cacheprovider --basetemp='<本次可写临时目录>'
  ```

- [API 定向测试](../../tests/v2/test_background_api.py)覆盖有效 JSON、同名旧文件、非法 JSON、越界路径和请求键重试。三种产物场景均从 HTTP 提交，由真实独立进程执行，核对退出码及任务事件。另复用两项 Worker 用例核对旧任务及失效执行者。
- Playwright 打开本机隔离工作台 `127.0.0.1:60660`。提交 `../report.json` 得到预期 400，更正为 `report.json` 后启动并批准 Write。页面依次出现“本轮已结束”和“产物验收通过”，刷新后仍显示“任务已验收”。受控 Provider 共两次请求，实际产物内容为 `{"ok":true}`。控制台记录预期 400 及既有 three.min.js 404。
- HEAD `5d1d614`，本轮工作区未提交。未启动或重启实际工作台，未验证真实远程 Provider、MCP 或其他平台。

## 唯一下一步

接续 V2-04 的独立 `before_task_complete` 完成流程，使其可以在业务成功迁移前拒绝完成，并随必需检查保存可追溯结论。首批验收范围为单个 JSON 产物。
