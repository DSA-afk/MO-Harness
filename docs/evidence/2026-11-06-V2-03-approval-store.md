# V2-03 审批存储验证与测试精简

- 日期：2026-11-06，Asia/Shanghai；执行目录 `D:/My/MO-Harness`，Windows PowerShell，项目 `.venv`。
- 对象：用户已写入的版本 4 审批表、迁移登记及 ExecutionStore 的登记／完成／读取方法。本轮没有修改业务源码或迁移。
- 精简前执行结果：**14 passed in 0.62s**，退出 0；[原始输出](2026-11-06-V2-03-approval-store.txt)。这是当时 11 项审批测试和 3 项直接受迁移影响的旧结构用例的结果，不是精简后重新运行的结果。

## 已核对的实际行为

临时 SQLite 中的请求保存登记时输入与版本，重开可读；输入变化后旧回答仍绑定旧请求，不修改当前调用状态。登记或回答提交发生事件／outbox 故障时整体回滚。已有数据库升级、旧事实保留、备份和同一步骤重复登记也在精简前得到本地证据；没有实际运行 Hook、人工审批 UI 或业务工具。

首次带 Tee-Object 的沙箱命令因证据路径写入被拒绝，未得到可用业务测试结果；第二次无 Tee-Object 命令因创建独立 basetemp 被拒绝，结果为 1 passed、13 setup errors，不能当成业务失败或通过。获准提权后才完成上面的 14 项。没有修改依赖或环境配置。

成功命令选择 `tests/v2/test_approval_requests.py`，以及旧文件中的 `test_upgrade_v2_preserves_task_events_and_readable_backup`、`test_initialize_reopen_and_commit_with_escaped_path`、`test_initial_resource_matches_frozen_migration_identity` 三个具体函数；使用 `-q -p no:cacheprovider`、`PYTHONDONTWRITEBYTECODE=1`，独立 basetemp 为 `.local/test-tmp/v2-03-approval-20261106-03`。运行后确认绝对边界、目录链及 31 个子项均无 ReparsePoint，仅删除该目录并确认不存在；前两次目录未建立。

## 用户要求后的实际删减

用户明确指出本轮测试过多，要求强制减少，并删除已写好的冗余测试。已同步 AGENTS、项目 Skill 和当前阶段的验证规则。

- 审批文件从参数化后 11 项删到 2 项，实际删除升级重复验证、四类门禁枚举、三项重复事务故障组合及独立连接并发登记，共 9 项；没有把这些场景合并进保留测试。
- 升级机制已有旧升级用例与本轮执行证据；版本／哈希门禁已在前批存储和策略验证中覆盖，当前新增调用位置经过源码审查。事务故障保留最晚的回答 UPDATE、事件 INSERT 后 outbox 失败窗口，不再枚举同一事务机制的全部组合；唯一键与短写事务可直接审查，不保留额外并发登记测试。
- 保留审批快照／旧回答归属，以及回答提交的 outbox 故障回滚两个已有场景。三个旧结构用例只更新版本 4 的必要预期，未新增用例。
- 精简后只读取并解析该测试文件 AST，确认两个测试函数且语法有效；**没有再次运行 pytest，也没有全量检查**。保留的断言来自精简前已执行的场景，但不将原 14 项结果改写为精简后的独立运行记录。

三份直接相关业务／迁移文件运行前后 SHA-256 一致：execution_store.py 为 `b5f6e53e7e8a3969e1faf40833308f51b05d20d2840fa2e25a3af25ffb1ce4d6`；migrations/__init__.py 为 `14288a92be7fa41bfaa47ad7cbd482e71ca1986f9a7f4dd47729d3ffbccf31a2`；0004_approval_requests.sql 为 `5f8e9dd1acc27c79aa4a044936dcc25509d44e0d9708f0864bd01ec66be09281`。

相关改动未提交，本轮无 Git 写入。审批存储不是完整授权；异步等待接入、等待后重验、Session 接入、真实工具结果及恢复仍未完成，没有真实模型／MCP、跨进程中断或整阶段验收。
