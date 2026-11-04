# 0070：V2-01 共用环境与启动入口完成

- 日期：2026-11-03。
- 当前版本／阶段：V2，V2-01 路径、最终输入与进程清理，进行中；V3/V4 未启动。
- 当前模块：共用环境构造与启动入口已写入并完成定向审查；Windows taskkill 共用提取仍为待用户写入的聊天补丁。
- 上一条：[0069](0069-2026-11-02-V2-01-hook-credentials-fixed.md)。

## 完整当前状态

- V1-00～09 保留源码对照历史结论（未运行测试）；V2-00 按 ADR-0010 收尾。V2-01 的凭证路径、统一路径、搜索起点／候选、项目入口及目录联接修复保持。
- 前置 Hook 顺序变换、旧 allow 失效、最终参数复检与输入版本转录，以及 Hook／Shell／本地 MCP 的既有超时、取消、关闭修复保持。Hook 按会话已知模型名称过滤环境的修复已在 0069 记录。
- 用户已创建 security/processes.py，并迁移 Shell／Hook／本地 MCP 的环境构造与启动入口。Shell 的 keep／正则、Hook 的平台名称比较与兼容字段、MCP 的显式配置覆盖各自保持；共用启动入口保留原参数和异常传播。
- 本轮确认并复验用户删除 Sandbox.run 的重复 start_new_session 参数。原失败属于这次迁移的遗漏，不作为冻结原版缺陷直接代改；本轮未写业务或测试文件。
- Windows 树终止工具、主进程兜底、管道／reader 收尾和 POSIX 信号逻辑仍在各主体中。聊天中的下一批候选仅提取 taskkill 调用，尚未写入；不宣称共用清理已实现。
- 输出采集仍未统一为有界资源，ToolContext.cap 仍是展示截断。Web／桌面沿用此前成果，本轮未重启服务或验收加载、真实模型／用户 MCP／Hook、桌面和恢复。
- Git HEAD 为 `5e483b094119211c0c32549e0fe16893a8750785`；此前未提交差异保持，共用模块未跟踪；本轮没有 Git 写入、依赖或配置变更。

## 关键验证

执行目录 `D:/My/MO-Harness`，Python 使用项目 `.venv/Scripts/python.exe`；环境为 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，使用 `-B`、`-p no:cacheprovider` 和事先确认不存在的项目内独立 basetemp。只测试本模块及直接受影响入口，没有全量测试或检测。

- 上一轮定向审查实际 **20 passed, 1 failed in 0.89s**；失败为 Shell 重复传入 start_new_session，Hook／环境及本地 MCP 的所选相关用例通过。[原审查日志](../evidence/2026-11-03-V2-01-process-start-review.txt)保留，不回写。
- 用户修正后，本轮仅运行 `tests/unit/test_sandbox.py::test_run_passes_process_options_and_decodes_chunks_after_collection`，实际 **1 passed in 0.11s**。该用例确认共用入口向底层传递一次会话参数，以及命令、环境、cwd、管道、输出解码与退出码。[复验日志](../evidence/2026-11-03-V2-01-process-start-fixed.txt)。此前 20 项未重跑，不合并为本轮 21 项。
- 本次单项命令：`./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-process-start-fixed-20261103-r1/tmp tests/unit/test_sandbox.py::test_run_passes_process_options_and_decodes_chunks_after_collection`。日志复制后校验哈希一致；核对绝对目录边界及祖先／子项无链接后，仅清理该轮产物。
- 下一批 taskkill 候选仅做会话内语法与假进程模拟检查，没有写入或实际集成测试，不作为本模块产品通过证据。

## 未完成与边界

继续共用清理、基础输出上限及必要平台补验。真实符号链接、UNC／跨盘 I/O、底层枚举、检查后路径变化、主进程提前退出／后代脱离、启动中断、真实 POSIX、WSL、Job Object／完整隔离仍未验收；已知凭证名称过滤不覆盖未知秘密、凭证文件或其他取密方式。审批恢复绑定及 Hook 链中断持久化随后续任务契约，现有 Tool.check 不是完整 JSON Schema。

旧 PreToolUse 并行契约失败、默认 WSL 三项精确输出失败与 bubblewrap 跳过继续保留。本轮的单项通过不能替代上述边界或整个 V2-01 验收。

## 唯一下一步

按当前聊天 diff 完成 Windows taskkill 共用函数及三处调用迁移，同步两份测试的 mock 入口；实际写入后仅验证这些清理分支，再继续主进程／管道与 POSIX 清理提取。业务及对应迁移仍按现有分工由用户写入。
