# V2-02：JSONL 中断残片修复与必要回归

- 日期：2026-11-05，Asia/Shanghai；执行目录 `D:/My/MO-Harness`。
- 实际结果：**6 passed in 0.57s**，退出 0；[原始输出](2026-11-05-V2-02-projection-fix.txt)。
- 范围：jsonl_io 尾部恢复及其事件投递调用链。只选择本次修复直接影响的用例，没有重跑第三批、全文件或全项目套件。

## 修正与文件归属

用户明确授权 AI 直接修改本次问题。最初读取仍是旧实现，尝试应用补丁时旧上下文已不存在；立即重新读取发现 jsonl_io.py 已变成先前给出的完整修正版。核对后保留该现场，没有重复覆盖或修改其他业务源码。本轮实际补充必要测试并记录结果。

原实现给不完整尾部补换行后继续确认投递，留下不可解析行；修正版先将原始尾部写入独立 `.partial`、flush／fsync 并关闭，再发布 `.interrupted-*.bin`，随后只截去日志的这段无效尾部并同步。完整对象缺换行时仅补换行，已有完整前缀保持。事件扫描遇到中间坏行明确失败，异常经 EventProjection 保留 outbox pending。

写入顺序、接口及异常边界与聊天提供的完整 diff 一致。锁、稳定事件身份、消息字段、数据库提交和 Hook 调用顺序没有在本次修改中调整。

## 六项必要验证

1. 强制结束持有真实文件锁、已经写入半条 JSON 的独立进程后，锁释放；日志恢复为逐行合法对象，旧消息前缀不变，残片存档逐字一致，事件只出现一次。
2. 独立进程在文件同步之后、数据库确认之前退出，再次投递不重复追加。
3. 模拟残片存档同步失败，原日志含残片的全部字节不变，事件保留 pending；恢复后可以补投。
4. 模拟存档发布失败，同样不截断原日志、不误确认；恢复后原始残片完整保留。两种归档故障用例使用超过 8192 字节的残片，顺带验证向前分块定位完整前缀。
5. 已完整写入但缺末尾换行的同一事件，只补换行并确认，不归档或重复追加。
6. 中间坏行导致投递明确失败，不改写原日志，也不确认 outbox。

前三批逻辑、写入失败基本分支和消息映射没有重新测试。此前 [1 failed／4 passed 的证据](2026-11-05-V2-02-projection-review.md)及原始输出保留，不回写或删除；本次关闭其中的实际失败点。

## 实际命令及产物

```powershell
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
$runTemp = Join-Path (Get-Location) '.local/test-tmp/v2-02-projection-fix-20261105-r2'
if (Test-Path -LiteralPath $runTemp) { throw '本次测试临时目录已存在' }
& ./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=$runTemp tests/v2/test_event_projection.py::test_killed_partial_writer_releases_lock_and_recovery_restores_valid_jsonl tests/v2/test_event_projection.py::test_process_exit_after_file_sync_before_database_ack_does_not_duplicate tests/v2/test_event_projection.py::test_archive_failure_preserves_log_and_pending_until_retry tests/v2/test_event_projection.py::test_complete_record_without_newline_is_reused_without_archiving tests/v2/test_event_projection.py::test_invalid_middle_line_blocks_ack_without_rewriting_log 2>&1 | Tee-Object -FilePath 'docs/evidence/2026-11-05-V2-02-projection-fix.txt'
exit $LASTEXITCODE
```

测试使用项目 `.venv`、虚构数据库和日志；独立进程有超时、隐藏窗口并回收。运行后核对独立 basetemp 的绝对边界、目录链及 29 个子项，无 ReparsePoint，仅清理本次目录并确认不存在。禁用字节码与 pytest cache，没有操作用户日志。

实际修正版 jsonl_io.py 运行前后 SHA-256 均为 `54ea1b29eac81eb6cc275fd1b46859a28b2ef5838c4aa3bf1f6c28dc46292c72`。event_projection.py、event_store.py、transcript.py 与上次审查哈希相同，未修改；测试及证据未提交，HEAD 仍为 `e6d0089921ff76b2d494aaea71f0a47a936b4693`，本轮无 Git 写入，既有差异保留。

## 边界与下一步

修复及投递组件完成上述局部验证，不等于 V2-02 整阶段验收。真实 Hook 尚未接入 flush_task 屏障；运行时 Session／Worker、POSIX 锁、安装包资源、断电／介质故障和真实模型／MCP 均未验证。文件与数据库仍不是一个原子事务。

下一步只读核对 V2-02 收口条件与真实 Hook 接入位置，明确后续必要接缝，不据此进入 V2-03 或扩大测试。
