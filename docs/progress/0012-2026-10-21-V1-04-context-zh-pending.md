# 0012：V1-04 上下文模块行为已核对，中文输出待验收

- 记录日期：2026-10-21。
- 当前版本：V1。
- 当前阶段：V1-04：Session 与工具的基础依赖。
- 当前模块或小功能：上下文规则加载与计量已验证，新增中文提示输出契约待用户写入。
- 里程碑状态：待验收。
- 上一条记录：[0011：V1-04 ObservationPack 模块已完成](0011-2026-10-21-V1-04-observationpack-complete.md)。

## 项目进度

- V1-00、V1-01、V1-02、V1-03 保持已完成；V1-04 的 ObservationPack 独立模块已完成，Session 集成仍待 V1-07。
- 用户已写入 `src/mo_harness/context/context.py`。冻结参考文件的字节数及 SHA-256 与 manifest 一致；仅映射 `ModelSpec` import 后，当前整文件 AST 与冻结原版一致。
- AI 按持续授权创建 `tests/unit/test_context.py`，覆盖规则相对导入、递归深度、读取失败、目录顺序和优先级、截断、usage 累计、无 usage、数值异常、floor 状态及压缩阈值。
- 用户明确接受 [ADR-0005 自然语言中文化](../decisions/ADR-0005-chinese-natural-language.md)：系统提示词、生成标题与说明等使用中文，保留指令含义及机器契约。AGENTS、Skill、V1 与 V1-04 计划已同步。
- 中文身份说明与中文标题/环境输出的两项测试已写入，但当前业务文件仍为英文，尚未通过；AI 在聊天提供替换代码，未直接改写业务文件。

## 关键验证

2026-10-21，在 `D:/My/MO-Harness`、Windows、项目 `.venv/Scripts/python.exe`（Python 3.12.14）实际执行：

- `./.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=D:/My/MO-Harness/.pytest-tmp-v104-context-zh-20261021-r1 tests/unit/test_context.py`：`2 failed, 22 passed in 0.31s`，退出码 1。
- 设置进程内 `PYTHONIOENCODING=utf-8` 后执行 `./.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=D:/My/MO-Harness/.pytest-tmp-v104-context-all-20261021-r1 tests/unit`：`2 failed, 80 passed in 0.71s`，退出码 1。
- 两处失败均是当前英文输出尚未符合 ADR-0005 的中文契约，分别位于 `test_system_prompt_uses_chinese_sections_and_keeps_dynamic_values` 与 `test_chinese_identity_precedes_inherited_claude_rules`。未删除、跳过或放宽断言。
- `./.venv/Scripts/python.exe -B -m ruff check --no-cache --select E9,F src/mo_harness tests/unit`：`All checks passed!`，退出码 0。
- 两个测试临时目录均在运行前确认不存在，产物保留在对应目录。首次模块测试的中文诊断显示乱码；全量运行指定 UTF-8 后已明确显示失败输入和断言，未改变业务逻辑。
- 当前英文版 MO `context.py` SHA-256：`7062f72fd5de1ce74100397efd1774d523f05f920369cc6d68c4533060104b0f`。本次 AI 未修改 `src/` 下的业务源码。

## 阻塞与未完成

- 上下文模块尚未最终验收：`HARNESS_PROMPT` 与 `build_system_prompt` 的中文替换仍待用户写入。
- V1-04 的转录、权限、沙箱和 Hook 尚未实现或验收。其他已迁移模块中已有英文归档说明与解释性错误文案待按 ADR-0005 分批核对，不代表全库中文化已完成。
- 原版 Session/工具集成、真实模型效果、默认模型等运行资源、CLI、Web、MCP 与 Jev 未验收。
- 项目仍未初始化 Git，没有提交号或标签。

## 下一步

由用户将聊天提供的中文 `HARNESS_PROMPT` 与 `build_system_prompt` 替换到 `src/mo_harness/context/context.py`，再由 AI 复核仅为已接受的语言差异并重跑上下文测试、全部单元测试和功能 Ruff；通过后再进入转录模块。
