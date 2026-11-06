# V2-02 第四批：JSONL 投递首次审查与中断验证

- 日期：2026-11-05，Asia/Shanghai；执行目录 `D:/My/MO-Harness`。
- 范围：jsonl_io.py、event_projection.py、EventStore.pending_for_task 与 Transcript 共享追加接缝。
- 实际结果：**1 failed, 4 passed in 0.81s**，退出 1；[原始输出](2026-11-05-V2-02-projection-before.txt)。本批尚未通过，不推进后续模块。
- 本轮 AI 未修改业务源码；新增一份必要风险测试，保留失败证据。未运行其他模块或完整套件。

## 为何需要这些测试

本批跨越数据库确认与文件持久化，包含 Windows 系统锁和进程中断。仅审查无法证明锁在进程强制结束后释放，也不能证明文件已同步但数据库未确认时不重复追加。因此只选择五项直接风险用例，没有为字段映射、参数或其他已覆盖行为另建用例。

## 已验证与实际失败

- 通过：任务事件混入 system 记录后，用户／助手字段及 UUID 链保持，load_messages 只恢复原对话；同步只推进指定 seq，重复同步不追加。
- 通过：文件写入失败不撤销已提交任务，outbox 保留 pending，恢复后可补投。
- 通过：相同 event_id 对应不同日志内容时拒绝确认，不覆盖原日志。
- 通过：独立子进程在文件同步之后、数据库确认之前 os._exit(73)，父进程仍看到 pending；重新投递只核对并确认，日志字节不变。
- 失败：独立子进程在真实文件锁内写入 `{"type":"system","event_id":` 并同步后等待，父进程追加按预期超时；强制结束子进程后，系统锁释放，补投返回 1，但当前恢复逻辑只给残片补换行，留下无效 JSON 行。严格逐行读取抛出 JSONDecodeError。

随后以独立只读连接检查失败夹具，outbox 为 `(attempts=1, delivered_at IS NOT NULL=1, last_error_code=None)`。因此实测后果不仅是格式失败，还包括无效日志被确认投递完成。未运行真实 Hook；严格 JSON 消费端可能受影响属于依据该无效行作出的推断，不记为真实 Hook 故障。

当前代码来自此前交付的恢复逻辑，用户实际写入与该逻辑一致。建议修正为：先独立保存并同步末尾残片，发布完整诊断文件后仅移除该末尾残片，再扫描及补投；完整但缺换行的 JSON 对象只补换行；事件扫描遇到中间坏行明确失败，不确认 outbox。该业务补丁仅在聊天提供，尚待用户写入和验证。

失败用例后追加了“归档残片必须逐字保留”的修复验收断言；该断言位于本次实际失败点之后，尚未执行通过，不将其计为已验证。后续还应针对归档失败不得截断日志做必要验证，不扩大到其他模块。

## 命令及清理

执行目录为项目根，使用 `.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider`，仅运行 `tests/v2/test_event_projection.py`；basetemp 为预先确认不存在的 `.local/test-tmp/v2-02-projection-20261105-r1`。子进程使用同一 Python、项目 src 路径和虚构库／日志，Windows 下使用 CREATE_NO_WINDOW，所有等待有超时，结束后回收。

运行结束后核对临时绝对路径、目录链与 20 个子项，无 ReparsePoint，仅清理本次目录并确认不存在；原始失败输出保留。没有复制或修改用户日志。

业务文件运行前后 SHA-256 一致：

| 文件 | SHA-256 |
| --- | --- |
| jsonl_io.py | 7d60ddcff1f5af42e4c524ecda37f06e67275db179c05e7584e0539f1409e15d |
| event_projection.py | aaf5dfbd8ec15543c5fe11cbaa8cf69d1facec8fb02b666c1d2968609f6fd23b |
| event_store.py | 6e81422bc9a4295f3bbe97f9d69c35d20d6bf86ef9cdc7f0179ace0cff072efd |
| transcript.py | 42108f1bed5b4a1de7fde8340e55840c5d27ec6479651f97f55e276419e7b2dd |

## 当前状态

属于第四批普通返工，不新增 progress；最新稳定里程碑仍为 0086。HEAD 为 `e6d0089921ff76b2d494aaea71f0a47a936b4693`，相关变更未提交，本轮无 Git 写入，既有差异保留。

未验证修正方案、真实 Hook 接入、POSIX 锁、断电／介质故障、安装分发、Session／Worker、真实模型或 MCP；已有独立进程证据仅覆盖上述两个具体中断窗口。
