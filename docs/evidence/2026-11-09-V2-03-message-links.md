# V2-03 模型消息与工具意图关联定向验证

- 日期：2026-11-09，Asia/Shanghai；目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 用户已写入版本 7 迁移、登记、record_intent 的可选 message_ref 和 get_message_invocation。核对仅有排版差异，相关行为与交付一致；本轮 AI 没有修改业务源码、SQL 或配置。

## 审查与最少必要验证

消息引用核对字段与位置类型；所属会话从任务读取。绑定、调用意图及事件／outbox 共用原事务，消息内的工具调用 ID 或位置只能绑定一次。已有调用重放时核对引用，查询返回当前调用快照，不自动创建或执行。没有发现本批存储的阻塞问题。

在 `tests/v2/test_execution_store.py` 复用现有 records 夹具，只新增两个场景，无参数化：

1. 按消息查询从无记录到可重开读取；保存最终输入后，查询读到当前版本而非最初快照。绑定包含任务所属会话，事件保存引用及真实 attempt_id。同身份重放不增记录，同一消息换随机 invocation_id 被拒绝，无残留意图／事件。
2. 在 tool_proposed 对应 outbox INSERT 注入真实 SQLite 故障，确认调用意图、消息绑定与事件整体回滚；独立连接查不到半份关联。解除故障后可以重新登记同一意图，没有执行工具或 Hook。

本轮精简当前文件的冗余测试：

- 删除 test_new_intent_keeps_connection_open_through_its_transaction：原意图主路径及本轮主路径都实际提交并重开读取，已经能发现相同连接提前关闭问题；该场景没有独立证据缺口。
- 原 test_event_failure_rolls_back_execution_record 的 attempt／intent × task_events／outbox 四个组合改为一个明确的尝试 outbox 回滚场景。新消息意图失败场景覆盖了受影响意图入口、绑定及最晚 outbox 故障，包含已插入事件回滚；不重复较早的事件 INSERT 故障。尝试登记保留自身失败断言。
- 实际删除四个旧场景、增加两个，净减少两个；没有合并用例或隐藏参数化数量。保留原权限／归属、终态及其他独立风险断言，不清理其他模块。旧执行输出与历史 progress 均保留。
- 两个直接相关旧测试仅追加版本 7 和新表名预期；旧场景均未运行。简化后的尝试场景做 AST 核对，确认没有遗留已删除参数引用。

```powershell
$testRoot = 'D:\My\MO-Harness\.local\test-tmp\v2-03-message-links-20261109-01'
if (Test-Path -LiteralPath $testRoot) { throw '本次 basetemp 已存在，停止运行' }
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/v2/test_execution_store.py::test_message_intent_reopens_current_fact_and_rejects_another_execution tests/v2/test_execution_store.py::test_message_intent_outbox_failure_rolls_back_link_and_intent --basetemp $testRoot
```

沿用已确认的临时目录权限限制，获准提升权限后执行。实际 **2 passed in 0.31s**，退出 0；[原始输出](2026-11-09-V2-03-message-links.txt)。本轮没有失败重跑。

新建版本 7 临时库不是生产库升级证据。未执行 Session、模型、业务工具、Hook、MCP 或跨进程中断；事务失败不代替崩溃验收。唯一位置、字段校验及旧无引用路径由源码与既有证据核对，不另展开矩阵。

## 文件身份与清理

验证前后 SHA-256 一致：

- execution_store.py：`beb42cdf0bd71d32895ce774118d7b78cb9d1015b36bb1eee4babbb634f1bdcf`。
- migrations/__init__.py：`876982a17e83ca56b7783f6a0478c5a006015496ccc90570db1ff0712b464c13`。
- 0007_tool_message_links.sql：`e2b1b65d2d2b81fe709fb2ed232833dcce1209478e9b1d84ec85b1ea7532dadf`。
- runtime/loop.py：`a070d048235ed54b3136c5ff3eb66b4686db199fba37597e23839542c89103fd`。

获准提升权限后核对唯一 basetemp 的绝对边界、全部目录链及 4 个子项均无 ReparsePoint，仅删除本轮目录并确认不存在。HEAD `34fac813160fd571d6cc26626d8239911ed0900c`，相关改动未提交；无 Git 写入、安装、构建、全量检查或旧测试重跑。

## 下一批交付及限制

在聊天交付 Session._run_managed_tool 与 _add 返回真实转录 UUID 的补丁：Task／Attempt 以本次参数传入，不保存跨轮次绑定；先提交消息意图，经过现有前置 Hook／最终输入／initial 策略／必要审批，再复用授权、工具及后置 Hook 入口。已有消息调用先停止并要求核对，不自动恢复。普通 _run_one_tool 保留原样。

代码尚未写入或执行。仅做六处旧片段唯一匹配和完整候选 AST 核对：Session 只新增一个单次方法及修改 _add，其他方法 AST 不变；新增方法没有直接 tool.run 或异常捕获包装。对照已读回，未做浏览器渲染验收。

这是单次实际执行分支的接缝，不是完整 Session 接线。当前交付的非执行拒绝暂保留 proposed，不伪造真实 ToolResult 存储；拒绝终态、顺序批次、取消后的消息配对及显式轮次入口仍须在接线时收口。必要转录同步、结果消息检查点、恢复、文件快照／回退与整阶段验收继续未完成。
