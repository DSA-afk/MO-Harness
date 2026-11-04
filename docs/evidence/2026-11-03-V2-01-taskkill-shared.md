# V2-01：Windows taskkill 共用提取

- 日期：2026-11-03；执行目录：`D:/My/MO-Harness`。
- 授权：用户明确要求“我已经修改了一部分，剩下的你来，并解释一下，为什么这么做”；仅补齐当前 Windows taskkill 共用提取，不扩大为其他业务重构或持续代写授权。
- 比较基准：本轮开始前的 MO 工作区。用户已实现 processes.taskkill_tree、Hook 和 Shell 接入；MCP 仍内联调用，测试仍使用旧 mock 路径。Git HEAD 为 `5e483b094119211c0c32549e0fe16893a8750785`；未进行 Git 写入。

## 实际修改及保持

- `extensions/mcp_client.py`：将 `_stop_process_tree` 的 Windows 工具调用替换为 `processes.taskkill_tree(process, threaded=True)`，保留非空诊断的追加和全部主进程兜底／等待、POSIX 分支；移除已无业务引用的 subprocess 导入，补充中文调用说明。
- `tests/v2/test_hook_process_cleanup.py`、`tests/v2/test_mcp_lifecycle.py`：只将 `hooks.subprocess`／`mcp.subprocess` mock 路径迁移到对应 `processes.subprocess`；原断言、等待上限和真实进程夹具保持。
- `security/processes.py`：只对齐参数缩进并补齐文件末尾换行，执行逻辑保持。用户已完成的 hooks.py、sandbox.py 文本原样保持。
- 本轮保存修改前六份相关源码于会话内存。反向核对 MCP 的工具调用／导入变化后，其余内容一致；两份测试仅路径替换，helper 仅空格／末尾换行。六份相关文件 AST 解析和定向 git diff --check 通过。

本批是结构重构，不是新增原版缺陷修复或性能优化。共用代码减少三处相同工具调用的维护分散；保留异步／线程后端、原参数、诊断、超时和调用方资源所有权。taskkill 成功不是完整进程树已退出的证明；主进程兜底也不会消除前面的树清理失败诊断。

## 定向验证

项目 Python，`PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`；独立 basetemp 事先确认不存在。实际命令：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-taskkill-shared-20261103-r1/tmp tests/v2/test_hook_process_cleanup.py tests/v2/test_shell_process_cleanup.py tests/v2/test_mcp_lifecycle.py::test_windows_tree_stop_is_bounded_and_keeps_failures tests/v2/test_mcp_lifecycle.py::test_exited_windows_pid_is_never_sent_to_taskkill tests/v2/test_mcp_lifecycle.py::test_windows_fallback_and_wait_failures_are_reported tests/v2/test_mcp_lifecycle.py::test_concurrent_close_shares_cleanup_and_cancelled_caller_waits tests/v2/test_mcp_lifecycle.py::test_real_stdio_close_reaps_parent_child_and_local_resources -k 'not posix'
```

实际 **36 passed, 2 deselected in 17.58s**，退出 0；[原始日志](2026-11-03-V2-01-taskkill-shared.txt)，SHA-256 `c0b6a9deb60be0fbd1a1a68ebba9036c5f84e8c57976bb22ac07b50cdefb69e1`。

范围只限本批 Windows 共用调用及直接相关清理：Hook 15 项、Shell 12 项、MCP 9 项。2 项未选中是 Hook／Shell 未改动的 POSIX 分支，没有修改为跳过或删除断言，不代表失败；历史其他失败、跳过继续保留。没有运行全量或其他模块。

关键证明：启动错误、非零退出、清理工具等待超时与回收失败、旧 PID、主进程兜底失败、管道收尾、重复取消和原取消消息仍按既有断言处理。6 项真实用例分别覆盖 Windows Hook、原生 Bash 和本地 MCP 的测试进程回收；在夹具兜底之前核对持有句柄退出。虚构 PID 只交给模拟工具；真实用例只操作本次创建的进程。

日志复制前后哈希一致；核对本轮测试目录的绝对路径处于 `.local/test-tmp` 内、祖先与子项无链接后，仅清理该轮产物。日志及此前证据保留。

## 未验证范围

本轮没有复验实际 POSIX、默认 WSL 跨边界进程、已退出主进程后的后代、脱离树、启动阶段取消、宿主崩溃或完整隔离。没有调用真实供应商、用户 MCP／Hook、UI／桌面或重启服务；现有进程不代表已加载修改。

共用主进程兜底／等待、POSIX 信号和基础输出上限尚未完成；不把本批通过表述为整个 V2-01 或完整进程生命周期验收。
