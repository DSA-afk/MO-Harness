# V2-03 后置 Hook 开始与返回存储定向验证

- 日期：2026-11-08，Asia/Shanghai；执行目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 用户已写入版本 6 posttool_runs 表、迁移登记及 begin_posttool_run／complete_posttool_run／get_posttool_run。本轮 AI 未修改业务源码、迁移或配置。

## 审查及最少必要验证

开始入口核对完整完成快照、任务可推进状态及既有工具结果绑定，同一调用不重复登记；完成入口不重新限制任务状态，保存实际返回且不改工具结果／调用版本。开始与完成均复用短事务和 append_event，不跨外部 await。未发现阻塞本批交付的问题。

新建 `tests/v2/test_posttool_runs.py`，只有两个场景，无参数化：

1. 一次后置 Hook 记录的生命周期：从无记录到已登记无返回，再到已确认返回，均可重开读取；重复开始拒绝，相同返回补存不增事件，冲突返回拒绝覆盖。事件仅保存调用／结果引用和真实 attempt_id；工具完成快照及正文不变。
2. 在 tool_posttool_completed 对应 outbox INSERT 注入真实 SQLite 故障。返回正文、完成时间及完成事件整体回滚，仍为原 pending 记录，已保存工具结果保持；移除故障后只补存同一内存返回，没有重新登记或执行 Hook。

两个直接相关旧测试只追加版本 6 清单与 posttool_runs 表名预期，没有新增或执行旧测试。没有冗余的新参数矩阵；没有扫描或清理其他模块的测试。已覆盖的通用升级、结果绑定及工具结果事务不重跑；绑定拒绝与等待期间任务停止可由当前调用及分支审查确认，不另增用例。

```powershell
$testRoot = 'D:\My\MO-Harness\.local\test-tmp\v2-03-posttool-store-20261108-01'
if (Test-Path -LiteralPath $testRoot) { throw '本次 basetemp 已存在，停止运行' }
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/v2/test_posttool_runs.py::test_posttool_reopens_pending_then_completed_without_changing_tool_result tests/v2/test_posttool_runs.py::test_posttool_completion_outbox_failure_keeps_pending_and_real_result --basetemp $testRoot
```

首次在创建 basetemp 时发生沙箱 WinError 5，两个场景均在 setup 阶段退出，业务断言未运行。经提升权限获准后，同一命令实际结果 **2 passed in 0.41s**，退出 0。[原始输出（含首次失败）](2026-11-08-V2-03-posttool-store.txt)。

fixture 使用本轮全新版本 6 临时库，不是既有生产库升级验证。正文和 Hook 聚合返回由测试提供，没有执行 Read、HookEngine.run、外部进程、模型、MCP 或审批 UI。没有跨进程中断验收，不将同进程事务失败代替崩溃证据。

## 文件身份及清理

验证前后以下 SHA-256 一致：

- executor.py：`e993487ebf81591e9c64fb6e4d89c3d02c775af8cd9fcfe0e71cfb39d0dc3f8d`。
- execution_store.py：`d18e230efddf039d608d44a680dd6eedfdfd6582cd1a29812319632c42154d27`。
- migrations/__init__.py：`ab96044ea4ea3bf9db53f1dedfc55ec5de3bc8d64fd1a01759d18a4fbc5012ad`。
- 0006_posttool_runs.sql：`d6c1555436fdfbe3f8cd737d622dbfcb430bf363eddc92ca48b8e11f23db6ce5`。

默认沙箱无法枚举本轮提升权限生成的临时目录。获准提升权限后，核对绝对目标位于项目专属 test-tmp 内、全部目录链及 4 个子项均无 ReparsePoint，仅删除本次 basetemp 并确认不存在。原始执行日志和旧进度保留。

HEAD `34fac813160fd571d6cc26626d8239911ed0900c`，相关改动未提交；无 Git 写入、安装、构建、全量检测或旧模块重跑。

## 后续交付边界

接着在聊天交付 executor.py 的 run_posttool_hook：核对会话、目录、转录路径与模式归属；从数据库读取真实结果，开始记录提交后 await PostToolUse，返回先保存再报告及拼接反馈。反馈不覆盖真实结果；取消／引擎异常／保存失败继续传播，不自动重跑。

待交付代码仅做内存替换与 AST 核对：两处旧片段唯一匹配，只增加 asdict 导入和一个异步函数，函数仅含一次 await 且没有捕获包装；移除新增内容后原模块 AST 不变。确认开始 → await → 完成保存 → report → 阻断事件的调用顺序，以及两处测试预期与实际文件一致。对照内容已读回；未进行浏览器渲染验收，也未导入或执行待交付函数。

这段运行时代码尚未由用户写入，不构成实际 Hook await、取消传播或反馈运行验收。调用方的转录同步、成功 UI、Session 接线、模型消息配对、执行检查点、恢复及跨进程中断仍需后续实现／验证。V2-03 整阶段未完成。
