# 0114 后台任务接入独立完成 Hook

- **日期与阶段**　2026-11-21，V2-04 后台执行与任务控制入口。
- **里程碑**　单 JSON 产物验收接入 `before_task_complete`。Windows 本机的后台 HTTP 提交、独立 Supervisor／Worker 执行及持久结果回读通过受控验证。
- **上一条**　[0113](0113-2026-11-18-V2-04-json-artifact-acceptance.md)。

## 项目进度

V1-00～09 保留冻结源码对照证据，未运行 V1 测试。V2-00～03 沿用既有局部验收口径。V2 全局未达 P0，V3／V4 未启动。

| 核心模块 | 当前成熟度与证据 | 待接续 |
| --- | --- | --- |
| 基础安全与进程 | 既有执行锁、固定身份及 Windows Job 证据。本批覆盖任务完成 Hook 的进程与超时路径 | 完整 OS／网络隔离及跨平台 |
| 本机任务与事件存储 | CLI／Web 已消费任务事实。单次执行的 Hook 结论、产物证据与最终状态可回读 | 生产升级及完整控制面 |
| 受管理轮次与工具执行 | 既有后端 P0。沿用 Write 审批及受控模型轮次证据 | 真实 Provider／MCP 及完整交互 |
| 中断恢复、文件回退与产物 | 既有后端 P0。最终收尾复核 JSON 哈希，超时保留未知事实和执行槽 | 显式未知核对、回退 UI、断电及跨平台 |
| 后台调度与任务 API | Windows 单机受控最小链路已接通提交、启动、审批、观察、取消和单 JSON 验收。Hook 放行、拒绝及超时均有真实独立进程证据 | V2-04 整阶段、真实外部环境及完整控制面待验 |
| 子 Agent 与工作流增强 | V2 增强未启动 | V2-05A 首条持久子 Agent 结果交付链 |
| 上下文与请求控制增强 | V2-06 未达 P0。沿用 1M／800k、持久预算及模型设置证据 | 重试、熔断和指标闭环 |
| 完整隔离、网络与验收 | 本机基础边界与单 JSON 验收证据 | V2-07 隔离、网络及产物综合验收 |
| 综合运行与平台验收 | V2-08 未启动 | 长任务、其他平台及真实环境联调 |

## 本批关键证据

- Worker 在轮次结束后按当前执行身份核对产物及未收敛事实，等待已配置的完成 Hook。SessionEnd 和资源清理结束后，Worker 在收尾事务内复查文件，再与 Hook 结论一并保存。明确拒绝保持 `paused`。结果未知进入 `needs_review` 并保留执行槽。
- 在 `D:/My/MO-Harness` 使用项目 venv 执行下列定向用例。仓库 `.local/test-tmp` 的子目录创建被当前进程权限拒绝，改用本聊天可写临时目录。实际 **5 passed in 17.90s**。

  ```powershell
  & '.venv/Scripts/python.exe' -B -X utf8 -m pytest 'tests/v2/test_background_api.py::test_http_background_completion_hook' 'tests/v2/test_background_api.py::test_http_json_artifact_acceptance[valid]' -q -p no:cacheprovider --basetemp='<本次可写临时目录>'
  ```

- [后台 HTTP 用例](../../tests/v2/test_background_api.py)从实际 ASGI 路由提交，以 Windows 独立 Supervisor／Worker 和受控本机 HTTP／SSE Provider 执行。验证 Hook 放行、异步配置的 Hook 拒绝、SessionEnd 改写产物、超时保留未知执行槽，以及无 Hook 时的有效 JSON。核对退出码、任务状态及对应 attempt 的 Hook 和验收事件。
- HEAD `5d1d614`，本轮工作区未提交。沿用 0113 的浏览器证据，本批未重跑浏览器、真实远程 Provider、MCP 或其他平台。

## 唯一下一步

按 [V2 总体阶段计划](../V2-能力完善开发文档.md#12-实施顺序与阶段验收)进入 V2-05A 的首条受管理子 Agent 链路。先核对现有 Task 消费者与父任务的预算、取消和结果落盘依赖，再确定第一个可运行切片。
