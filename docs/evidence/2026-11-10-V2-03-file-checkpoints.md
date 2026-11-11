# V2-03 受控文件闭环定向验证

- 日期：2026-11-10，Asia/Shanghai；执行目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 用户已经写入迁移 0008、file_checkpoints.py、ToolContext、Write／Edit、executor 及恢复检查。AI 本轮只维护测试、证据及进度／阶段文档，没有写入业务源码、工程配置、依赖或 Git。
- 对照聊天交付核对实际代码：file_checkpoints.py 的 AST 与交付一致；其余接线已逐处核对。executor 重复导入 asdict、recovery 重复初始化 last_uuid 是无行为影响的残留，未作为验收阻塞或借机直接修改。
- HEAD `34fac813160fd571d6cc26626d8239911ed0900c`；相关业务及测试改动未提交。并行 Web／启动脚本改动不属于本次范围。

## 实际入口与关键断言

新增 `tests/v2/test_file_checkpoints.py`，共三个非参数化场景，不直接调用 file_writer 代替实际入口。它们均从 Session.start／send 驱动真实 StreamAssembler、Permissions、Read／Write／Edit、SQLite、事件及转录；只替换网络 Provider，使用空 Hook 配置与临时目录，sandbox 明确为 off。没有真实模型、MCP 或外部 Hook 进程。

1. `test_send_tracks_real_edit_write_and_rewinds_bytes_in_reverse_order`：Read → Edit → 同文件 Write → 创建不存在的空文件。下一次 Provider 请求获得有序成功结果；重开 ExecutionStore 后核验写前原始 BOM／CRLF 字节、空文件与不存在的区别、写后哈希／大小、结果引用及基础文件产物引用。较早操作被后来操作阻止；显式逆序回退恢复原始字节，并删除仍匹配本操作版本的生成空文件。原始 ToolResult 保持，备份正文不进入返回元数据或事件，Session.tool_ctx 不残留调用写入器。
2. `test_rewind_rejects_later_external_content_and_keeps_snapshot`：实际受管理 Write 成功后，测试模拟外部后续修改。预览判定冲突；回退拒绝，后来字节保持，快照仍为 written，原调用及成功结果不变，并保存回退失败事件。
3. `test_resume_stops_when_rewind_changed_file_but_completion_commit_failed`：正常 send 的工具结果及消息配对已经保存。显式回退真实恢复文件后，定点使 file_restore_completed 事件抛错，验证完成事务回滚且快照保留 restoring。重新打开存储，从公开 Session 显式恢复入口抛 RecoveryRequired；异常中保留真实结果正文及非错误标记，模型未被请求，文件／转录／事件均未因恢复而变化。此场景独立覆盖文件已变更而完成事务未提交的窗口，不能用旧 running 无结果或后置取消证据替代。

两个既有迁移断言只同步预期清单：`test_migration_resources.py` 增加第 8 版及 2 条 SQL，`test_task_database.py` 增加 file_checkpoints 表；没有新增样板测试，也没有重跑这两个旧测试。没有在本次涉及范围发现需删除的重复文件闭环测试。

## 命令及实际结果

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONIOENCODING = 'utf-8'
$testRoot = 'D:/My/MO-Harness/.local/test-tmp/v2-03-files-20261110-01'
if (Test-Path -LiteralPath $testRoot) { throw '本次 basetemp 已存在，停止运行' }
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/v2/test_file_checkpoints.py::test_send_tracks_real_edit_write_and_rewinds_bytes_in_reverse_order tests/v2/test_file_checkpoints.py::test_rewind_rejects_later_external_content_and_keeps_snapshot tests/v2/test_file_checkpoints.py::test_resume_stops_when_rewind_changed_file_but_completion_commit_failed --basetemp $testRoot
```

首次默认沙箱在创建 basetemp 时出现 WinError 5，实际 3 setup errors，退出 1，场景未执行；[错误摘要](2026-11-10-V2-03-file-checkpoints-permission-error.txt)与本次聊天完整终端输出保留。获准提升权限后，仅运行相同三个场景，实际 **3 passed in 1.15s**，退出 0；见[原始通过输出](2026-11-10-V2-03-file-checkpoints.txt)。通过后未重跑或扩大到旧模块、全量检测、构建与安装。

本轮测试前后，以下七个业务文件 SHA-256 均保持一致：

| 文件（src/mo_harness/ 下） | SHA-256 |
| --- | --- |
| runtime/file_checkpoints.py | 375B897F295383C81440B0E9557962E1FA2F8D31934C7B8C66F503C65D316148 |
| runtime/executor.py | B07379EDB2748411C44EED016CC12DFBF28286DC5717BFD045C85982332AA5F4 |
| runtime/recovery.py | 746A6B72FF6170FF39651300B7A2FBCE4ACB8CC58D2C403C5448B0EC4FA35C66 |
| tools/base.py | 7FAFD3D7F5731DC6F1E419A46B40C190845F149777E5A6D8A53FFCF11EBCDE57 |
| tools/files.py | A4A8F562E732161232DE55120F860669D88A2FD5860BE81CAEE51517BB95C212 |
| storage/migrations/__init__.py | CE6C802AF2D682F70BC34B24E1D86F7C46B8B3C97EF65644C368547228063265 |
| storage/migrations/0008_file_checkpoints.sql | CB22E9806CF27CF8ED86E55574FF3C16E50C1F8CE827E795BDA42E7D02CD1E3B |

## 验收边界

约定后端受管理 send → 真实内置文件工具 → 文件事实 → 显式预览／回退达到本批 P0，停止扩展快照组件。基础产物限调用／结果引用、相对路径、大小、哈希、生成时间及当前匹配情况；不是完整产物平台、下载接口或 UI。

恢复入口此前的真实 Windows 子进程中断证据沿 [0104](../progress/0104-2026-11-10-V2-03-managed-resume-p0.md) 保留。本轮第三项为同进程定点事务失败加新存储对象核对，不将其冒充新的跨进程崩溃或断电测试。

只支持工作区内、8 MiB 以内、无链接／重解析点／硬链接的普通文件；外部并发编辑须先停止，内容复检与替换不是跨进程文件系统 CAS。真实 Provider／MCP、外部 Hook／Shell、CLI／Web 受管理入口、生产数据库升级、OS 断电、其他平台及完整元数据恢复未验收；未知文件操作不自动重跑或回退。本轮没有据此宣布 V2-03 整阶段或 V2 全局完成。

## 临时目录处置

获准提升权限后，核对本次 basetemp 的绝对工作区边界、解析结果及从工作区到目标的全部祖先路径，并逐层核验全部 28 个子项均无 ReparsePoint；仅删除 `D:/My/MO-Harness/.local/test-tmp/v2-03-files-20261110-01`，确认已不存在。测试源码、原始通过输出、首次失败摘要及历史证据均保留。没有删除其他临时目录。
