# 0055：凭证路径两端检查通过，递归搜索候选检查待实现

- 日期：2026-10-31。
- 当前版本／阶段：V2，V2-01 进行中。
- 当前模块：路径策略及搜索候选检查。
- 里程碑：显式输入的凭证路径解析前后检查已通过定向回归；搜索候选遗漏已在临时文件上复现。
- 上一条：[0054](0054-2026-10-31-V2-01-edit-path-reviewed.md)。

## 完整当前状态

- V1-00～09 历史源码对照结论保留，V2-00 按 ADR-0010 调整范围收尾。V2-01 已完成凭证路径分隔符、统一路径入口、搜索起点、编辑路径规则，以及本次显式输入的凭证路径两端检查。整个阶段尚未完成；V3/V4 未启动。
- 用户已在 permissions.py 写入上一轮两处补丁：read 规则同时检查基于项目目录展开的未解析路径及解析后目标，覆盖读取和编辑工具。目录归属仍按解析目标判断；0054 的 9 项失败已在本轮回归范围内通过。
- 当前 Session 仅授权搜索起点，Glob/Grep 没有逐候选检查。临时文件复现了受限子目录的内容读取／路径输出，以及 Glob 的 ../ 模式返回起点之外文件。冻结原版 files.py 同样直接遍历并读取候选；下一批是 V2 行为修复。
- 下一批内部职责与语义已补充到 [V2-01](../stages/V2-01.md)：Permissions 判断强制拒绝和搜索起点边界，Session 经 ToolContext 注入候选检查器，Glob/Grep 在候选读取／输出前调用。保留外部起点单次审批；检查器缺失或失败不能放行；被过滤时显示不含受限路径名称的说明。业务补丁仅在聊天提供，尚未落盘。
- 本轮 AI 仅写入测试、证据及协作文档，没有修改业务源码。工作区无 `.git`，未提交或推送。Web/桌面保持 0053 的 UI 里程碑与真实模型／工具链路未验收边界，本轮未操作展示层。

## 关键验证

目录 `D:/My/MO-Harness`；Windows，项目 Python 3.12.14／pytest 9.1.1。设置 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`；使用 `python -B -m pytest -q --tb=short -p no:cacheprovider`。仅运行直接相关测试。

| 范围与参数 | 预期 | 实际 | 证据 |
| --- | --- | --- | --- |
| `--basetemp=D:/My/MO-Harness/.local/test-tmp/v201-read-alias-after-20261031-r1/tmp tests/v2/test_read_path_alias_policy.py tests/v2/test_edit_path_policy.py tests/v2/test_search_path_policy.py tests/v2/test_permission_path_forms.py tests/unit/test_permissions.py` | 凭证路径两端检查与既有权限回归通过 | **180 passed in 0.97s**，退出 0 | [修复后](../evidence/2026-10-31-V2-01-read-alias-after.txt) |
| `--basetemp=D:/My/MO-Harness/.local/test-tmp/v201-search-candidates-before-20261031-r1/tmp tests/v2/test_search_candidate_policy.py` | 复现候选检查遗漏，保留单次审批正常对照 | **8 failed, 2 passed in 0.49s**，退出 1 | [修复前](../evidence/2026-10-31-V2-01-search-candidates-before.txt) |

- [新增测试](../../tests/v2/test_search_candidate_policy.py) 使用真实 Session 工具入口、Glob/Grep 和临时普通文本；假模型禁止调用，Hook 返回固定空结果，不启动外部进程。覆盖内置／自定义拒绝子目录、打开文件前检查、Glob 越界模式、外部起点单次审批、检查器缺失和异常。没有读取真实凭证、模型请求或真实用户审批。
- 8 项失败为受限候选 4、Glob 越界 1、检查器缺失 2、检查异常 1；2 项单次审批对照通过。没有 skip/xfail 或放宽断言。
- [文件工具单元测试夹具](../../tests/unit/test_tools_files.py) 已准备延迟绑定真实 Permissions 候选检查回调，原有断言全部保留；本轮未运行该文件，补丁写入后需纳入直接影响回归。
- 提供前对四个文件的补丁只做内存语法／替换位置检查，没有写入或执行候选实现。两份日志复制前后哈希一致，确认绝对路径、祖先与子项无链接后，仅清理本次两个测试目录。

## 未完成与唯一下一步

用户写入聊天中的四处协作补丁（permissions.py、tools/base.py、runtime/loop.py、tools/files.py）后，审查实际调用链并运行候选检查和直接影响回归。业务补丁未保存在 docs。

真实符号链接／目录联接／UNC／盘符验收、项目根本身为链接时的名称保留、底层目录枚举边界、检查后路径变化、Hook 最终输入与合并顺序、跨平台进程清理继续待办。180 项通过不代表上述范围或完整 V2-01 已验收；本轮未运行全量测试。
