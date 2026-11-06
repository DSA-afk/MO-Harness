# V2-03 第一批：首次验证发现事件正文构造错误

- 日期：2026-11-05，Asia/Shanghai；执行目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 范围：版本 3 SQL、迁移登记、ExecutionStore 和 append_event 的尝试关联。
- 结论：尚未通过。实际第一批源码已写入，但 register_attempt／record_intent 两处把字典直接传入只接收 JSON 文本的 JsonObject，必须修正后继续验证。
- 这两处错误来自 AI 上一轮交付代码；当前 JsonObject 契约未改变，不能通过放宽契约或测试掩盖错误。
- 本轮 AI 只维护测试、规则及证据，没有修改业务源码、SQL、配置、环境或 Git。

## 两次实际运行

第一轮只运行新意图闭环用例及两项直接受版本 3 影响的既有用例：**1 failed, 2 passed in 0.28s**，退出 1；[原始输出](2026-11-05-V2-03-intent-before.txt)。

- 通过：迁移资源清单及版本 1 冻结 checksum；版本 3 初始化重开和现有／新增表集合。
- 失败：register_attempt 在构造事件 payload 时抛出 `ContractError: JSON 正文必须是字符串`。意图写入、重开、重放与冲突断言尚未执行。
- 此时 execution_store.py 的 SHA-256 为 `de8db3148cd697f98cddeec1654c1a904c8333ea49dce3342e93fb3885bdf82a`，五份直接相关业务文件运行前后哈希一致。

初次源码还存在 record_intent 新增分支落在事务上下文外的缩进偏差。首轮没有执行到该分支，因此没有把闭连接异常写成已实测结果。两轮运行之间用户自行修正缩进，并在聊天明确确认；AI 重新读取后保留该变化。

第二轮只运行独立的意图事务用例：**1 failed in 0.21s**，退出 1；[原始输出](2026-11-05-V2-03-intent-scope-before.txt)。该夹具直接准备合法尝试归属，隔离 register_attempt 的已知错误，不替换任何业务函数。真实 record_intent 已执行到 tool_proposed 事件构造，仍因第二处 JsonObject 字典参数失败。

第二轮 execution_store.py 运行前后哈希一致，为 `fc1d492d5241584b5ac02d194300e15fd6067fbc3fb44d6b08b691fad20f61e8`。两次运行之间的源码变化是用户缩进修正，不声称两轮使用相同文件。没有重复运行首轮已知失败或扩大到其他模块。

## 测试维护与修正方案

新增 `tests/v2/test_execution_store.py`：完整闭环用例检查意图提交、重开、同身份重放、参数冲突与事件／outbox 数量；独立用例隔离意图自身的事务路径。只有实际执行到的断言才构成证据。本轮测试初版也沿用了错误的字典构造方式，相关未执行到的测试输入随后已改为有效 JSON 文本，没有修改业务契约。

仅调整两项直接受迁移影响的既有断言：资源清单加入版本 3 的两条 SQL；初始化表集合加入 run_attempts／tool_invocations，原有表和冻结 checksum 断言保留。

待用户写入的业务修正为：execution_store.py 导入 json，两个事件 payload 都使用 `JsonObject(json.dumps(payload, ensure_ascii=False))`。保留已修正的事务缩进，既有身份、事件类型、状态门禁及异常传播不变。补丁在聊天用红绿代码对照交付，不在 docs 保存待复制代码，也未直接覆盖用户业务文件。

## 命令、产物与剩余范围

两次都使用项目 Python 的 `-B -m pytest -q --tb=short -p no:cacheprovider`，唯一测试选择如下：

```text
第一轮：
tests/v2/test_execution_store.py::test_intent_commit_reopen_and_replay_preserve_identity_and_events
tests/v2/test_migration_resources.py::test_initial_resource_matches_frozen_migration_identity
tests/v2/test_task_database.py::test_initialize_reopen_and_commit_with_escaped_path

第二轮：
tests/v2/test_execution_store.py::test_new_intent_keeps_connection_open_through_its_transaction
```

basetemp 分别为事先确认不存在的 `.local/test-tmp/v2-03-intent-review-20261105-r1` 和 `.local/test-tmp/v2-03-intent-scope-20261105-r2`，使用虚构记录和本地临时 SQLite。运行后核对绝对边界、目录链和全部 5／2 个子项，无 ReparsePoint，仅删除本次两个目录并确认不存在；原始失败输出保留。

本批仍未通过；修正后的实际调用、完整重开／去重断言、归属拒绝、事件／outbox 故障原子性及版本 2→3 升级备份仍待必要验证。没有运行全量、真实服务、模型、MCP、构建、安装、Ruff 或类型检查，也未交付第二批实现。

属于第一批普通返工，不新增 progress；最新阶段入口仍为 0089。相关变更未提交，既有差异保留。同步的红绿展示规则不计为业务验证证据。
