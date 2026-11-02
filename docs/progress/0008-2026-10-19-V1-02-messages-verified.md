# 0008：V1-01 已完成，V1-02 消息契约已验证

- 记录日期：2026-10-19。
- 当前版本：V1。
- 当前阶段：V1-02：`messages.py`、`events.py`、`config.py` 数据与接口契约。
- 当前模块或小功能：`messages.py` 已验收，准备迁移 `events.py`。
- 里程碑状态：进行中。
- 上一条记录：[0007：V1-00 固定基线与最小工程已完成](0007-2026-10-18-V1-00-complete.md)。

## 项目进度

- V1-00 保持已完成。
- V1-01 `src/mo_harness/core/streaming.py` 已由用户写入并通过文本、推理、交错工具调用、usage、非法参数和 SSE 解析测试，阶段已完成。
- V1-02 `src/mo_harness/core/messages.py` 已由用户写入；除目标包导入路径和不影响行为的格式差异外，其消息、内容块及 OpenAI 转换逻辑与冻结原版一致，针对性契约测试已通过。

## 关键验证

2026-10-19，在 `D:/My/MO-Harness`、Windows、Python 3.12.14 的项目虚拟环境中实际执行：

- `python -B -m pytest -q -p no:cacheprovider tests/unit/test_streaming.py`：`16 passed in 0.04s`。
- `python -B -m pytest -q -p no:cacheprovider tests/unit`：加入消息契约测试后为 `23 passed in 0.07s`。
- `python -m ruff check --no-cache --select E9,F src/mo_harness/core tests/unit`：`All checks passed!`。
- 完整 Ruff 曾仅报告 `tests/unit/test_streaming.py` 的导入分组 `I001`；用户明确将不影响行为的格式问题设为非阻塞项，因此本记录不把它归类为功能缺陷。

## 阻塞与未完成

- 当前无功能阻塞。
- V1-02 的 `events.py` 与 `config.py` 尚未实现或验证。
- 项目尚未初始化 Git，没有提交号或标签。
- 尚未进行真实 Provider、模型、CLI、Web、MCP 或 Jev 验收。

## 下一步

从冻结快照迁移 `agentforge_harness/events.py` 到 `src/mo_harness/core/events.py`，保留事件字段、同步分发顺序、监听器异常传播和审批接口契约，并提供相称的测试与调用关系说明。
