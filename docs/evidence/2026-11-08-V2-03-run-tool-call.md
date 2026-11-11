# V2-03 工具执行 await 与取消边界定向验证

- 日期：2026-11-08，Asia/Shanghai；执行目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 用户已写入 run_tool_call。本轮核对参数透传、上下文归属、捕获范围及结果提交位置，不修改业务源码、迁移或配置。
- 一次辅助 AST 断言错误地预设存在缺参，实际输出缺参集合为空，失败来自该辅助断言；随后按实际签名重新核对并确认完整函数 AST 与交付实现一致，没有据此修改业务代码。该辅助失败不是业务测试结果。

## 最少必要验证

新建 `tests/v2/test_run_tool_call.py`，无参数化，只有正常返回与执行中取消两个场景；不重跑前批结果事务或旧模块。

```powershell
$testRoot = 'D:\My\MO-Harness\.local\test-tmp\v2-03-run-tool-call-20261108-01'
if (Test-Path -LiteralPath $testRoot) { throw '本次 basetemp 已存在，停止运行' }
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/v2/test_run_tool_call.py::test_tool_sees_committed_running_then_result_is_saved_and_context_restored tests/v2/test_run_tool_call.py::test_cancelled_tool_restores_context_and_leaves_running_without_result --basetemp $testRoot
```

实际结果：**2 passed in 0.28s**，退出 0；[原始输出](2026-11-08-V2-03-run-tool-call.txt)。按前轮已确认的临时目录权限限制获准提升权限后执行。

- 正常路径：实际 await 一个受控 Tool.run。工具内独立读取确认 running 已提交、参数来自最终输入及 active_tool_call 正确；工具修改收到的字典不改变持久输入。返回后调用 succeeded，结果与完成记录重开可读，调用上下文恢复。
- 取消路径：工具进入实际异步等待后取消任务。CancelledError 向上传播；从同一执行任务的 finally 核对 active_tool_call 已恢复，重开后调用仍为 running、版本未伪增为完成、没有结果及结果事件。
- 受控工具不执行文件读写、Shell、模型、MCP 或外部进程；Sandbox 使用 off 且未调用其 run。这不是实际外部工具或进程资源回收验收。
- 结果提交位于捕获范围外、捕获集合与当前 Session 一致由 AST／源码核对；事务失败复用 0097 证据，本轮没有为同一机制重复运行用例。

## 文件身份及清理

验证前后 SHA-256 一致：executor.py 为 `e993487ebf81591e9c64fb6e4d89c3d02c775af8cd9fcfe0e71cfb39d0dc3f8d`；execution_store.py 为 `aeef0a74eb12ee9b6a3baa970d12eed6631dcd89afa05a5cc49f773c7cea6ae3`。

核对绝对目标、全部目录链和 4 个子项均无 ReparsePoint 后，仅删除本次 basetemp 并确认不存在。HEAD `34fac813160fd571d6cc26626d8239911ed0900c`，相关改动未提交；无 Git 写入、安装、构建、全量检测或旧测试重跑。

## 后续边界

下一批在聊天交付版本 6 后置 Hook 记录表及开始／完成／读取方法，尚未写入或运行验证。该记录面向一次 HookEngine.run("PostToolUse") 的登记与返回，不代表所有后台 Hook 命令已完成。实际后置 Hook await、反馈合并、Session 接线、执行检查点、恢复及跨进程中断仍未验收，V2-03 整阶段未完成。

待交付方法及迁移登记做了仅内存替换与 AST 检查：旧片段各唯一匹配，三个新方法没有 await，去掉新方法后其余存储 AST 与当前文件一致。SQL 仅确认语句边界完整，没有执行迁移或待交付方法；内联对照不包含脚本依赖。
