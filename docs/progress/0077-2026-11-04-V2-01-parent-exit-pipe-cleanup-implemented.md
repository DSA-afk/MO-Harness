# 0077：V2-01 主进程退出与继承管道收尾已实现

- 日期：2026-11-04。
- 当前版本／阶段：V2，V2-01 路径、最终输入与进程清理，进行中；V3/V4 未启动。
- 当前模块：主进程提前退出、后代仍持有输出管道时的有界收尾与失败报告已实现，运行待验收；延续不运行测试要求。
- 上一条：[0076](0076-2026-11-04-V2-01-process-startup-ownership-implemented.md)。

## 完整当前状态

- V1-00～09 保留历史源码对照结论（未运行测试）；V2-00 按 ADR-0010 收尾。V2-01 路径／凭证拒绝、搜索候选、项目入口、Hook 顺序与最终输入修复保持。
- 0070～0076 的共用启动／环境、Windows taskkill、主进程与 POSIX 清理、Shell／Hook／MCP 输出预算、启动取消接管和 MCP 关闭门禁保持。0072 起的运行行为仍未复验，历史通过不作为本批证据。
- 用户授权直接处理下一步，并要求简要说明。processes.py 新增 wait_exit，按 50 ms 观察 asyncio 更新的主进程 returncode；主进程退出与输出 EOF 分开判断，wait_main 不再受继承管道拖延。观察间隔为工程起点，未做性能校准。
- Shell 原先抑制一秒输出收尾超时，可能返回部分成功；现改为 OutputDrainTimeout，进入受保护清理并保留失败。Hook 有界采集同时监视主进程及采集任务，主进程退出后一秒仍无完整采集则失败，不采纳截断判定；注册总超时不续期，原非阻塞通知／取消传播保持。
- POSIX TERM／KILL 等待同时确认主进程及原进程组消失，组长退出不再提前结束升级；权限／查询异常、等待耗尽及僵尸等无法确认状态明确报告。Windows 已退出主进程仍不向旧 PID 发 taskkill，只报告无法确认后代退出。
- MCP 正常退出宽限改为只等待主进程。两秒排空失败后，即使主进程已退出，也尝试原树／进程组清理；此前未清理的分支在清理后最多再排空两秒，已清理分支不续期。失败保留实际进程对象和诊断，下次 close 可以重试；没有确认的后代退出不会因主进程退出而消失。
- Shell／Hook／MCP 运行期及迟到启动清理接入 close_output_pipes：有界收尾之后释放客户端输出端，关闭错误保留。EOF 前强制关闭按实际 Process 保存持续的不完整标记，WeakKeyDictionary 不额外持有进程；重试不能把人为制造的本地 EOF 当成后代退出证明。
- 阶段文档同步上述规则。启动接管、环境、输出字节额度、权限和协议字段未因本批重设；本轮没有改 Session、HTTP 传输类或工具结果渲染。
- Git HEAD 沿用本轮核对值 `5e483b094119211c0c32549e0fe16893a8750785`，本批及既有差异均未提交。本轮修改四份业务源码（processes.py、sandbox.py、hooks.py、mcp_client.py）、阶段文档并追加本记录；未修改测试、工程配置、基线或 Git，未安装依赖，其他既有改动保留。

## 关键核对

- 执行目录 `D:/My/MO-Harness`，日期 2026-11-04，Windows PowerShell，项目 `.venv/Scripts/python.exe`。
- Python `-B -` 只将四份业务源码文本交给 ast.parse，均解析通过；MCP 最后一次调整排空分支后再次仅解析该文件，通过。未导入或执行目标模块。
- `git diff --check -- src/mo_harness/security/processes.py src/mo_harness/security/sandbox.py src/mo_harness/security/hooks.py src/mo_harness/extensions/mcp_client.py docs/stages/V2-01.md` 退出 0；阶段文档有 LF／CRLF 提示。未跟踪 processes.py 通过文本及 AST 核对，Git 不覆盖其未跟踪差异。
- 逐项读取并核对本批主进程监视、输出宽限、异常传播、树／组清理、管道释放及失败引用保留分支。读取本机 CPython base_subprocess.py 中退出等待／连接关闭的相关代码，未执行其业务。
- 未运行 pytest、假进程／竞态模拟、真实进程、用户 MCP／Hook、模型、服务、构建、Ruff、类型检查或全量检测；语法和差异检查不证明运行通过。

## 未完成与边界

本批及 0072～0076 仍待运行验收，整个 V2-01 未完成。已有测试及其历史失败／跳过未修改或执行；精确 mock process.wait、输出管道及关闭次数的用例可能需要适配新监视入口，不能沿用旧通过记录。

close_output_pipes 集中依赖本机 CPython 的 Process._transport.get_pipe_transport；其他 asyncio 实现需另验，无法使用时报告错误。强制关闭客户端管道不终止所有后代，持续不完整标记不自动解除；失败记录／对象的保留不等于系统隔离或跨重启恢复。

原进程树外的后代、PGID／PID 生命周期边界、真实 POSIX／WSL、Job Object、事件循环关闭、宿主崩溃及底层创建失败未返回 Process 均未验收。既有真实链接、UNC／跨盘、底层枚举、检查后路径变化、审批恢复绑定和 Hook 链中断持久化边界保持；Tool.check 不是完整 JSON Schema，日志／并发总资源不由单次预算保证。旧 PreToolUse 并行契约失败、默认 WSL 三项精确输出失败与 bubblewrap 跳过保留。

## 唯一下一步

审查事件循环关闭时未完成的启动／清理任务的资源归属与失败报告；继续按当前要求不运行测试，不把宿主退出后的清理推断写成已验收能力。
