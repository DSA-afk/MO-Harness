# V2-02：本机存储闭环定向验收

- 日期：2026-11-05，Asia/Shanghai；执行目录 `D:/My/MO-Harness`。
- 范围：[V2-02](../stages/V2-02.md)四批本机存储及兼容日志闭环，按 [ADR-0011](../decisions/ADR-0011-task-control-context-and-projection-boundaries.md)核对实际消费者。
- 结论：当前本机源码运行范围完成定向验收；不是完整持久任务执行系统、安装分发或真实服务验收。
- 本轮只新增一项受控 Hook 进程兼容测试：**1 passed in 0.46s**，退出 0；[原始输出](2026-11-05-V2-02-hook-compat.txt)。既有各批证据分别保留，不汇总成一次整套测试结果。
- HEAD `e6d0089921ff76b2d494aaea71f0a47a936b4693`，阶段源码／测试／文档仍未提交；本轮未改业务源码、SQL、配置或环境，也未执行 Git 写操作。

## 收口条件与已有证据

| 当前条件 | 实际依据与边界 |
| --- | --- |
| 契约、非法迁移及终态保护 | [第一批证据](2026-11-04-V2-02-contracts-state-machine.md)；当前三个任务文件哈希仍与该记录一致。TransitionCheck 只返回待核验条件，不证明审批、执行或完成验收通过。 |
| SQLite 短事务、重开、迁移失败回滚和升级备份 | [数据库证据](2026-11-04-V2-02-database.md)、[资源拆分回归](2026-11-05-V2-02-migration-extract.md)和[版本 2 接入验证](2026-11-05-V2-02-events.md)。源码资源身份和配置已核对；未构建或安装发行包。 |
| 任务、计划／预算／步骤保存，请求去重及版本条件写入 | [任务存储证据](2026-11-04-V2-02-task-store.md)；随后事件接入及直接影响的原子性／并发用例见第三批证据，不能只用接入前结果证明现状。当前 task_store.py 与第三批哈希一致。 |
| 事件、每任务 seq、outbox 同事务提交与失败回滚 | [第三批证据](2026-11-05-V2-02-events.md)；当前 database、task_store、两份 SQL 及迁移清单哈希与该记录一致。没有通用任务状态修改入口。 |
| 稳定身份补投、消息读取兼容及具体中断窗口恢复 | [首次投递验证](2026-11-05-V2-02-projection-review.md)及[残片修复回归](2026-11-05-V2-02-projection-fix.md)。首次 1 failed／4 passed 保留，修复相关 6 项通过；当前四份相关源码哈希与修复记录一致。 |
| 实际 Hook 协议通路可读取混合日志，不增加无消费者的任务屏障 | 本轮新增测试通过真实 HookEngine 启动受控 Python 进程，读取 stdin 中的 transcript_path 并严格解析日志。只消费消息的 Hook 在任务事件投递前后均可工作；下文限定其证明范围。 |

这些是不同时间、不同范围的证据。没有因阶段收尾重跑旧模块，也没有全量测试、扫描、Ruff、类型检查、构建或安装。

## Hook 接缝核对

当前 `runtime/loop.py` 的 Session 仍通过 `Transcript.append` 记录消息；该方法同步调用共享 `append_jsonl`，写入完成后才返回。Stop 在最终助手消息写入后运行；PostToolUse 直接获得本次工具名称、最终输入及结果字段，其调用发生在统一工具结果消息写回之前，保持既有顺序。UserPromptSubmit 在用户输入入历史前运行，也不改成读取本轮尚未写入的输入。

`HookEngine.run` 提供 session_id、transcript_path、cwd、permission_mode、事件名及事件字段，不负责提交任务或自动驱动 outbox。当前仓库调用链没有发现消费 task_event 的 Hook，也没有持久任务到这些 Hook 的 task_id／seq 关联；项目 `.claude` 中只有 Agent 定义，没有项目 Hook 配置。此核对不能推断用户目录或其他工作区中的任意外部 Hook 行为。

因此，本阶段保留已有显式 `flush_task(task_id, through_seq=...)`，不把它强接到每个消息 Hook。后续出现依赖任务事件的实际消费者时，由拥有已提交任务位置的调用方先同步，失败就停止该消费路径；不撤销任务提交或重跑工具。本轮没有新增回调、配置、接口或运行时任务入口。

## 本轮唯一新增测试

在 `tests/v2/test_event_projection.py` 追加 `test_real_message_hook_reads_transcript_before_and_after_task_projection`，复用该文件已有临时数据库／任务夹具：

1. 通过真实 Transcript 写入两条含中文 text 块的用户／助手消息；提交事件仍在 outbox pending。
2. HookEngine 启动带空格路径的受控 Python 脚本，脚本从真实 stdin 协议取日志路径，逐行严格解析 JSON，再只选择 user／assistant 的 message 正文。
3. 第一次 Hook 消费成功，outbox 仍 pending，证明该消息消费路径未隐式等待或投递无关任务事件。
4. 明确 flush 到已提交 seq=1，再运行同一个 Hook。此时可见的记录类型从 user／assistant 变成 user／assistant／system；两次消息正文及 session_id、事件名、stop_hook_active 均与独立预期一致。
5. 每次结果都必须可解析且无拦截，并在 finally 中关闭引擎。进程超时为 5 秒，使用隔离 Python；不接用户脚本、模型、MCP、网络或业务服务。

该用例验证真实 Hook 进程、载荷和新增混合日志之间的兼容边界。它不是用户外部 Hook 的策略验收，也不是 Session 自动建立任务、自动投递事件或完整工具执行集成验证。

## 命令、产物与源码保持

本轮测试命令，执行前确认独立 basetemp 不存在，并核对目录链无链接：

```powershell
$env:PYTHONIOENCODING = 'utf-8'
$runTemp = Join-Path (Get-Location) '.local/test-tmp/v2-02-hook-compat-20261105-r1'
& ./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=$runTemp tests/v2/test_event_projection.py::test_real_message_hook_reads_transcript_before_and_after_task_projection 2>&1 | Tee-Object -FilePath 'docs/evidence/2026-11-05-V2-02-hook-compat.txt'
```

首次命令被默认执行沙箱拒绝证据文件写入，未产生测试输出或临时目录；随后以授权执行完成上述唯一用例，不记为业务测试失败。运行后核对绝对目标、目录链及 5 个子项，无 ReparsePoint，仅删除本次目录并确认不存在。字节码和 pytest cache 均禁用。

以下六份直接相关业务源码在测试前后 SHA-256 一致：

| 文件 | SHA-256 |
| --- | --- |
| storage/jsonl_io.py | 54ea1b29eac81eb6cc275fd1b46859a28b2ef5838c4aa3bf1f6c28dc46292c72 |
| storage/event_projection.py | aaf5dfbd8ec15543c5fe11cbaa8cf69d1facec8fb02b666c1d2968609f6fd23b |
| storage/event_store.py | 6e81422bc9a4295f3bbe97f9d69c35d20d6bf86ef9cdc7f0179ace0cff072efd |
| storage/transcript.py | 42108f1bed5b4a1de7fde8340e55840c5d27ec6479651f97f55e276419e7b2dd |
| security/hooks.py | d623cd931f4f3ef0e22d05d0354e77ea726d454d86244bd7339aa7b5d22dab0b |
| runtime/loop.py | a070d048235ed54b3136c5ff3eb66b4686db199fba37597e23839542c89103fd |

## 验收结论与剩余边界

按既定最小闭环，V2-02 在本机源码范围完成：任务／计划／步骤可保存重开，请求身份和版本条件生效，事件／outbox 与事实同事务，必要兼容日志可补投，消息读取及受控 Hook 进程消费保持兼容。没有发现需要继续修改本阶段业务实现的问题。

实际安装分发资源、任意外部 Hook、POSIX 锁、断电／介质故障均未验证；这些限制保留，不以源码资源可读或受控进程结果替代。SQLite 与 JSONL 不构成跨介质原子事务，任务事件库也不能重建全部原始聊天正文。

Session／CLI／Web／Worker 未接入完整持久任务；执行授权、工具结果核对与副作用恢复属于 V2-03，执行权、持久取消和后台调度属于 V2-04。预算仍是存储快照，结构性迁移条件不是业务核验器。V2-02 完成不表示这些后续能力已经实现，也不自动进入下一阶段。
