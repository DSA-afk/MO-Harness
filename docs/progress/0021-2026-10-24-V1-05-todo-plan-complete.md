# 0021：V1-05 todo/plan 独立模块完成验收

- 记录日期：2026-10-24。
- 当前版本：V1。
- 当前阶段：V1-05：工具契约、内置工具与注册。
- 当前模块或小功能：TodoWrite、ExitPlanMode。
- 里程碑状态：已完成（两个独立模块；V1-05 整体继续推进）。
- 上一条记录：[0020：shell 独立模块完成验收](0020-2026-10-24-V1-05-shell-complete.md)。

## 项目进度

- V1-00 至 V1-04 保持既有阶段验收状态。V1-05 的 base、files、shell、todo、plan 已完成相应独立模块复现验收；本轮 shell 真实环境回归额外出现三项失败，详见下文，不抹去旧记录或宣称当前全量仅三个失败。
- 已读取用户实际写入的 todo.py、plan.py；八项相关冻结源码/测试大小及 SHA-256 匹配 manifest。仅明确映射既定导入和 ADR-0005 中文文案后，两个完整 AST 均与冻结原版一致。
- 核对当前 ToolContext、Permissions、事件类型及冻结 Session 的 TodoWrite 成功事件与 _handle_plan 回调；Session 部分仅为源码对照，未作为新项目集成验收。
- AI 新增两个模块测试文件，共 54 项用例；本次全部 23 个业务 Python 文件哈希未变，既有 shell 测试哈希未变。未更改业务实现、配置、依赖、基线或 Git；项目仍未初始化 Git，无提交号或标签。
- tools/web.py 尚未写入、未验收；Jev/Judge、ToolSearch、正式工具注册、扩展与完整 Session 仍按后续批次推进。

## 关键验证

2026-10-24，`D:/My/MO-Harness`，Windows/PowerShell、项目 `.venv/Scripts/python.exe`（Python 3.12.14）。命令、哈希、失败分类与清理证据见 [todo/plan 验证证据](../evidence/2026-10-24-V1-05-todo-plan.md)。

预期：模块通过，全量保留三个原版失败及一个 bubblewrap 跳过，功能 Ruff 通过。实际：

- todo/plan 模块：`54 passed in 0.26s`，退出 0。
- 功能 Ruff：`All checks passed!`，退出 0。
- 非受限全量：`6 failed, 460 passed, 1 skipped in 22.03s`，退出 1。新增测试全部通过；保留 permissions Windows 敏感路径、hooks 两项 os.killpg 失败和真实 bubblewrap 跳过。
- 另三个失败位于既有 Bash 的精确输出断言。当前系统 bash.exe 即 WSL 启动器，空命令直接捕获 stderr 也得到 UTF-16LE 的 localhost 代理警告；警告经原版 stderr 合并和 UTF-8 替换解码进入输出。原样复跑 Bash 模块为 `3 failed, 20 passed in 9.61s`；不是 todo/plan 新增实现差异。本轮未改 WSL/代理配置、断言、超时或增加 skip/xfail。
- 三个独立 basetemp 均事前确认不存在；记录结果并确认相关 Windows 测试 PID 已退出后，按各自创建身份核对目录身份、路径边界及链接，仅清理本次目录，均已不存在。

## 阻塞与未完成

- 无 todo/plan 新增实现偏差；独立模块验收不代表全量全绿或 Session 已集成。
- 当前真实 Bash 输出受 WSL 代理警告污染，精确输出回归有三个额外环境失败；原有三个 Windows 失败与真实 bubblewrap 未验收范围继续保留。后续需要由用户处理环境后原样复核，不在 V1 业务源码中过滤警告制造通过。
- 完整 Session 的权限审批、事件、模式切换、Hook、父子会话与恢复，以及真实模型、默认运行资源、CLI、Web、MCP、Jev、Linux/POSIX 全进程树仍未完成对应集成验收。

## 下一步

推进 V1-05 第五批 tools/web.py：聊天交付完整中文逻辑注释代码，由用户写入，再审查并使用受控网络边界验证 URL/私有地址、重定向、正文转换、输出截断及搜索后端；业务文件尚未写入时不记为实现完成。
