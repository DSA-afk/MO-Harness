# 0076：V2-01 启动取消资源接管已实现

- 日期：2026-11-04。
- 当前版本／阶段：V2，V2-01 路径、最终输入与进程清理，进行中；V3/V4 未启动。
- 当前模块：Shell／Hook／本地 MCP 的进程启动取消接管及 MCP 启动期间关闭已实现，运行行为待验收；延续不运行测试要求。
- 上一条：[0075](0075-2026-11-03-V2-01-local-mcp-output-budget-implemented.md)。

## 完整当前状态

- V1-00～09 保留历史源码对照结论（未运行测试）；V2-00 按 ADR-0010 收尾。V2-01 凭证路径、统一路径、搜索起点／候选、项目入口及目录联接修复保持。
- 前置 Hook 顺序变换、旧 allow 失效、最终参数复检和输入版本转录，以及各主体此前的超时／取消／关闭修复保持。Hook 按已知模型凭证名称过滤环境，未知秘密与凭证文件隔离未保证。
- 共用环境／启动、Windows taskkill、主进程兜底与 POSIX 清理见 0070～0072；Shell 单次 8 MiB、Hook 两路合计 8 MiB、本地 MCP 单条 stdout 64 MiB 与 stderr／日志各自 8 MiB 边界见 0073～0075。0072 起运行行为仍未复验，历史通过不能代替本批证据。
- 用户上一轮要求只读方案，本轮明确授权直接开始修复。processes.py 新增 ProcessStartup：按实际 owner 与本次对象编号保存启动任务／Process／清理任务；先登记强引用，再创建独立启动任务，取得 Process 后立即保存。正常交付移除记录，取消／外部关闭则同步标记放弃，迟到结果只进入主体清理，首次取消及消息保持。
- 同一次放弃只建立一次五秒启动收敛截止时间；重复取消、外层 close 与未收敛重试均不续期。到期报告清理未完成，强引用及后台接管继续存在；取得 Process 后使用主体既有清理上限。五秒不是全流程上限，也不是同步系统调用阻塞时的操作系统硬时限。
- 启动最终失败但没有公开 Process 时取走异常并保留 start_error／日志诊断，普通启动失败不变成永久清理失败。已经取得 Process 后的树清理／管道／主进程确认失败继续保留实际对象供 owner 范围内重试；不通过历史 PID 重新构造目标。
- Shell 启动接入并新增无输出泵阶段的并行丢弃排空；Hook 接入既有 _cleanup；MCP 保存启动记录，关闭同步阻止交付并唤醒等待方，迟到进程独立清理，不启动 reader、Hook payload 或 MCP initialize，也不复用已结束的旧连接关闭任务。
- McpServer 保存正在启动／握手的连接，关闭对该连接与已就绪连接去重收尾，并通过代次和关闭计数阻止旧尝试创建或重新发布连接。旧资源等待、启动、初始化和通知之后均核对代次。共享管理门禁也覆盖 HTTP；HttpConnection 自身的请求编码／解析与传输代码保持。
- 正常 Session.close 在后台 Hook 等待之后、MCP 关闭之前，按本会话 Sandbox／HookEngine 重试已放弃启动；子会话 send 结束后的既有后台 Hook 等待路径也接入重试，不清理其他会话或正常后台 Hook。原 SessionEnd／drain 的异常边界保持，前置步骤异常仍可能阻断后续重试；首次后台接管独立继续。
- 阶段文档同步资源归属和等待边界。Web／桌面、真实用户业务、服务加载与恢复未补验。Git HEAD 为 `5e483b094119211c0c32549e0fe16893a8750785`，本批与既有差异均未提交。
- 本轮仅修改 processes.py、sandbox.py、hooks.py、mcp_client.py、runtime/loop.py 五份业务源码及阶段文档，追加本记录；未改测试、工程配置、依赖、基线或 Git，其他既有差异保留。

## 关键核对

- 执行目录 `D:/My/MO-Harness`，日期 2026-11-04，Windows PowerShell，项目 `.venv/Scripts/python.exe`。
- Python `-B -` 只将上述五份业务源码文本交给 ast.parse，五份均解析通过；未导入或执行目标模块。
- `git diff --check -- src/mo_harness/security/processes.py src/mo_harness/security/sandbox.py src/mo_harness/security/hooks.py src/mo_harness/extensions/mcp_client.py src/mo_harness/runtime/loop.py docs/stages/V2-01.md` 退出 0；阶段文档有 Git LF／CRLF 提示。未跟踪 processes.py 的覆盖由文本核对及 AST 解析提供。
- 与本轮修改前保存文本逐项比较：build_env、taskkill_tree、kill_main、wait_main、signal_group、stop_posix_group、输出检查／有界采集／排空函数保持；MCP 两个 reader、_write、request、取消通知、notify、树清理函数、HttpConnection、Manager 与结果渲染保持。Hook 仅两行启动接入；Shell 仅启动接入与新增迟到清理；Session 仅导入、两个重试调用及私有重试方法，已核对范围外文本保持。
- 未运行 pytest、假进程／竞态模拟、真实进程、模型、用户 MCP／Hook、服务、构建、Ruff、类型检查或全量检测。源码和语法核对不证明运行行为通过。

## 未完成与边界

本批及 0072～0075 仍待运行验收，整个 V2-01 未完成。现有测试未修改／执行；精确 mock 启动、reader、关闭次数及资源归属的用例可能需要适配新增任务与启动参数，历史断言、失败和跳过继续保留。

应用层注册与接管不等于完整进程树或系统隔离。主进程提前退出／后代脱离、底层创建自身失败未返回 Process、真实 POSIX／WSL、事件循环关闭和宿主崩溃仍需分别验证；本机 asyncio 的直接子进程清理不能代替 MO 的树清理验收。保留失败记录会继续持有 owner／Process；确认回收前不自动丢弃，没有跨宿主重启恢复保证。

既有真实符号链接、UNC／跨盘 I/O、底层枚举及检查后路径变化未验收；审批恢复绑定与 Hook 链中断持久化随后续任务契约，Tool.check 不是完整 JSON Schema。日志总量／并发内存总额不由单次输出预算保证。旧 PreToolUse 并行契约失败、默认 WSL 三项精确输出失败与 bubblewrap 跳过继续保留。

## 唯一下一步

审查主进程提前退出、后代仍持有管道时的清理与失败报告边界；继续按当前要求不运行测试，后续业务写入遵守对应授权。
