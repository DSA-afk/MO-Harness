# 0051：统一路径入口回归完成，搜索起点策略待修复

- 日期：2026-10-31。
- 当前版本／阶段：V2，V2-01 进行中。
- 当前模块：统一路径解析及搜索起点策略。
- 里程碑：统一路径入口的结构重构已审查并通过对应回归；下一批搜索起点行为修复待用户写入。
- 上一条：[0050](0050-2026-10-31-Web-desktop-and-components-polished.md)。

## 完整当前状态

- V1-00～09 的历史源码对照结论保留；V2-00 按 ADR-0010 调整范围收尾，不要求 MO V1 独立归档。V2-01 首批 Windows 分隔符修复已有 0048 的证据，V3/V4 未启动。
- 用户已写入 [paths.py](../../src/mo_harness/security/paths.py)，并在 [permissions.py](../../src/mo_harness/security/permissions.py) 与 [tools/base.py](../../src/mo_harness/tools/base.py) 接入 resolve_path、path_rule_forms、is_within。原先分散的解析、匹配文本与归属判断改为共用函数；本批为结构重构，不据此宣称新增隔离能力或性能收益。
- Web/桌面展示沿用 0049/0050 的授权与验证边界，真实模型/工具/审批链路仍未验收。用户撤回误发的 UI 优化消息，本轮未进行 UI 操作或写入展示文件。
- 下一项已定位：Glob/Grep 实际默认搜索 cwd，权限层空路径却返回 None；凭证正则只匹配目录名后的斜杠，漏掉目录本身。准备的修复仅针对搜索起点，递归候选文件逐项授权仍属后续策略。

## 关键验证

目录 `D:/My/MO-Harness`；Windows 11 / 10.0.22621，项目 `.venv/Scripts/python.exe`，Python 3.12.14 / pytest 9.1.1。两次测试均设置 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，未运行全量。

先验证用户已写入的结构重构，预期保持原有行为：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-unified-paths-20261031-r1/tmp tests/v2/test_permission_path_forms.py tests/unit/test_permissions.py tests/unit/test_tools_base.py tests/unit/test_tools_files.py
```

- 实际 **208 passed in 2.11s**，退出 0；[日志](../evidence/2026-10-31-V2-01-unified-paths-pytest.txt)，SHA-256：52a1ef9928c9dc193de23e9c1e0fc145418f4ec249a41133cab5cac974470426。
- 随后新增 [test_search_path_policy.py](../../tests/v2/test_search_path_policy.py)，覆盖显式凭证目录、缺省路径的自定义拒绝、以凭证目录为 cwd、相似目录名不误拒绝。同步既有 test_read_targets_resolve_relative_absolute_parent_and_home_paths 的 V2 目标：Glob/Grep 空路径应解析到项目目录，Read 仍为 None；原有其他路径断言保留。这是更改目标行为的断言，不代表业务实现已完成。

按新的搜索起点要求复现修复前失败：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-search-root-before-20261031-r1/tmp tests/v2/test_search_path_policy.py tests/unit/test_permissions.py::test_read_targets_resolve_relative_absolute_parent_and_home_paths
```

- 实际 **18 failed, 7 passed in 0.36s**，退出 1；[日志](../evidence/2026-10-31-V2-01-search-root-before.txt)，SHA-256：2465a5b6bddaaf1d3cda5fc74d92258e53235ef5e70c27c2be4e1de7f0e95780。
- 18 个失败为凭证目录本身 6、缺省路径自定义拒绝 6、凭证目录下缺省搜索 4、旧私有方法按新默认目标断言 2。未将失败转为 skip/xfail。208 通过发生在这次策略断言调整之前，不能表示当前新增目标已通过。
- 两次日志保存后，核对绝对路径、祖先和子项无链接，仅清理各自测试产物。测试没有读取真实凭证、调用模型、启动 Shell/MCP 或改动用户文件。
- 本轮仅写测试及协作文档。对运行前后 55 份 src/工程文件只读哈希比较，路径相关业务文件均未改变；index.html 出现本轮工具之外的变化，未覆盖或推断其作者/完成状态。工作区仍未初始化 Git，无提交或 Git 写操作。

## 未完成与下一步

用户写入聊天中的搜索起点补丁后，审查实际代码并运行对应路径/权限回归。该补丁包括默认搜索目标与凭证目录正则边界两个变化，不宣称完整 V2-01 已完成。

普通目录递归搜索中的敏感子目录及候选文件授权、链接/UNC/盘符等完整路径策略，Hook 最终输入校验/顺序、跨平台进程清理、真实平台隔离及模型集成继续待办；0046 的其他失败本轮未修复或重跑。
