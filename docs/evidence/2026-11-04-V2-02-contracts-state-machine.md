# V2-02 第一批：契约与状态机定向验证

- 日期：2026-11-04，Asia/Shanghai。
- 目录：`D:/My/MO-Harness`，Windows PowerShell，项目 `.venv/Scripts/python.exe`，CPython 3.12.14，pytest 9.1.1。
- 范围：`tasks/models.py`、`tasks/state_machine.py` 及无导入副作用的包入口；依据 [V2-02](../stages/V2-02.md)第一批与用户写入的实际源码。
- 结果：**73 passed in 0.14s**，退出 0；[原始测试输出](2026-11-04-V2-02-contracts-state-machine.txt)。
- Git HEAD：`e6d0089921ff76b2d494aaea71f0a47a936b4693`。业务文件由用户写入，仍未提交；本轮 AI 未改业务文件或执行 Git 写入。

## 实际核对与修改

读取最新进度 0081、实际三个任务文件及当前工作区。关键输入、默认值、验证分支和完整迁移表与聊天交付一致；仅有排版差异。本轮新增两份测试，维护阶段契约说明并追加进度记录；原有 V2-01 差异和历史证据保留，没有运行其测试。

被测业务文件在运行前后 SHA-256 一致：

| 文件 | SHA-256 |
| --- | --- |
| src/mo_harness/tasks/__init__.py | e105cb7c582d37458d161f140dbba4ad96e1b1fa3ff9cab0c3d4ba2c55769f37 |
| src/mo_harness/tasks/models.py | 3f5259ebcc46a0275009888f6801f155d434c16c87d619df29c893856b451633 |
| src/mo_harness/tasks/state_machine.py | faa26db5458e6004ca9aeb2e40a7c155483efb4875f020e96e70137b2006e8f2 |

## 测试场景与关键断言

`tests/v2/test_task_contracts.py`：

- 正常记录保留项目入口／实际目录、任务根关联、计划／预算、步骤依赖、调用与逻辑操作身份，版本和事件序号各有含义。
- JSON 键顺序及空白不改变本地快照哈希；中文保持 UTF-8；修改返回的嵌套副本不影响原快照；布尔值与整数的参数哈希不同。
- 拒绝非对象、无效 JSON、重复字段、非有限数值及不可编码 Unicode，不将可变字典当作快照文本。
- 原始字符串／其他状态族枚举不能混入记录；布尔计数、无效序号、状态版本及不支持的格式版本被拒绝；时间要求显式 UTC。
- 拒绝自父任务、无父任务时错误的根 ID、自依赖／重复依赖／可变依赖列表、缺父会话的来源消息位置。
- 最终输入和哈希成对且一致；运行／成功必须有最终输入；确认成功／失败须有结果引用。允许保留执行前失败及 unknown，不伪造成功或已确认取消；冻结记录不能直接赋值改状态。

`tests/v2/test_task_state_machine.py`：

- 开始执行、等待、恢复、步骤依赖等语义路径返回对应条件；预期按契约独立写出，不从实现迁移表生成。
- 任务成功返回安全边界与必需验收条件；函数不接收额外“验收通过”布尔参数。这只能证明接口未把该参数当证据，不能证明实际验收已经运行。
- 任务、调用、步骤终态不能复活；同状态重复迁移、跳过授权／执行／核对及 unknown → running 均被拒绝。
- 规则入口拒绝原始字符串和混用状态族；执行前再次要求授权有效，撤销要记录决策。
- unknown 转为三类确认结果均要求核对；运行后取消与执行前取消区分；执行前失败仍要求保存已知失败结果。
- 进入 recovering／needs_review 可以保留不确定性；离开人工核对状态须有明确处理；步骤成功不代替父任务的成功验收。

## 实际命令

先确认下述 basetemp 不存在，再执行：

```powershell
$env:PYTHONIOENCODING = 'utf-8'
$runTemp = Join-Path (Get-Location) '.local/test-tmp/v2-02-contracts-20261104'
if (Test-Path -LiteralPath $runTemp) { throw '本次测试临时目录已存在' }
& .\.venv\Scripts\python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=$runTemp tests/v2/test_task_contracts.py tests/v2/test_task_state_machine.py 2>&1 | Tee-Object -FilePath 'docs/evidence/2026-11-04-V2-02-contracts-state-machine.txt'
exit $LASTEXITCODE
```

使用授权执行以允许项目证据文件写入。两份测试均为内存计算，不使用 tmp_path、模型、网络、进程或文件业务操作；运行后确认本次 basetemp 实际未生成，因此没有递归删除或清理其他目录。禁用 pytest cache 和 Python 字节码写入。

## 未验证范围

- 未实现或验证 SQLite、条件更新、并发唯一约束、实际 seq 分配、事务事件／outbox、投影补投、迁移或重启恢复。
- 未核验结果引用真实存在、跨记录任务归属、完整依赖环、审批、租约、执行结果或产物；这些是后续存储／业务入口职责。
- TransitionCheck 是应核验的条件清单；测试通过不意味着这些条件已经由数据库事实证明，不能把返回值当作授权或完成结论。
- 未接入 Session、工具执行、CLI／Web 或实际 Hook；未运行其他模块、全量测试、Ruff、类型检查、构建、模型或服务。仅检查本轮测试／文档空白和文档本地链接，不做全量扫描。
