# 0057：搜索候选修复证据哈希更正

- 日期：2026-10-31。
- 当前版本／阶段：V2，V2-01 进行中。
- 当前模块：Glob/Grep 搜索候选的强制拒绝与起点边界。
- 里程碑：本次业务修复完成，直接相关定向回归通过；不代表完整路径策略或 V2-01 验收。
- 上一条：[0056](0056-2026-10-31-V2-01-search-candidates-fixed.md)。
- 更正事项：0056 的修复后日志 SHA-256 字段误留占位字符串；本条用实际日志重新计算的哈希更正。272 项通过的测试结果及业务修复范围不变，0056 保留，不回写。

## 完整当前状态

- V1-00～09 历史源码对照结论保留；V2-00 按 ADR-0010 调整范围收尾。V2-01 已完成 Windows 凭证分隔符、统一路径入口、搜索起点、编辑路径规则、显式读取／编辑路径两端检查及本次搜索候选检查。V3/V4 未启动。
- 用户本轮明确授权：原版既有缺陷由 AI 直接修复，完成后详细解释触发条件、影响、根因及修改。已同步 AGENTS、项目 Skill、V2 总设计和 V2-01；新增功能仍按默认分工，参考仓库及冻结快照继续只读。
- AI 已直接修改四个业务文件：Permissions.search_path_allowed 复用强制拒绝规则并验证实际目标仍在搜索起点内；ToolContext 携带检查回调；Session 注入当前会话的回调；Glob/Grep 在候选读取／输出前检查，过滤后显示不含受限路径名称的说明。
- 起点审批、权限模式、工具 schema、正常排序、输出模式和上限保持；外部目录的一次批准覆盖正常子文件。检查器缺失返回工具错误，检查异常沿现有 Session 异常边界处理，不转换为允许。
- 对照的冻结原版 permissions.py 与 tools/files.py 哈希与清单一致；未修改原目录或快照。本轮故障回归在 MO 中运行，不把它表述为重新运行原仓库测试。
- 工作区无 `.git`，无提交或推送。54 份 src／工程文件前后哈希检查显示四个授权业务文件变化；index.html 同时出现本轮工具之外的变化，未覆盖或推断其作者／验证状态。Web/桌面沿用 0053 的已记录 UI 边界。

## 关键验证

目录 `D:/My/MO-Harness`；Windows 10.0.22621，项目 Python 3.12.14／pytest 9.1.1。设置 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，仅运行直接相关范围：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-search-candidates-after-20261031-r1/tmp tests/v2/test_search_candidate_policy.py tests/v2/test_read_path_alias_policy.py tests/v2/test_edit_path_policy.py tests/v2/test_search_path_policy.py tests/v2/test_permission_path_forms.py tests/unit/test_permissions.py tests/unit/test_tools_base.py tests/unit/test_tools_files.py
```

- 预期：0055 的搜索故障转为通过，已有路径、权限、文件工具契约不回退。实际 **272 passed in 3.23s**，退出 0；[修复后日志](../evidence/2026-10-31-V2-01-search-candidates-after.txt)。SHA-256：ED956ABFF444924F2A47609F6840BEB1C5105A692B3102E20AAB4476921CE6B9。
- [同一搜索故障测试](../../tests/v2/test_search_candidate_policy.py) 从 0055 的 **8 failed, 2 passed** 转为全部 10 项通过；旧失败日志保留。覆盖内置／自定义受限文件不被打开或输出、Glob ../ 越界、外部起点单次审批、检查器缺失与检查异常。
- 使用真实 Session 工具入口和文件工具，文件内容均为临时普通标记；模型、Hook、审批使用隔离替身。未调用真实模型、真实凭证、Shell 或 MCP；未运行全量、构建或真实 UI 验收。
- 本轮没有改弱测试断言；文件工具单元夹具继续使用 0055 已准备的真实权限回调。补丁工具部分重试产生的相同重复方法／字段已核对内容后去重，测试前完成清理，测试后 AST 复核没有重复定义。
- 日志复制前后哈希一致；核对本次目录的绝对路径、祖先及子项无链接后，仅清理该目录。

## 未完成与唯一下一步

继续 V2-01 的真实 Windows 路径边界验收：验证符号链接／目录联接、盘符与 UNC，并结合实际结果处理项目根别名的保留策略。原版缺陷按新授权直接修复，完成后详细讲解。

本次控制候选文件读取与结果输出；底层目录枚举、检查后路径变化和完整 OS 隔离未验收。Hook 最终输入及合并顺序、跨平台进程生命周期仍待后续；0046 的其他失败本轮未修复或重跑。
