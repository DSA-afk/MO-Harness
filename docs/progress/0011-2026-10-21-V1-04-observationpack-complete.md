# 0011：V1-04 ObservationPack 模块已完成

- 记录日期：2026-10-21。
- 当前版本：V1。
- 当前阶段：V1-04：Session 与工具的基础依赖。
- 当前模块或小功能：ObservationPack 请求副本归档已完成，下一模块为上下文构建与计量。
- 里程碑状态：进行中。
- 上一条记录：[0010：V1-03 Provider 已完成](0010-2026-10-19-V1-03-complete.md)。

## 项目进度

- V1-00、V1-01、V1-02、V1-03 保持已完成。
- 用户已写入空的 `src/mo_harness/context/__init__.py` 和 `src/mo_harness/context/observation_pack.py`，本次完成原版对照及独立模块验收。
- AI 按用户新增的持续授权直接创建 `tests/unit/test_observation_pack.py`：保留冻结原版五项独立测试的场景与业务断言，补充小于、等于、大于大小阈值的三个参数用例。
- 大结果按后续 assistant 消息数计算年龄，仅对严格超过字符阈值的旧工具结果生成请求摘录；稳定归档、完整历史保留及归档失败回退均已验证。
- 测试分工已按 [ADR-0004](../decisions/ADR-0004-ai-authored-tests.md) 同步：AI 可直接编写并执行测试；用户继续负责业务实现、工程配置、依赖环境、基线与 Git。

## 关键验证

2026-10-21，在 `D:/My/MO-Harness`、Windows、项目 `.venv/Scripts/python.exe`（Python 3.12.14）实际执行，以下命令均退出 0：

- `./.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=D:/My/MO-Harness/.pytest-tmp-v104-observation-20261021-r1 tests/unit/test_observation_pack.py`：`8 passed in 0.08s`。
- `./.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=D:/My/MO-Harness/.pytest-tmp-v104-all-20261021-r1 tests/unit`：`58 passed in 0.31s`。
- `./.venv/Scripts/python.exe -B -m ruff check --no-cache --select E9,F src/mo_harness tests/unit`：`All checks passed!`。
- 两个专用临时目录均在执行前确认不存在，测试产物保留在对应目录。
- 冻结 `observation_pack.py` 及原测试文件的字节数与 SHA-256 均与 manifest 一致；仅替换消息模块 import 后，MO 实现的整文件 AST 与冻结原版一致。
- 本次验收的 MO `observation_pack.py` SHA-256：`e68829c6846221d1100d125c000e44669b2cd3ce2ea29a8e1769171cb0e299f2`。AI 未修改 `src/` 下的业务源码。

## 阻塞与未完成

- 当前无 ObservationPack 独立模块阻塞；V1-04 整体尚未完成。
- 原版 `test_session_packs_on_the_third_request_and_archive_is_readable` 依赖 Session 与工具，留待 V1-07 迁移验收；本次未验证真实模型请求中的归档读取或 Session/转录历史保留。
- `context/context.py`、转录、权限、沙箱和 Hook 模块仍未实现或验收；范围见 [V1-04 阶段计划](../stages/V1-04.md)。
- 默认模型等运行资源、真实 API、CLI、Web、MCP 与 Jev 未验收。
- 项目仍未初始化 Git，没有提交号或标签。

## 下一步

由用户将冻结 `agentforge_harness/context.py` 迁移到 `src/mo_harness/context/context.py`，保留原系统提示词、规则加载及 `ContextMeter` 状态语义；实现写入后由 AI 直接编写并执行针对性测试。
