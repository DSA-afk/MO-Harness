# V2-03 工具结果正文与引用存储定向验证

- 日期：2026-11-08，Asia/Shanghai；目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 用户已写入版本 5 tool_results 表、迁移登记、_saved_tool_result、record_tool_result 和 get_tool_result。本轮 AI 没有修改业务源码、SQL 或配置。

## 审查与最少验证

新建 `tests/v2/test_tool_results.py`，只保留两个场景，无参数化。另在两个直接相关旧测试中更新版本 5 清单及 tool_results 表名预期，没有新增或执行旧测试。没有重跑通用升级、旧授权／running 或其他模块。

```powershell
$testRoot = 'D:\My\MO-Harness\.local\test-tmp\v2-03-tool-results-20261108-01'
if (Test-Path -LiteralPath $testRoot) { throw '本次 basetemp 已存在，停止运行' }
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/v2/test_tool_results.py::test_result_reopens_same_submission_reuses_fact_and_conflict_cannot_overwrite tests/v2/test_tool_results.py::test_result_outbox_failure_rolls_back_body_state_and_event --basetemp $testRoot
```

实际结果：**2 passed in 0.29s**，退出 0；[原始输出](2026-11-08-V2-03-tool-results.txt)。沿用已确认的沙箱临时目录限制，获准提升权限后执行。

1. 使用真实权限及运行登记入口建立 running 快照，再提交受控 ToolResult 样本。完成状态、版本、输入绑定和结果引用重开可读；事件只携带引用；同结果补存不增加记录，冲突正文被拒绝且不覆盖。
2. 在 tool_result_saved 对应 outbox INSERT 注入真实 SQLite 故障。正文、完成状态及事件整体回滚，调用仍为原 running，读取结果为 None。移除故障后仅补存内存中同一错误返回样本，成功得到 failed 及可重读正文，没有重跑工具。

fixture 创建的是本轮新版本临时库，不是既有生产数据库升级验收；通用升级路径复用既有证据，本轮没有重新运行。正文由测试提供，没有调用 Read／Write、模型、MCP 或真实外部进程，也不等同于运行时已经捕获实际工具结果。

## 代码身份及清理

验证前后 SHA-256 一致：

- execution_store.py：`aeef0a74eb12ee9b6a3baa970d12eed6631dcd89afa05a5cc49f773c7cea6ae3`。
- migrations/__init__.py：`90b241649111bab25bbed5d6bca10a8e6f9a0a9b70e6df7e00203fa458e23a5e`。
- 0005_tool_results.sql：`0bb87b4a52581ba953cae3f956ab7cf0aa8adff076f55c98d34978dbc7f92ede`。
- executor.py：`73f32f6fd728dd75462bb30b860e2883267663794c657b6c0a6aa181b80fcf02`。

清理首次因自动权限审批超时而未启动命令；工具允许的一次重试获准后，重新核验绝对目标、全部目录链和 4 个子项均无 ReparsePoint，仅删除本轮 basetemp 并确认不存在。未删除其他测试产物或历史证据。

HEAD `34fac813160fd571d6cc26626d8239911ed0900c`，相关差异未提交；无 Git 写入、安装、构建、全量检测或旧测试重跑。

## 后续边界

接着在聊天交付 run_tool_call，将本次运行登记、实际 tool.run 及结果提交串接；这段业务代码本轮尚未写入或运行验证。取消／未捕获异常、结果提交失败及后置 Hook 事实需在实际执行路径继续核对。Session、PostToolUse 状态、执行检查点和恢复仍未完成，V2-03 整阶段未完成。

待交付片段已做仅内存替换及 AST 核对：4 处旧片段唯一匹配，新增函数语法有效且只有一次 tool.run 的 await；结果提交位于工具异常捕获范围外，捕获类型与当前 Session.TOOL_CRASHES 一致。去掉新增函数及必要导入／模块说明变化后，其余 AST 与当前文件一致。没有导入或执行这段待交付业务代码，也没有写回 executor.py。
