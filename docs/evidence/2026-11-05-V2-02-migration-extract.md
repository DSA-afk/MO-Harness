# V2-02：迁移 SQL 拆分定向验证

- 日期：2026-11-05，Asia/Shanghai；目录 `D:/My/MO-Harness`。
- 环境：Windows PowerShell，项目 `.venv`；沿用 CPython 3.12.14、pytest 9.1.1、SQLite 3.53.1。
- 范围：迁移资源包、版本 1 SQL、数据库迁移／事务执行器及包资源配置。
- 结果：**19 passed in 0.27s**，退出 0；[原始输出](2026-11-05-V2-02-migration-extract.txt)。
- 业务源码、SQL 和配置由用户写入及修正，本轮 AI 未改动；AI 新增一份旧格式兼容测试，并维护证据与进度。

## 文件核对及修正

用户已从 `0001_initial_tasks.sql` 移除第三批定义，当前只有原四条语句。真实资源通过 load_migrations 加载，版本／名称／语句数为 1／initial_tasks／4，checksum 保持 `cffad94879f6b122a58ce60d0141d617228bb5dd18c0cd316fd6837961980390`。

Migration 类型通过 database 模块继续导出；连接、显式 BEGIN／COMMIT／ROLLBACK、历史核验、备份及逐条 execute 流程保持原有边界。pyproject.toml 已登记 `storage/migrations/*.sql`，本轮只核对配置，没有实际构建或安装包。

首次失败记录和原始输出保留：[首次审查](2026-11-05-V2-02-migration-resources-review.md)。本次通过不覆盖先前 1 failed／10 passed 的事实。

## 测试及关键断言

- `test_migration_resources.py`：11 项。真实资源身份、引号／触发器内分号、尾部注释、未完成语句、CRLF、缺失／无效编码资源与非法版本清单。
- 新增 `test_legacy_database_compatibility.py`：1 项。用独立 SQLite 连接和固定历史行构造旧格式夹具，再通过新 Database 重开；不要求升级备份，原迁移身份与时间不被重写，已有会话标记可读；原 Migration 导入路径仍指向同一类型。夹具不等于真实用户旧数据库。
- `test_task_database.py` 只选取 5 个直接相关测试函数，参数化后 7 项：初始化重开；RuntimeError／KeyboardInterrupt 下行与 DDL 回滚；DELETE／WAL 升级前备份实际重开；升级失败整体回滚；初始失败后身份与表结构不残留。没有运行该文件的其他用例或其他业务模块测试。

## 实际命令与清理

执行前确认本次独立 basetemp 不存在，使用授权执行写入测试产物：

```powershell
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
$runTemp = Join-Path (Get-Location) '.local/test-tmp/v2-02-migration-extract-20261105-r2'
if (Test-Path -LiteralPath $runTemp) { throw '本次测试临时目录已存在' }
& ./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=$runTemp tests/v2/test_migration_resources.py tests/v2/test_legacy_database_compatibility.py tests/v2/test_task_database.py::test_initialize_reopen_and_commit_with_escaped_path tests/v2/test_task_database.py::test_transaction_rolls_back_rows_and_ddl_on_base_exception tests/v2/test_task_database.py::test_upgrade_requires_backup_and_keeps_preupgrade_data tests/v2/test_task_database.py::test_failed_upgrade_rolls_back_schema_rows_and_history tests/v2/test_task_database.py::test_initial_migration_failure_does_not_leave_identity_or_schema 2>&1 | Tee-Object -FilePath 'docs/evidence/2026-11-05-V2-02-migration-extract.txt'
exit $LASTEXITCODE
```

运行后核对临时绝对路径、目录链及 30 个子项，无 ReparsePoint；仅清理本次目录并确认不存在。禁用字节码及 pytest cache，没有删除其他运行产物。

以下文件测试前后 SHA-256 一致：

| 文件 | SHA-256 |
| --- | --- |
| database.py | 08653219e239e94fd13d979fcccf88c1ddaf97fe339bf1ad2f777c2677488ec9 |
| migrations/__init__.py | 89778ab9aeee76032e68a280c2652da7b5a40ff44fecd81f6e71cb4abaf11c2d |
| 0001_initial_tasks.sql | f58c83d6a7a160147f671a95a4f18397b44fee5eeb843f80101aad98374ba337 |
| pyproject.toml | 59843667d8c92e1c0914ec15bc8e0fca6ecce70ae1c3081918599852af90be43 |

## 当前依赖及未验证边界

现场另已存在用户写入的 event_store.py 与 TaskStore 两处同事务事件接入，但当前迁移清单仍只有版本 1，0002 SQL 尚不存在。两处新写入口依赖事件表，第三批尚未形成可运行闭环；本轮未运行这些入口或其测试，不能沿用旧 39 项结果宣称当前 TaskStore 已回归通过。

下一步由用户写入独立版本 2 事件／outbox SQL 并登记清单，再对第三批做必要定向验证。未做全量检测、模型／MCP、服务、真实旧库、跨进程崩溃、断电或安装分发验证。HEAD 仍为 `e6d0089921ff76b2d494aaea71f0a47a936b4693`，相关文件未提交，既有改动保留，本轮无 Git 写入。
