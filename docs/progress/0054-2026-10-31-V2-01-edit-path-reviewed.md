# 0054：编辑路径规则验证完成，凭证路径别名策略待补齐

- 日期：2026-10-31。
- 当前版本／阶段：V2，V2-01 进行中。
- 当前模块：统一路径处理与策略补齐。
- 里程碑：Write/Edit 的 path 规则已完成定向回归；read 规则的解析前路径检查待实现。
- 上一条：[0053](0053-2026-10-31-Web-persistent-sidebar-verified.md)。

## 完整当前状态

- V1-00～09 历史源码对照结论保留；V2-00 按 ADR-0010 调整范围收尾。V2-01 已完成 Windows 凭证分隔符、统一路径入口、搜索起点和本次编辑路径规则修复；整个阶段尚未完成。V3/V4 未启动。
- 用户已在 permissions.py 写入编辑路径补丁：path 规则保留原始文本匹配，并检查本平台路径表示及解析后的目标。规则顺序、输入内容、权限模式保持不变；此前 0052 的 12 项失败均包含在本轮通过范围内。
- read 规则当前仍只检查解析后的目标；当凭证路径名称在链接解析后消失，或自定义规则约束的是解析前的绝对路径时，会漏检。下一步同时检查基于项目目录展开后的未解析路径和实际目标，并保持实际目录归属仍按解析后的目标判断。本轮只提供业务补丁，未写入此行为修改。
- AI 本轮直接写入新增测试及证据／进度，并同步已实现的 path 字段注释；注释写入前后 AST 一致。工作区无 `.git`，无提交或 Git 操作。
- Web/桌面保留 0053 的常驻侧栏与工作区 UI 里程碑和真实模型／工具链路未验收的边界；本轮未操作或修改展示层。

## 关键验证

目录 `D:/My/MO-Harness`；Windows，项目 `.venv/Scripts/python.exe`。设置 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，使用 `python -B -m pytest -q --tb=short -p no:cacheprovider`，只运行直接相关用例。

| 范围与参数 | 预期 | 实际 | 证据 |
| --- | --- | --- | --- |
| `--basetemp=D:/My/MO-Harness/.local/test-tmp/v201-edit-path-after-20261031-r1/tmp tests/v2/test_edit_path_policy.py tests/v2/test_search_path_policy.py tests/v2/test_permission_path_forms.py tests/unit/test_permissions.py` | 编辑路径修复通过，已有权限行为不回退 | **166 passed in 0.75s**，退出 0 | [修复后日志](../evidence/2026-10-31-V2-01-edit-path-after.txt) |
| `--basetemp=D:/My/MO-Harness/.local/test-tmp/v201-read-alias-before-20261031-r1/tmp tests/v2/test_read_path_alias_policy.py` | 复现解析前路径漏检，保留实际目标检查 | **9 failed, 5 passed in 0.21s**，退出 1 | [修复前日志](../evidence/2026-10-31-V2-01-read-alias-before.txt) |

- [新增测试](../../tests/v2/test_read_path_alias_policy.py) 覆盖 Read/Glob/Grep/Write/Edit 的两向路径重定向，以及自定义 read 规则的原生／正斜杠绝对路径。9 项失败为解析前凭证路径 5 项、自定义解析前路径 4 项；5 项解析后凭证目标检查通过。保留输入不被修改的断言，没有 skip/xfail。
- 测试仅替换 Path.resolve 的指定返回值，未创建真实链接、读取凭证或执行文件工具；不代表 Windows 符号链接／目录联接已验收。没有模型、Shell 或 MCP 调用，未运行全量测试。
- 待提供补丁只做内存语法与替换位置检查，未将该检查表述为修复后测试通过。两份日志复制前后 SHA-256 一致；核对绝对路径、祖先及子项无链接后，仅清理本次两个独立测试目录。

## 未完成与唯一下一步

用户写入 `Permissions.denied` 中读取与编辑两个分支的 read 路径候选补丁后，审查实际文件并运行对应回归。待实现代码仅在聊天提供，未存入 docs。

默认项目根本身为链接的路径保留策略、递归搜索候选文件授权、真实链接／目录联接／UNC／盘符、Hook 最终输入和合并顺序、跨平台进程生命周期仍待后续，不将本批规则补齐表述为完整路径隔离或 V2-01 完成。
