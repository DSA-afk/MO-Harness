# 0015：V1-04 权限模块完成严格复现验收，保留已知基线失败

- 记录日期：2026-10-22。
- 当前版本：V1。
- 当前阶段：V1-04：Session 与工具的基础依赖。
- 当前模块或小功能：强制拒绝、路径解析与读取边界、权限模式及授权顺序。
- 里程碑状态：进行中。
- 上一条记录：[0014：会话转录与消息恢复模块已完成](0014-2026-10-21-V1-04-transcript-complete.md)。

## 项目进度

- V1-00、V1-01、V1-02、V1-03 保持已完成。V1-04 的 ObservationPack、context、transcript、permissions 已完成独立模块的 V1 复现验收，整个 V1-04 尚未完成；权限验收包含下面明确保留的原版缺陷，不表示安全问题已修复或测试全绿。
- 用户已写入 `security/__init__.py` 和带中文逻辑注释的 `security/permissions.py`。本次没有改写业务实现；审查前后全部 15 个业务 Python 文件的 SHA-256 一致。
- 与冻结原版核对：规则、机器字段、运行字符串、签名、默认值与判断顺序保留；文档字符串存在中文说明差异，两处合取判断拆为等价的嵌套 `if`。仅去除文档字符串、合并无 `else` 的单子 `if` 并展平同类布尔表达式后，AST 一致，SHA-256 为 `b4a1d7e98c703cb70706b18404c6b87d0d41776c8c9556642acd3d1273699651`。
- 强制拒绝先于全部放行来源；读取边界先于 `allow_patterns`；非只读分支中 `allow_patterns` 先于 `plan`，`plan` 先于 `session_allow`，之后才是 bypass 与项目内 acceptEdits。
- AI 创建 `tests/unit/test_permissions.py`，迁移原版独立权限场景并补充授权顺序、大小写及完整工具名匹配、额外规则、路径解析与错误、读取根目录和模式切换测试。原版敏感文件必须 `deny` 的关键断言未改动；没有使用 `skip`、`xfail` 或预期失败转换。

## 关键验证

2026-10-22，在 `D:/My/MO-Harness`、Windows、项目 `.venv/Scripts/python.exe`（Python 3.12.14）、测试进程 `PYTHONIOENCODING=utf-8` 下实际执行。

预期：除已记录的 Windows 敏感路径缺陷外，迁移权限行为应与冻结原版一致；原始 `deny` 断言继续暴露该缺陷。全量单元测试不得增加其他失败，功能 Ruff 应通过。以下是实际结果：

- `./.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v104-permissions-module-20261022-r1 tests/unit/test_permissions.py`：`1 failed, 102 passed in 0.95s`，pytest 退出 1。
- 冻结原版对照：通过 `./.venv/Scripts/python.exe -B -` 在独立进程用 `importlib.util.spec_from_file_location` 直接加载冻结 `agentforge_harness/permissions.py`，仅替换该进程中的 `mo_harness.security.permissions` 模块，再执行 `pytest.main(['-q', '-p', 'no:cacheprovider', '--basetemp=D:/My/MO-Harness/.local/test-tmp/v104-permissions-reference-20261022-r1', 'tests/unit/test_permissions.py'])`；同一套测试为 `1 failed, 102 passed in 0.56s`，退出 1，失败用例与断言完全相同。未将冻结源码复制或写入新项目。
- `./.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v104-permissions-all-20261022-r1 tests/unit`：`1 failed, 203 passed in 1.23s`，退出 1；原有 101 项单元测试全部通过。
- `./.venv/Scripts/python.exe -B -m ruff check --no-cache --select E9,F src/mo_harness tests/unit`：`All checks passed!`，退出 0。
- 唯一失败为 `test_reading_outside_the_project_asks_and_secret_files_are_denied`：`Read(~/.ssh/id_rsa)` 在 default 下返回 `ask`，原断言要求 `deny`。额外只调用权限判断的对照检查确认：bypassPermissions 下新旧实现均返回 `allow`。没有读取真实密钥文件。原因与 [V1-00-C 已记录缺陷](../stages/V1-00-C-基线测试结果.md) 一致：Windows 解析路径使用反斜杠，内置敏感路径正则使用正斜杠。
- 冻结 permissions、sandbox、原版 `tests/test_safety.py` 与 `tests/test_security_review.py` 的字节数及 SHA-256 均与 [manifest](../baseline/manifest.json) 一致。
- 当前权限源码 SHA-256：`e219cb57e7937a2cf27b930275d230e6537bfef159e926e945cd90300b7ba069`；权限测试 SHA-256：`f69e2121ae7ae5e6a5cf41469c23df40c9d95cafe637c5a1e3004c549579105b`。
- 三个 basetemp 在运行前分别确认不存在，目录链没有链接；结果记录后，仅清理本次三个子目录，清理前核对解析后的绝对路径边界、目录链及全部子项不含链接，清理后确认均不存在。

## 阻塞与未完成

- 无本次权限迁移差异阻塞；Windows 敏感路径缺陷明确保留，V1 不静默修复。测试命令仍因该缺陷退出 1，不宣称全部通过。
- sandbox、hooks 尚未迁移验收；`security/sandbox.py` 在本次权限验收时尚不存在。下一批先提供带中文逻辑注释的完整 sandbox 代码，由用户写入后再审查和测试。
- 路径重定向测试使用受控 `Path.resolve` 返回值，仅证明权限层使用解析结果；真实 Windows 符号链接、跨平台路径表现未验收。
- 权限与 Hook 最终输入、人工审批和 Session 的集成尚未验收；本次仅审查冻结调用点，没有构造替代 Session。ObservationPack 集成、真实模型、默认运行资源、CLI、Web、MCP、Jev 和真实 bubblewrap 隔离仍未验收。
- 其他模块自然语言仍按 ADR-0005 分批核对，全库中文化尚未完成。
- 项目仍未初始化 Git，没有提交号或标签。

## 下一步

迁移并验收 V1-04 sandbox：由用户将冻结 `agentforge_harness/sandbox.py` 对应实现写入 `src/mo_harness/security/sandbox.py`；AI 随后直接编写必要的环境过滤、隔离参数、超时、取消及进程清理测试，区分受控测试与真实平台隔离证据。
