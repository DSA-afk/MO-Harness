# 0014：V1-04 会话转录与消息恢复模块已完成

- 记录日期：2026-10-21。
- 当前版本：V1。
- 当前阶段：V1-04：Session 与工具的基础依赖。
- 当前模块或小功能：JSONL 写入、消息链、usage 映射、历史恢复与缺失工具结果修补。
- 里程碑状态：进行中。
- 上一条记录：[0013：上下文构建与计量模块已完成](0013-2026-10-21-V1-04-context-complete.md)。

## 项目进度

- V1-00、V1-01、V1-02、V1-03 保持已完成。
- V1-04 的 ObservationPack、上下文构建与计量、会话转录与恢复三个独立模块均已完成本阶段模块验收，V1-04 整体仍在进行中。
- 用户已写入 `storage/__init__.py` 和 `storage/transcript.py`，保留 JSONL 字段、消息父链、配置位置、usage 映射、摘要切断历史及相邻工具结果修补行为。
- 对照冻结原版，除包导入、ADR-0005 接受的中文说明/文档字符串，以及明确对应的局部推导变量名外，控制流程 AST 一致。
- 用户要求逻辑说明直接写在代码中；AI 已给当前 `transcript.py` 添加普通中文 `#` 注释，覆盖调用方向、字段、写入顺序、恢复过滤、摘要起点、未知工具副作用及原对象修改。注释前后完整 AST 的 SHA-256 一致：`453e7d9d7a0bdb3529662e82b96008b82ce79ecdae152559257ab60dd4435609`；其他业务源码未变化。
- AGENTS 和项目 Skill 已明确后续代码自带中文逻辑注释，AI 可补充当前模块的纯说明注释；该授权不扩展为修改业务逻辑。
- AI 直接创建 `tests/unit/test_transcript.py`：迁移原版四项恢复场景并补充消息链、中文及元数据往返、覆盖顺序、写入失败、部分结果原对象修改、相邻消息边界、无效摘要、损坏编码、I/O、目录配置、会话排序及 usage 契约。

## 关键验证

2026-10-21，在 `D:/My/MO-Harness`、Windows、项目 `.venv/Scripts/python.exe`（Python 3.12.14）、测试进程 `PYTHONIOENCODING=utf-8` 环境中实际执行，以下命令均退出 0：

- `./.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v104-transcript-module-20261021-r1 tests/unit/test_transcript.py`：`19 passed in 0.12s`。
- `./.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v104-transcript-all-20261021-r1 tests/unit`：`101 passed in 0.60s`。
- `./.venv/Scripts/python.exe -B -m ruff check --no-cache --select E9,F src/mo_harness tests/unit`：`All checks passed!`。
- 两个运行子目录在执行前确认不存在；结束并记录结果后，核对绝对路径位于项目 `.local/test-tmp/`、目录链及子项没有链接，再仅清理本次两个子目录。清理后已确认二者均不存在。
- 冻结 `transcript.py`、`tests/test_transcript_recovery.py` 字节数及 SHA-256 与 manifest 一致。
- 当前含注释 `transcript.py` SHA-256：`607f83e9c8d362f2b13569e8d07348657b981b3a117f8ab6c69d01e91fdf8a4e`；`test_transcript.py` SHA-256：`3379841ae6af37782c4ef12e782f8b66d5d27ee90b329d370a41fd02eb4d7d85`。

## 阻塞与未完成

- 当前无转录独立模块阻塞；V1-04 的权限、沙箱和 Hook 模块尚待迁移验收。
- Session 恢复入口、真实 Stop Hook 消费转录、真实进程崩溃时的文件表现和工具副作用核实仍未验收。消息恢复测试不能证明业务恢复、工具幂等或持久化检查点能力。
- ObservationPack 的 Session 集成、真实模型效果、默认运行资源、CLI、Web、MCP 和 Jev 均未验收。
- 其他已迁移模块的英文归档/解释性错误文案仍按 ADR-0005 分批核对；全库中文化尚未完成。
- 项目仍未初始化 Git，没有提交号或标签。

## 下一步

由用户迁移冻结 `agentforge_harness/permissions.py` 到 `src/mo_harness/security/permissions.py`，代码自带中文逻辑注释，保留强制拒绝、读取边界、模式和授权顺序；写入后由 AI 直接迁移并补充测试。冻结原版已有的 Windows 敏感路径正则问题继续单独记录，不在 V1 静默修复。
