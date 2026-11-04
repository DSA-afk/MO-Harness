# V2-01：本地 MCP 请求取消与关闭清理

- 日期：2026-11-02；执行目录：`D:/My/MO-Harness`；Windows 11 / 10.0.22621，Python 3.12.14，pytest 9.1.1。
- 当前阶段：V2-01 第四批；从 0066 接续。比较基准是本轮修改前 MO 工作区，前两批 Hook／Shell／Session 及其他未提交改动保留。核对 HEAD 为 `5e483b094119211c0c32549e0fe16893a8750785`，未进行 Git 写入。
- 业务范围：仅直接修复 extensions/mcp_client.py 中冻结原版已有的请求／取消／关闭缺陷，新增定向测试。未改用户 MCP 配置、依赖、环境、HTTP 传输实现、权限协议或 UI；未创建 processes.py。

## 冻结来源与原调用链

只读核对 `D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018/content/agentforge_harness/mcp_client.py`：24105 字节，SHA-256 `a2a32b327fccb5b64348a32bdf783db1399d71afde713c527bf7faba650f80db`，与 docs/baseline/manifest.json 一致；未运行或修改参考项目、快照。

原版与本轮修改前 MO 的链均为：McpTool.run → McpServer.call_tool → _connect → StdioConnection.request → _write／_read_loop。关闭链为 Session.close → McpManager.close → McpServer.close → StdioConnection.close。首次握手失败则由 _connect 直接关闭本次局部连接。

## 触发、后果与根因

1. request 先把 Future 放进 _pending，再在 try 之外 await _write。写入失败或写入期间取消直接离开，条目和 Future 留存；请求配置超时也只覆盖响应等待，无法终止卡住的 drain。修复前用假写入异常、取消和永久等待分别复现。
2. 普通取消通知本身没有上限，只抑制 McpError；其 TimeoutError 或重复取消可以覆盖／中断原取消。初始化也不分方法地发送 notifications/cancelled，违反当前协议版本的 initialize 限制。均以定向通知／取消事件复现，没有访问用户服务器。
3. close 只 terminate／kill 主进程，最后 wait 无界；没有 finally 统一回收 reader、pending 和日志。真实临时服务器忽略 EOF 并持有子进程时，旧实现关闭返回后，句柄结果为 `[0, 258]`（父进程退出、子进程仍运行）；关闭中途取消时为 `[258, 258]`。失败断言先于夹具兜底，随后仅清理本测试持有的进程对象。
4. reader 被取消时不会执行其 EOF 后的 pending 收尾，因此 close 不能只取消 reader 就认为等待请求已结束。模拟未完成 Future 的用例复现。
5. _connect 在记录原握手错误前 await close；close 再报错就替换原根因。模拟 handshake failed／close failed 实际得到后者。本轮先记录原错误，清理失败另报并保留连接引用。
6. Manager 原用 gather 默认模式，某服务器先失败即可向上返回，其他服务器仍在关闭。中间测试以一个立即失败、一个稍后结束的服务器复现；最终改为收齐结果后按配置顺序传播首个错误／取消。不是宣称所有服务器都会自然发生同类失败。

以上是多项 V2 目标断言及两项真实进程边界，不能把“13 项失败”写成 13 个独立漏洞。取消通知只表明客户端不再等待相应请求，不能证明远端业务停止或副作用撤销。

## 逐函数原来 → 改后

| 位置 | 修改前 MO | 修改后 |
| --- | --- | --- |
| StdioConnection.request | _write 在异常和超时边界外；依赖 reader 清除成功条目 | 写入与响应放入同一 wait_for；finally 总清除／取消 Future，并取走写入失败时 reader 已设置的异常 |
| _cancel_request（新增） | 通知直接在原请求任务内等待 | 通知最多等一秒，错误记录；独立任务加 shield，重复取消不覆盖第一次消息；initialize 完全跳过通知 |
| __init__／start／_write／alive | 没有明确关闭状态 | _close_task 表示正在或已经关闭；关闭期间不接收写入、不报告连接可用；start 防止与进行中的关闭交错 |
| close／_close | 单一当前任务完成进程、reader 和文件收尾 | 并发调用共享受保护清理；先 EOF 等三秒，必要时回收树；finally 收尾 reader、pending、日志；活进程保留引用并允许再次 close |
| _stop_process_tree（新增） | Windows terminate／kill 主进程；POSIX 同样只操作主进程 | Windows taskkill /T /F，工具运行限五秒，主进程等待两秒；POSIX TERM 组等三秒、KILL 组等两秒；失败保留诊断，旧 PID 已退出不再发 taskkill |
| McpServer._connect | 清理失败覆盖握手根因，可能丢失清理对象 | 先保存原错误；关闭错误单列日志，保留连接供重试；原取消消息优先保留 |
| McpManager.close | 首个失败可早于其他关闭完成 | return_exceptions=True 等全部结束，再按配置顺序抛出首个错误／取消 |

Windows 的 taskkill 通过 asyncio.to_thread 调用标准 subprocess.run(timeout=5)，避免阻塞事件循环，并由该标准库调用处理清理工具超时回收。单独停止主进程只作兜底，不消除树清理失败。等待上限是各步骤的上限，不是包含操作系统创建／调度在内的严格总时限。关闭失败正常调用报 McpError；取消调用在清理结束后继续抛原 CancelledError，同时日志保留清理错误。

保持 protocolVersion=2025-06-18、CLIENT_INFO、服务器配置默认值、stdin UTF-8 JSON 行、原消息字段／requestId 规则、返回值及远端 JSON-RPC 错误、环境继承过滤、缓存和工具 schema、权限顺序。配置中的请求 timeout 数值不变，但从“仅响应等待”修复为“写入及响应”；取消通知另有至多一秒等待，初始化失败还会进入连接清理，不能宣称配置秒数就是最终返回的绝对上限。HTTP 传输代码未改，受共用 _connect／Manager 影响的正常与错误握手另有 MockTransport 回归。

依据固定版本的 [MCP 取消规范](https://modelcontextprotocol.io/specification/2025-06-18/basic/utilities/cancellation)（按 requestId 通知、客户端不得取消 initialize）和 [生命周期规范](https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle)（EOF、合理等待、TERM／KILL）。这些是公开协议和 MO 的实现选择，不是对 Claude Code 内部机制的推断。

## 实际定向验证

环境变量 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`。命令骨架如下，四次运行分别使用事先确认不存在的独立目录：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/<本次目录>/tmp tests/v2/test_mcp_lifecycle.py
```

| 本次目录 | 实际结果 | 说明 |
| --- | --- | --- |
| v201-mcp-before-20261102-r1 | 16 failed in 9.29s | 首轮含夹具错误：假服务器在 -I 下未设置 UTF-8，两个中文传输用例失败；成功模拟未像 reader 一样 pop 条目；均不计作原版缺陷，原日志保留 |
| v201-mcp-before-20261102-r2 | 13 failed, 3 passed in 9.41s | 先修正夹具，业务仍未改；正常成功／RPC 错误，以及同一进程内单请求取消隔离通过；目标缺口及真实关闭残留仍失败 |
| v201-mcp-after-20261102-r1 | 1 failed, 23 passed in 8.06s | 请求及 stdio 关闭修复后通过；扩展的 Manager 用例复现其原 gather 早返回，Manager 方法此时尚未改 |
| v201-mcp-after-20261102-r2 | 27 passed in 8.13s | Manager 修复，补 Windows 失败组合、HTTP 两项，增强活进程清理重试和 POSIX 等待断言；无 skip／deselect／xfail |

日志：[首轮夹具日志](2026-11-02-V2-01-mcp-before-r1.txt)、[修改前有效基线](2026-11-02-V2-01-mcp-before.txt)、[中间 Manager 失败](2026-11-02-V2-01-mcp-after-r1.txt)、[最终定向通过](2026-11-02-V2-01-mcp-after.txt)。四次均只运行该模块定向文件，没有全量测试。

最终 27 项包括：写入失败／取消清条目、写入截止时间、initialize 的两种中断、通知失败／限时／重复取消、成功与 RPC 错误契约、reader 取消下 pending 结束、关闭错误下资源回收及活进程重试、握手原错误保留、Windows taskkill 参数／失败／旧 PID、POSIX 信号与等待、并发关闭共享任务、Manager 全部等待、HTTP MockTransport 正常／失败握手；另外四项是真实进程内假 stdio 服务器测试。

两项真实请求测试验证：第一项 hold 未完成时第二项 echo 成功；超时／取消只发送对应 requestId 的通知；同一服务器 PID 保持，之后 echo 再次成功。两项真实关闭测试验证：忽略 EOF 的假服务器及其子进程，在 close 返回或重复取消传播之前，预持有句柄均报告退出，主进程 returncode 已设置，reader 已结束，日志已关闭并清空引用。原版失败时的兜底发生在断言之后，未将夹具清理算作产品成功。

`git diff --check`、AST 解析／重复定义检查通过。相对本轮前快照，只改声明的 stdio 生命周期方法、握手清理、Manager.close 及标准库导入／日志对象；HTTP 类、配置加载、缓存、McpTool 和结果渲染 AST 保持。前两批 Hook／Shell／Session 源码哈希保持。

| 标识 | SHA-256 |
| --- | --- |
| 修改前 mcp_client.py | 702BE4DA19585891D648B8EA701E154619C05253BC7E97927CA45BAC92C96C69 |
| 修改后 mcp_client.py | 2ED120264F988A2A46AB6A7EDEAE829579300E4DD41098F9B952EDFE1EBA10EA |
| tests/v2/test_mcp_lifecycle.py | 905465C9D2EEFC3393FB293B362E8DB367DA61DBF835EC760A312E9EC9231D8C |
| 首轮日志 | 9A7F759ABD337A9469D6A4B77E88EDABA51FA04B103B87B8AA30FEEA10B676FE |
| 有效修改前日志 | BEF6B89A495B3ED4FB0EA302A8589919CA84E5CF0D44DAAC0178ACEE54A00FB9 |
| 中间日志 | DD7C5AD32690CC3AE523F265A1553E18F012E615A6676558D88256BB1DAB2ED1 |
| 最终日志 | 022BD4B9EB72489E5DDD6D9890892807061A07877BA9188E91279D3891B81D25 |

日志按字节复制后哈希一致。结束时仅清理本轮四个已核对绝对范围、祖先及子项无链接的测试目录。普通沙箱对这些目录的写入受限，测试和证据保存通过审批工具执行，没有安装或改环境。

## 剩余边界

本轮的“真实”仅指独立 Python 进程中的假 MCP 服务器，未调用用户真实 MCP、模型、网络业务、浏览器或桌面，未重启服务。取消通知可能被服务器忽略，不能保证远端任务停止；远端 HTTP 关闭、长时／高并发、宿主崩溃、启动阶段取消、真实 POSIX、主进程提前正常退出且后代脱离原树、WSL 跨边界回收、Job Object 和完整 OS 隔离未验收。进程仍有存活可能时保留引用、报告错误，不保证所有权限故障都能被强行回收。

Shell 默认 WSL 的三项既有输出失败、旧 PreToolUse 并行契约冲突、符号链接权限、UNC／跨盘实际 I/O 等历史边界继续保留。本轮通过不能替代它们或 V2-01 整体验收；三类主体的进程模块还未统一到 processes.py。
