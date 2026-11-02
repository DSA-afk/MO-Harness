# V2 首批参考版本与证据边界

- 查阅日期：2026-10-30（Asia/Shanghai）。
- 依据：[V2 总设计](../V2-能力完善开发文档.md)第 1.1～1.4 节。
- 本记录是首批证据索引，不是 Claude Code 产品版本验收。未安装或运行 Claude Code/SDK/sandbox runtime；未复制组件源码到 MO。

## 官方行为

网页无固定提交，本记录保存查阅日期、采用的具体结论和入口；未保存网页全文快照。后续网页变化不能自动改变 MO 契约。

| 来源 | 本次核对及采用边界 |
| --- | --- |
| [Permissions](https://code.claude.com/docs/en/permissions) | 规则按 deny、ask、allow 的优先级判断。MO 保留强制拒绝优先，具体模式/配置兼容由自身契约决定，不复制当前产品的全部新模式。 |
| [Hooks / PreToolUse decision control](https://code.claude.com/docs/en/hooks#pretooluse-decision-control) | updatedInput 替换完整输入对象，权限判断针对更新后的参数。MO 在执行前再次验证参数 schema 是本项目的安全实现要求，不能由 Hook 的 allow 代替。 |
| [Sandboxing](https://code.claude.com/docs/en/sandboxing) | 本次产品文档说明原生 Windows 命令不使用该内置沙箱；文件工具、MCP、Hook 也不自动进入 Shell 沙箱。不能因公开组件存在 Windows 分支，就宣称产品已集成或 MO 已具备该能力。 |

## 固定的公开源码

选取下列已返回并实际读取文件的提交作为首批源码参考，不依赖 main 后续位置；提交时间为 GitHub 返回 UTC。

| 组件 | 固定提交 | 提交时间 |
| --- | --- | --- |
| Python Agent SDK | [1ea8cb74ddcdadbfaa9b20dfa8268e18047851e7](https://github.com/anthropics/claude-agent-sdk-python/commit/1ea8cb74ddcdadbfaa9b20dfa8268e18047851e7) | 2026-10-30T01:50:47Z |
| sandbox runtime | [98a4016d27609ed34dd1fb43d23ed6efb6eeeb77](https://github.com/anthropics/sandbox-runtime/commit/98a4016d27609ed34dd1fb43d23ed6efb6eeeb77) | 2026-10-25T22:32:22Z |

| 文件及已读入口 | 可支持的结论 | MO 映射 |
| --- | --- | --- |
| [subprocess_cli.py](https://github.com/anthropics/claude-agent-sdk-python/blob/1ea8cb74ddcdadbfaa9b20dfa8268e18047851e7/src/claude_agent_sdk/_internal/transport/subprocess_cli.py#L962)：close、_build_command、退出清理 | CLI 传输有资源关闭及有界等待、terminate/kill 升级处理；这是 SDK 子进程管理，不能推导为任意后代进程均可靠回收。blob：d356e17b0d089dd22e3de00bbe7179049a8e79cb。 | security/processes.py 的生命周期与失败边界参考，具体跨平台进程树策略由 MO 另行设计/实测。 |
| [query.py](https://github.com/anthropics/claude-agent-sdk-python/blob/1ea8cb74ddcdadbfaa9b20dfa8268e18047851e7/src/claude_agent_sdk/_internal/query.py#L577)：控制响应路由、_handle_control_request 的 can_use_tool 分支 | request_id 关联控制交互，允许响应携带 updatedInput。内存中的请求状态不能作为持久化任务恢复证据。blob：6019124aadd73b10d0822120a4b6392c70cea450。 | 审批关联及后续任务控制协议参考。 |
| [sandbox-manager.ts](https://github.com/anthropics/sandbox-runtime/blob/98a4016d27609ed34dd1fb43d23ed6efb6eeeb77/src/sandbox/sandbox-manager.ts#L1702)：依赖检查、初始化、网络就绪、包装入口 | 组件按平台组织依赖探测和命令包装，含 Windows 依赖入口。这里只核对管理层，未完成 Windows/Linux 隔离引擎逐项审查或本机验收。blob：6b6e0197a15b5bf7c10843f4abd0a193a7986dc7。 | 平台能力声明与运行前检查；不把此文件当作完整隔离实现。 |

## 采用、自研与后续核对

- 采用公开行为的边界思想：最终输入、强制拒绝、控制请求关联、有界进程清理和按平台声明能力。
- SQLite 权威状态、事务/outbox、租约、逐次调用记录、幂等核对、任务成功验收与多 Provider 重试仍为 MO 设计，当前未实现。
- 总设计的 sessions、session-storage、checkpointing、agent-view、sub-agents、workflows 等其他页面，以及 transcript_mirror_batcher、client 和具体平台沙箱源码，本轮未重新逐项核对；进入对应模块前补充固定引用和阅读结论。固定组件 SHA 不代表读完全部文件。
