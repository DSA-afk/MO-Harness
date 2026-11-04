# V2-01：Shell 超时／取消清理与讲解规则

- 日期：2026-11-02；目录：`D:/My/MO-Harness`；Windows 11 / 10.0.22621，Python 3.12.14，pytest 9.1.1。
- 当前阶段：V2-01 第四批。沿 0065 接续，本批完成 Shell 已知生命周期缺陷修复和本地 MCP 边界审查，未完成整个阶段。
- 比较基准：本批修改前 MO 工作区。此前 Hook、Session、测试及文档未提交改动全部保留。核对 HEAD 为 `5e483b094119211c0c32549e0fe16893a8750785`；本批没有 Git 写入。
- 用户明确要求将具体代码讲解规则写入：AGENTS.md 和项目 Skill 已同步。即使修复直接落盘，聊天仍必须给原版致错代码、具体触发及后果、修改前后代码与逐段解释，不能仅给摘要／链接。规则维护本身不另建 progress。

## 冻结来源与调用链

只读核对冻结目录 `D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018/content`：

| 文件 | 字节数 | SHA-256（与 manifest 一致） |
| --- | ---: | --- |
| agentforge_harness/sandbox.py | 6062 | a042bef7ebdd9a4fd5c08c0367e02d4af279faddb01b79cfa42238b121ec51ce |
| agentforge_harness/mcp_client.py | 24105 | a2a32b327fccb5b64348a32bdf783db1399d71afde713c527bf7faba650f80db |

原版与修改前 MO 的 Shell 链均为：Session 工具调用 → Bash.run（毫秒换算、结果整理）→ Sandbox.run → argv／scrubbed_env → 独立进程及输出 pump → wait_for(process.wait) → 超时／取消时 _kill_group。Shell 的 Windows 分支已经调用 taskkill，与 Hook 原版直接调用 os.killpg 的缺陷不同，不能混为同一问题。

## 问题如何触发与影响

1. **清理工具错误覆盖原结果**：taskkill 无法启动时，_kill_group 直接抛 OSError。Sandbox.run 的超时／取消处理在 await 处中断，取消不能继续按原类型传播，pump_task.cancel 也未执行。FileNotFoundError、PermissionError 由模拟进程实际复现；没有伪造真实主机权限故障。
2. **清理等待无限期挂起**：killer.wait 和 Windows 主进程 wait 都没有超时。模拟两者永久等待，由测试外层 0.3 秒看门狗中断旧实现；修复后每个等待自身有明确上限。不是声称本机真实 taskkill 已经发生永久卡死。
3. **忽略树清理结果**：旧代码不检查 taskkill 退出码；即使仅主进程兜底退出，也无法向调用者区分后代是否已退出。原 Bash 工具会把正常超时写成“进程已终止”，因此清理失败不能继续走同一个正常超时结果。
4. **重复取消打断回收**：_kill_group 直接在被取消的调用任务内 await。清理期间第二次 task.cancel 会打断清理，并在执行 pump_task.cancel 之前离开；两个定向分支分别覆盖最初超时和最初取消。
5. **输出收尾吞掉用户取消**：主进程正常退出后，原代码同时 suppress TimeoutError 和 CancelledError。若这时用户取消正在等待管道 EOF 的调用，取消会被吞掉并返回正常 ShellResult，已由定向用例复现。
6. **退出状态／失败诊断不足**：已退出的旧 PID 仍被传给 taskkill，存在 PID 复用风险（未制造实际误杀）；POSIX 两轮等待耗尽仍返回 None，无法表示清理未确认。这些边界由假进程及信号对象核对，不当作真实 POSIX 验收。

修改前新增集为 11 项 V2 目标回归失败，不等于 11 个独立原版漏洞。其中返回字符串及清理失败 RuntimeError 的断言规定本批新增的诊断方式；旧实现返回 None 的失败不能单独证明发生了真实后代残留。真实后代回收另由原生 Windows 用例验证。

## 逐函数原来 → 改后

| 位置 | 本批前 MO | 本批后 |
| --- | --- | --- |
| Sandbox.run / 等待与异常 | 仅 process.wait 的取消进入清理，输出收尾吞取消 | 两个等待阶段统一捕获取消；正常输出 EOF 限时等待只抑制 TimeoutError |
| Sandbox.run / cleanup | 在当前任务直接等待清理，输出任务只 cancel 不 await | 独立任务同时完成树清理与输出收尾，shield 并持有任务直到结束；重复取消保留第一次消息，超时清理中收到取消则最终按取消传播 |
| Sandbox.run / 失败 | 外部清理异常直接覆盖原上下文，未表示非零树清理结果 | 诊断写 warning；取消仍抛原 CancelledError；超时清理未确认时抛带原因 RuntimeError，避免误报“进程已终止” |
| Sandbox.run / finally | 没有统一输出任务收尾 | 正常、取消、清理失败和其他异常退出均收尾输出读取任务；取消和树清理失败在受保护任务内先完成收尾 |
| _kill_group / Windows | 无界等待、忽略退出码 | 首次等清理工具 5 秒，工具兜底回收 2 秒，主进程回收 2 秒；检查退出码，记录启动／kill／wait 错误；旧 PID 已退出时不发送树清理 |
| _kill_group / POSIX | TERM → KILL，每次 2 秒，但耗尽无报告 | 升级顺序和上限保持；信号错误及耗尽等待形成诊断字符串 |
| tests/unit/test_sandbox.py | 直接设置“清理后的”returncode 作为初始状态 | 从活进程开始，由模拟 taskkill 设置清理后状态；保留 taskkill 参数、kill 次数、wait 次数及 POSIX 信号顺序断言，补 hidden 标志断言 |
| tests/v2/test_shell_process_cleanup.py | 无 | 13 项目标用例，含 2 项真实 Windows Git Bash 进程树验证 |

_kill_group 是私有函数，返回值从 None 改为诊断字符串；ShellResult 三个字段、Bash.run、argv、环境过滤、配置默认值、正常退出输出及成功清理后的部分超时输出保持。新增普通超时清理失败的 RuntimeError 由现有 Bash.run 异常传播边界交给上层处理，未增加工具协议字段或修改权限／审批顺序。本批为行为修复，未创建 processes.py，也未声称性能优化或三类主体统一完成。

## 实际定向验证

统一环境变量为 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`；使用 `python -B` 和 `-p no:cacheprovider`；每次 basetemp 为事先确认不存在的项目 `.local/test-tmp` 独立目录。沙箱下写入受限，通过审批工具执行已授权测试及证据保存，没有安装依赖或修改环境配置。

修改前：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-shell-cleanup-before-20261102-r1/tmp tests/v2/test_shell_process_cleanup.py -k 'not test_real_bash_timeout_and_cancel_reap_owned_tree'
```

实际 **11 failed, 2 deselected in 2.13s**，退出 1。[修改前日志](2026-11-02-V2-01-shell-cleanup-before.txt)。没有运行故障版的真实树清理用例；虚构 PID 全部交给模拟 taskkill。

首轮修复后，选择新文件、test_sandbox.py、test_tools_shell.py：实际 **5 failed, 74 passed, 1 skipped in 25.56s**。[首轮日志](2026-11-02-V2-01-shell-cleanup-after-r1.txt)。11 项模拟回归均通过。两项新增真实用例未就绪，另有三项原有输出断言失败，调查发现默认 bash 是 `C:/WINDOWS/system32/bash.exe`，进入 WSL 并向输出混入包含 UTF-16 字节的启动警告；Windows Python 路径不能直接作为其 Linux 程序路径。

为分类三项既有失败，在独立测试进程中，将本轮保存的修改前 MO sandbox-before.py 编译并执行到该进程的 sandbox 模块，再调用 pytest.main 仅运行以下三项。没有覆盖任何业务文件，也没有运行或改写冻结参考目录：

```text
tests/unit/test_tools_shell.py::test_real_bash_combines_streams_and_handles_exit_status_or_no_output
tests/unit/test_tools_shell.py::test_real_long_output_is_capped_and_spilled
```

前一项含两个参数，合计实际 **3 failed in 5.80s**。[原实现环境复核日志](2026-11-02-V2-01-shell-cleanup-environment-before.txt)。失败同为 WSL 提示混入输出，证明不是本批进程回收改动引入；原测试文件和断言完全未改，也没有过滤告警、xfail 或跳过它们。

发现本机另已安装 `E:/Git/Git/bin/bash.exe`。新增真实用例仅将本测试实例的 argv Shell 路径指向 Git 安装目录内的 Bash；仍实际执行 Sandbox.run、scrubbed_env、管道及 Windows taskkill。没有修改 PATH、默认 Shell、WSL 或业务配置。该隔离验证不能充当默认 WSL 验收。

最终命令：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-shell-cleanup-after-20261102-r2/tmp tests/v2/test_shell_process_cleanup.py tests/unit/test_sandbox.py tests/unit/test_tools_shell.py
```

实际 **3 failed, 76 passed, 1 skipped in 21.20s**，退出 1。[最终日志](2026-11-02-V2-01-shell-cleanup-after.txt)。本批新文件 13 项全部通过，无 deselected；三项失败即上述默认 WSL 既有输出问题；一项 skip 为本机无法运行 bubblewrap，沿用真实隔离门槛。不能宣称定向集全绿或完整沙箱隔离通过。

真实 Windows Git Bash 两项分别触发 3 秒超时和带消息 task.cancel，启动 Bash → 临时 Python 父进程 → 持续向继承 stdout 写入的子进程；预先持有三个进程对象句柄。产品返回／传播取消后、夹具兜底清理之前，所有句柄均报告已退出，Bash returncode 已设置；超时保留 ready 输出及超时标志，取消保留原消息。原有真实 Python 父子树与 Bash 工具超时用例也通过，但默认 WSL 的完整 Linux 后代边界不由这些结果证明。

`git diff --check`、AST 解析、重复定义检查通过。相对本批前 MO，执行 AST 只改变 Sandbox.run、_kill_group 和日志对象；模块说明文字另有纠正，argv、scrubbed_env、ShellResult 等保持。MCP、Bash 工具及其原有测试无 diff；前一批 hooks.py SHA-256 仍为 `e0fdccde2f00bde8a5774cb169b0f3ac2a1b86c0491f8609bacb551cd29a1293`。

| 标识 | SHA-256 |
| --- | --- |
| 本批前 sandbox.py | B7700B9975ECE4303AC85A0B5D6F0C46082D3D653A61ADC1ECC8D2677BCF53D9 |
| 本批后 sandbox.py | 1B52F6D50AA3B2ED602EF5F48851D6DBC993DCF60E45D73CA935CF2AC6146EDF |
| tests/unit/test_sandbox.py | F189F1E7CD6C1285EED307FFE4192543FA423B378F42543EBA636DA5C5A23B80 |
| tests/v2/test_shell_process_cleanup.py | 6E6EDC98116B6D81537609BC9B75ADEBDC0E453C9060642D2D071554333DB908 |
| 修改前日志 | BC436C793235EB2817D9E6E4DB61ACED2381800917A26A69D1B3CE72BE974F77 |
| 修复首轮日志 | 7265248A6C64ED78ECD02AA18FE610C41EF0CB5BEC9D69ABB02E75C51CF41421 |
| 原实现环境复核日志 | F0E6ABFBF3146135DFC157B999E31D10AE5A2B32BF0D1882FA742242D4B87688 |
| 修复最终日志 | 5C56692A63D32F9658973CC37C9B622648FA1FC4024236E5AD343E67C13BEA85 |

四份日志按字节复制并核对哈希。结束时仅清理本批四个已核对绝对路径边界、祖先及子项无链接的临时目录，不清理历史产物或用户配置。

## 本地 MCP 审查与剩余边界

MCP 当前版本字段为 `2025-06-18`。源码链 `StdioConnection.request → notifications/cancelled` 与 `McpServer._connect／close → StdioConnection.close` 必须区分：正常单请求取消只取消该 requestId，不应直接杀掉共享服务器。对应 [2025-06-18 Cancellation](https://modelcontextprotocol.io/specification/2025-06-18/basic/utilities/cancellation) 定义按请求通知；[Lifecycle](https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle) 将连接关闭定义为 stdin EOF、合理等待、TERM、KILL 的独立流程。这是读取公开协议和当前源码，不是 Claude Code 内部实现结论。

待下一批定向验证：close 仅升级处理主进程，最后 kill 后无界 wait，异常／取消可能中断 reader 和日志收尾；request 的写入在异常处理之外，且通用取消逻辑会覆盖 initialize，而协议不允许客户端取消 initialize 请求。不能把这些审查发现写成已修复或已有真实 MCP 验收。

未运行全量、真实模型供应商、真实 MCP 服务、用户业务命令、浏览器或桌面验收；没有重启用户服务。启动阶段取消、宿主崩溃、主进程提前退出后的后代、脱离树的进程、WSL 跨边界回收、真实 POSIX、Job Object 与完整 OS 隔离均未完成。
