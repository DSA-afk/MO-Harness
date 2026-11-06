# V2-02 迁移资源拆分：首次实际文件审查

- 日期：2026-11-05，Asia/Shanghai；目录 `D:/My/MO-Harness`。
- 范围：`storage/database.py`、`storage/migrations/__init__.py`、`0001_initial_tasks.sql` 及 `pyproject.toml` 的迁移包资源配置。
- 结论：尚未通过。执行器、加载代码和资源配置已按方案写入；初始 SQL 文件末尾混入第三批事件／outbox 语句，需由用户修正。
- 本轮 AI 未修改业务源码、SQL 或工程配置，仅新增回归测试及本证据。HEAD 为 `e6d0089921ff76b2d494aaea71f0a47a936b4693`，当前改动未提交，未执行 Git 写入。

## 实际发现

`0001_initial_tasks.sql` 前 86 行为原四条初始语句。第 88 行起另有 task_events、outbox、outbox_pending 定义，三条附加语句未以分号结束。实际调用 load_migrations 抛出 MigrationError；尚未进入 checksum 核验或数据库事务。

仅补分号也不满足本次拆分要求：事件／outbox 应属于后续独立版本，不能改变已冻结的第 1 版正文。Database 导入时会包装加载失败，因而本轮没有继续运行需要导入它的数据库用例，也未对失败现场运行建库或升级。

在内存中截取事件定义之前的资源正文，再调用实际解析及历史文本恢复函数，得到四条语句，checksum 为 `cffad94879f6b122a58ce60d0141d617228bb5dd18c0cd316fd6837961980390`。这证明修正范围足够恢复初始身份，不代表实际 SQL 文件已经修复或完整模块已验证。

## 必要定向测试

新增 `tests/v2/test_migration_resources.py`，只运行该文件：**1 failed, 10 passed in 0.18s**，退出 1。[原始输出](2026-11-05-V2-02-migration-resources-before.txt)。

失败项要求真实包资源能够加载，版本／名称／语句数和拆分前固定 checksum 保持一致；实际在语句完整性检查处失败。通过项验证引号内分号、触发器正文、尾部注释、空／未完成 SQL、CRLF 读取、缺失／非法 UTF-8 资源及非法版本清单的拒绝顺序。

执行环境为项目 `.venv`；使用 `python -B -m pytest -q --tb=short -p no:cacheprovider`，basetemp 为事先确认不存在的 `.local/test-tmp/v2-02-migration-resources-20261105-r1`。运行后核对绝对路径、目录链及五个子项，无 ReparsePoint，仅清理本次目录并确认已移除。

四份被审查文件在验证前后 SHA-256 一致：

| 文件 | SHA-256 |
| --- | --- |
| database.py | 08653219e239e94fd13d979fcccf88c1ddaf97fe339bf1ad2f777c2677488ec9 |
| migrations/__init__.py | 89778ab9aeee76032e68a280c2652da7b5a40ff44fecd81f6e71cb4abaf11c2d |
| 0001_initial_tasks.sql | d228cb53caec184c2c35f705b8c6bb815062fb00a1dc7b62b5bace37f71e5e3b |
| pyproject.toml | 59843667d8c92e1c0914ec15bc8e0fca6ecce70ae1c3081918599852af90be43 |

## 下一步及边界

用户从第 1 版文件移除额外的事件／outbox 定义，保留原四条语句；重新读取实际文件后，再运行资源回归和拆分直接影响的数据库迁移／重开／回滚用例。当前属于同模块返工，不创建新的 progress 里程碑。

未执行全量测试／检测、其他模块测试、构建、安装、真实模型／MCP、服务或环境变更。安装后资源分发、旧库兼容及事务回归仍未完成本轮验证；不能用内存修正实验代替实际文件验收。
