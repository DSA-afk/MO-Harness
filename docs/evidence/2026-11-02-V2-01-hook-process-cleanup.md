# V2-01：Windows Hook 超时／取消进程清理修复

- 日期：2026-11-02；执行目录：`D:/My/MO-Harness`；Windows 11 / 10.0.22621，Python 3.12.14，pytest 9.1.1。
- 比较基准：本批开始前的 MO 工作区，而非 Git HEAD。开始时已存在 0064 的未提交 Hook 输入链、Session、测试及文档改动，本批保留；核对时 HEAD 为 `5e483b094119211c0c32549e0fe16893a8750785`。本批未进行暂存、提交、推送或其他 Git 写入。
- 授权及范围：V2 原版既有缺陷持续修复授权；只修改 Hook 超时／取消的进程回收、直接相关测试及过程文档，没有创建通用 processes.py 或修改 Shell／MCP 实现。

## 原版与修改前 MO：触发、后果和根因

冻结 `agentforge_harness/hooks.py` 的 `_run_one` 在 `process.communicate()` 超时或收到取消后调用同步 `_kill(process)`；该函数直接执行 `os.killpg(process.pid, signal.SIGKILL)`，只抑制 ProcessLookupError 和 PermissionError，没有平台分支，也不等待进程回收。修改前 MO 保留此逻辑。

Windows 原生 os 没有 killpg。因此原本应返回 code=None 的超时，和原本应继续传播的 CancelledError，都会被 AttributeError 覆盖；真正清理尚未发生。若 Hook 已启动子进程，它们可能继续运行或持有输出管道。修改前的两个故障夹具没有创建真实进程，只证明异常覆盖，不能据此宣称实际进程树已回收。

原版及修改前 MO 调用链均为：Session 生命周期／`Session._run_one_tool` → `HookEngine.run` → `_run_one` → `create_subprocess_shell` → `wait_for(communicate)` → 超时／取消 → `_kill`。前台超时正常应由 `_merge` 生成非阻塞失败通知；取消应穿过 HookEngine 向调用方传播。0064 已改为前置 Hook 顺序执行，但没有改这段清理链。

本次只读核对冻结文件：`D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018/content/agentforge_harness/hooks.py`，大小 10108 字节，SHA-256 `7a52cb13b36f51c260f94932da428a6a0eb2e4c3862b6a4710eb36f593de31d0`，与 baseline/manifest.json 一致。未运行或修改参考项目及快照。

## 逐函数原来 → 改后

| 位置 | 本批前 MO | 本批后 |
| --- | --- | --- |
| hooks.py / `_run_one` | 超时／取消同步调用 `_kill`，随后返回或抛出 | 创建独立 `_cleanup` 任务并 shield 等待；重复取消不能中断清理，清理后继续传播原取消及消息；超时清理过程中收到取消时，最终按取消传播 |
| hooks.py / `_cleanup` | 无 | Windows 使用独立参数调用 `taskkill /PID <本次Shell PID> /T /F`；隐藏清理工具窗口；保留失败诊断并尽力 kill 主进程，排空剩余管道，等待退出 |
| hooks.py / `_kill` | POSIX SIGKILL 进程组 | 执行 AST 不变，仅从 `_cleanup` 的 POSIX 分支调用；补充的中文说明不改变信号、参数或抑制类型 |
| hooks.py / 错误报告 | 清理异常可能覆盖原结果 | taskkill 启动／退出／等待错误、主进程兜底及管道／退出回收错误形成中文诊断；超时追加到原通知，取消通过 warning 日志保留诊断 |
| tests/unit/test_hooks.py | 同步清理 Mock；Windows 虚构进程只含 pid 和 communicate | 同一行为断言改为等待异步清理；虚构进程补齐 kill/wait 与第二次管道读取，mock taskkill 防止虚构 PID 接触真实主机；保留超时返回失败、取消抛原异常的断言并增加 wait 断言 |
| tests/v2/test_hook_process_cleanup.py | 无 | 16 项定向用例，覆盖 Windows 清理成功／失败、等待上限、重复取消、原异常消息、POSIX 委托及真实四层 Windows 进程树 |

清理工具首次等待 5 秒；清理工具兜底回收、Hook 剩余管道、Hook 主进程等待分别为 2 秒。超时／取消可能额外等待这些清理步骤，不能把配置中的 Hook timeout 解释为含清理在内的绝对返回上限；进程启动及操作系统调度也不包含在这些 await 上限内。

若 Shell 已退出，不再向已回收的旧 PID 发送 taskkill，返回“无法确认后代进程已退出”的诊断。taskkill 失败后即使主进程兜底退出，树清理失败仍保留。POSIX 直接调用 `_kill` 时的原有异常边界保留；通过新清理包装调用时，其他 OSError 转为诊断，避免覆盖超时／取消；原来抑制的两种异常仍由 `_kill` 抑制。

保持：HookRegistration 和配置默认值、Shell 命令、cwd、环境继承、CLAUDE_PROJECT_DIR／AGENTFORGE_HARNESS、stdin JSON、正常输出解码／退出码、非超时通信错误传播、Hook 响应协议、非零退出通知、前置输入链及权限顺序。超时依旧是非阻塞失败通知，没有改成强制拒绝。后台结果仍不合并，drain 仍只做限时等待。本批是行为修复，不是性能优化或通用进程管理重构。

## 定向验证

环境变量：`PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`；每次 basetemp 都在事先确认不存在的独立目录。普通沙箱曾拒绝 `.local/test-tmp` 写入；通过审批工具提升后执行下列已授权定向测试。第一次沙箱命令未启动 pytest，不计为测试结果。

修改前，使用原有两项故障断言：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-hook-cleanup-before-20261102-r1/tmp tests/unit/test_hooks.py::test_native_windows_timeout_should_return_failure_instead_of_cleanup_attribute_error tests/unit/test_hooks.py::test_native_windows_cancel_should_propagate_cancelled_error_after_cleanup
```

实际 **2 failed in 0.35s**，退出 1；均为 os.killpg 的 AttributeError 覆盖原异常。[修改前日志](2026-11-02-V2-01-hook-cleanup-before.txt)。

修复后最终定向命令：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-hook-cleanup-after-20261102-r2/tmp tests/v2/test_hook_process_cleanup.py tests/unit/test_hooks.py tests/v2/test_hook_input_chain.py tests/v2/test_final_tool_input.py -k 'not test_foreground_hooks_run_concurrently_but_merge_in_registration_order'
```

实际 **98 passed, 1 deselected in 5.79s**，退出 0；[最终日志](2026-11-02-V2-01-hook-cleanup-after.txt)。此前首轮同范围 **97 passed, 1 deselected in 5.28s**，随后只增加“所有等待均挂起时仍有界返回”的一项和增强真实进程夹具兜底，[首轮日志](2026-11-02-V2-01-hook-cleanup-after-r1.txt)。两项既有 Windows 故障用例均已通过，没有 xfail，没有把 AttributeError 改为成功预期。

真实验证通过默认 Windows Shell 启动含空格路径中的临时 Python 脚本，再生成子进程及孙进程；孙进程持续写 stdout 并继承管道。用例分别触发真实 3 秒超时和 task.cancel；产品清理返回后、夹具兜底之前，用预先持有的四个进程句柄确认 Shell、Python 父进程、子进程、孙进程全部退出，同时核对 Hook 主进程 returncode。取消保留原消息，超时仍得到原四元组失败结果；不以 taskkill 返回 0 或仅检查 PID 代替实际退出证据。

1 项未选中仍是 0064 已记录的旧 PreToolUse 并行契约测试。其函数与断言没有改，本批未重跑；已知 **1 failed** 的旧证据继续保留于 [0064 证据](2026-11-02-V2-01-hook-final-input.md)。因此不能把本轮结果表述为整个测试库全绿。

`git diff --check` 通过。AST 解析及模块／类重复定义检查通过；将新 `_cleanup`、日志导入／对象去掉并还原 `_run_one` 后，与本批前快照 AST 一致，证明 0064 的输入链／合并逻辑没有混入本批行为改动；`_kill` 仅注释改变。

| 标识 | SHA-256 |
| --- | --- |
| 本批前 hooks.py | 6628c89684cebe2d748df3ff485d315c0cc20d74a2c068eee06b8df6f15aacfc |
| 本批后 hooks.py | e0fdccde2f00bde8a5774cb169b0f3ac2a1b86c0491f8609bacb551cd29a1293 |
| tests/unit/test_hooks.py | 23b02d4c54d8b6f9b30592a88bce8c2f073eebea745b08140d8a813c045114bd |
| tests/v2/test_hook_process_cleanup.py | 786fdd723d45628b71ef627ee3fbf4846b12eec84c7303f6a81c20e84ddd5dcc |
| 修改前日志 | E8412209E4B48B38E2C273C8BA9477D3BE12EAD99A7908DC19AD508C00588D51 |
| 修复后首轮日志 | 70A49581881C85719665E01EF71B7EA20676EF521BA5A3FB83F3FB642ED1579F |
| 修复后最终日志 | 7447DB10B121E63CCA4933ADA55A52647489060BBA97BD7508294C51245CF5F2 |

三份日志均按原字节复制并比对哈希；本批临时目录在结束时核对绝对路径、祖先和子项无链接后，仅清理这三个目录。没有清理其他历史测试产物。

## Shell／MCP 调用边界及未验证范围

- Shell：`Bash.run → Sandbox.run → _kill_group` 已有 Windows taskkill／kill／wait 分支，但清理工具启动错误和等待上限仍需独立审查，不能用本批 Hook 测试代替。未改其实现或重跑 Shell 用例。
- 本地 MCP：`StdioConnection.start → request/notify → close`；单请求超时／取消发送协议取消通知，不应直接杀掉共享服务器；close 按等待／terminate／kill 处理主进程，后代树回收仍需核对。未修改 MCP 协议或进程生命周期。
- `security/processes.py` 尚未建立；本批没有完成三者统一的启动、环境、输出上限、取消及回收管理。
- 本次真实进程验收仅为本机 Windows 正常进程树。Shell 提前退出、后代脱离原树、Job Object、启动阶段取消、宿主崩溃、系统重启和真实 POSIX 均未实际验收；已退出 Shell 的无法确认分支仅由假进程验证诊断。现有 taskkill 方案不等于完整系统隔离。
- 未运行全量、模型供应商、MCP 服务、用户业务命令、浏览器或桌面验收；未重启用户服务，运行中的旧进程不代表已加载本批 Python 改动。V2-01 整体仍进行中。

实现依据仅核对公开 API 含义，不宣称 Claude Code 内部机制：[Microsoft taskkill 文档](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/taskkill)明确 /T 处理指定进程及其子进程、/F 强制结束；[Python 3.12 asyncio 子进程文档](https://docs.python.org/3.12/library/asyncio-subprocess.html)说明 communicate 负责管道交互与退出等待，以及 PIPE 下单独 wait 的阻塞风险。
