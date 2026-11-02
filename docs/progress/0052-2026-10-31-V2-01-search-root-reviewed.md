# 0052：搜索起点修复验证完成，编辑路径规则继续补齐

- 日期：2026-10-31。
- 当前版本／阶段：V2，V2-01 进行中。
- 当前模块：统一路径处理与策略补齐。
- 里程碑：默认搜索目标及凭证目录边界修复已完成定向验证；编辑路径规则修复待用户实现。
- 上一条：[0051](0051-2026-10-31-V2-01-unified-paths-reviewed.md)。

## 完整当前状态

- V1-00～09 的历史源码对照结论保留；V2-00 按 ADR-0010 调整后的范围收尾，不要求 MO V1 独立归档。V2-01 已完成 Windows 凭证路径分隔符修复、统一路径入口重构，以及本次搜索起点修复。整个阶段未完成，V3/V4 未启动。
- 用户已在 permissions.py 写入上一轮补丁：Glob/Grep 空路径按 `.` 检查；secret-files 正则覆盖 `.ssh`、`.gnupg`、`.aws` 目录本身和内部路径。Read 的缺省目标语义、规则顺序、权限模式与协议字段保持原值。
- 本轮只直接更新一条过期源码说明注释，写入前后 AST 一致；未代写编辑路径业务补丁。新增测试和本进度及日志属于持续授权范围。工作区没有 `.git`，无提交或 Git 操作。
- Web/桌面展示保留 0049/0050 的状态和验证边界，本轮未操作或修改；真实模型/工具/审批链路仍未验收。
- 下一处缺口：Write/Edit 的 DenyRule.path 仍只检查原始 file_path 文本。Windows 原生分隔符、相对路径落到受限目录、仅以绝对目标声明的规则存在漏检。冻结原版 agentforge_harness/permissions.py 的对应分支也是仅匹配原始文本；下一步属于 V2 行为修复，不是纯重构或性能优化。

## 关键验证

执行目录 `D:/My/MO-Harness`；Windows，项目 `.venv/Scripts/python.exe`。设置 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，使用 `python -B -m pytest -q --tb=short -p no:cacheprovider`，未运行全量测试。

| 范围与命令参数 | 预期 | 实际 | 日志 |
| --- | --- | --- | --- |
| `--basetemp=D:/My/MO-Harness/.local/test-tmp/v201-search-root-after-20261031-r1/tmp tests/v2/test_search_path_policy.py tests/v2/test_permission_path_forms.py tests/unit/test_permissions.py` | 搜索起点新策略与原权限行为通过 | **148 passed in 0.66s**，退出 0 | [搜索起点修复后](../evidence/2026-10-31-V2-01-search-root-after.txt) |
| `--basetemp=D:/My/MO-Harness/.local/test-tmp/v201-edit-path-before-20261031-r1/tmp tests/v2/test_edit_path_policy.py`（新增相对规则用例之前） | 复现编辑路径漏检，保留正常对照 | **10 failed, 6 passed in 0.20s**，退出 1 | [编辑路径修复前](../evidence/2026-10-31-V2-01-edit-path-before.txt) |
| `--basetemp=D:/My/MO-Harness/.local/test-tmp/v201-edit-relative-before-20261031-r1/tmp tests/v2/test_edit_path_policy.py::test_custom_relative_rule_accepts_native_separators` | 补充证明相对路径锚定规则的分隔符缺口 | **2 failed in 0.11s**，退出 1 | [相对规则修复前](../evidence/2026-10-31-V2-01-edit-relative-before.txt) |

- [test_edit_path_policy.py](../../tests/v2/test_edit_path_policy.py) 现有 18 项用例，本轮分两次运行合计 12 失败、6 通过。覆盖两种编辑工具的原生路径、cwd 内目标、父目录组件、自定义绝对／相对规则、原始文本兼容、输入不被改写及相似目录名。失败断言保留，未改成 skip/xfail。
- 新测试只构造临时路径并调用权限判断，没有写入业务文件或读取真实凭证，也未启动模型、Shell 或 MCP。
- 日志保存并校验复制前后 SHA-256 一致；核对三个本次测试目录的绝对路径、祖先和子项无链接后，仅清理这三个目录。普通沙箱无法创建测试目录，重试在自动批准的权限范围内完成；初次失败未启动 pytest。

## 未完成与唯一下一步

用户写入聊天中提供的 `Permissions.denied` 编辑路径补丁：保留原始文本检查，补充按本平台解释的路径文本及解析后实际目标检查；随后审查实际文件并运行对应定向回归。本轮未将待实现业务代码保存到文档。

普通目录递归搜索的候选文件授权、读取路径原始／解析形式的完整策略、真实链接／目录联接／UNC／盘符验收、Hook 最终输入及合并顺序、跨平台进程清理继续待办。未修复或重跑 0046 的其他失败，不宣称应用层路径规则等于完整隔离。
