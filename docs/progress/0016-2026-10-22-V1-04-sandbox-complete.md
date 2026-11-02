# 0016：V1-04 sandbox 独立模块已完成本阶段验收

- 记录日期：2026-10-22。
- 当前版本：V1。
- 当前阶段：V1-04：Session 与工具的基础依赖。
- 当前模块或小功能：环境过滤、隔离参数、输出收集、超时与取消的进程清理。
- 里程碑状态：进行中。
- 上一条记录：[0015：权限模块完成严格复现验收](0015-2026-10-22-V1-04-permissions-complete.md)。

## 项目进度

- V1-00、V1-01、V1-02、V1-03 保持已完成。V1-04 的 ObservationPack、context、transcript、permissions、sandbox 已完成本阶段独立模块验收，整个 V1-04 尚未完成；权限既有失败和真实隔离未验收边界继续保留。
- 用户已写入带中文逻辑注释的 `security/sandbox.py`，完整 AST 与冻结原版一致。AI 没有改业务实现；审查前后全部 16 个业务 Python 文件哈希未变。
- AI 创建 `tests/unit/test_sandbox.py`，覆盖敏感环境过滤与 keep 优先级、探测和模式回退、私密目录与可写 bind 参数、输出与异常、超时和取消清理。真实 Windows Python 父子进程、真实 Bash 冒烟已验证；受控 POSIX 分支测试不替代真实 Linux 验收。
- 当前源码 SHA-256：`b7700b9975ece4303ac85a0b5d6f0c46082d3d653a61adc1ecc8d2677bcf53d9`；测试 SHA-256：`7803e216645bb65fc8ab6f6e5258b7cbad420731d7b37f1dbec459bba10d61ed`。

## 关键验证

详细命令、首轮失败分类、冻结哈希和未验证范围见 [sandbox 验证证据](../evidence/2026-10-22-V1-04-sandbox.md)。日期为 2026-10-22，目录为 `D:/My/MO-Harness`，使用项目 `.venv/Scripts/python.exe`、Python 3.12.14 和测试进程 `PYTHONIOENCODING=utf-8`。

预期：沙箱模块在具备所需进程权限的本地环境中通过；真实 bubblewrap 按实际能力验收；全量测试保留已有权限失败且不增加其他实现失败；功能 Ruff 通过。

实际：

- 首轮受限工具环境：模块 `3 failed, 40 passed, 1 skipped in 14.92s`，退出 1。WSL 与定向进程树清理均返回 Access denied，失败原样记录；未修改源码或断言。
- 本地非受限环境：`./.venv/Scripts/python.exe -B -m pytest -q -rs -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v104-sandbox-module-local-20261022-r2 tests/unit/test_sandbox.py`：`43 passed, 1 skipped in 11.85s`，退出 0。
- 同一本地环境：`./.venv/Scripts/python.exe -B -m pytest -q -rs -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v104-sandbox-all-local-20261022-r1 tests/unit`：`1 failed, 246 passed, 1 skipped in 10.45s`，退出 1。唯一失败为已保留的 Windows 敏感路径断言；唯一跳过为主机无 bubblewrap 的真实隔离用例。
- `./.venv/Scripts/python.exe -B -m ruff check --no-cache --select E9,F src/mo_harness tests/unit`：`All checks passed!`，退出 0。
- 三个 basetemp 运行前均确认不存在且目录链无链接。结果记录后，确认首轮记录的 4 个 PID 和本地两轮记录的 8 个 PID 均已退出；在各自运行身份下检查绝对路径边界、目录链及全部子项没有链接，仅清理本次三个子目录，清理后均不存在。

## 阻塞与未完成

- 无本次 sandbox 迁移实现阻塞；hooks 尚未迁移验收，V1-04 整体仍在进行中。
- 真实 Linux/bubblewrap 隔离与 Linux 进程组清理未验收。Bash 冒烟不证明 WSL 内 Linux 后代进程清理、Bash 后代进程取消或 Windows/WSL 环境传播已验收。
- permissions 保留 Windows 敏感路径缺陷；全量测试不是全绿。真实符号链接、权限与 Hook 最终输入、人工审批和 Session 集成尚未验收。
- ObservationPack 集成、真实模型、默认运行资源、CLI、Web、MCP、Jev 仍未验收；全库自然语言中文化尚未完成。
- 项目仍未初始化 Git，没有提交号或标签。

## 下一步

迁移并验收 V1-04 hooks：对照冻结 `agentforge_harness/hooks.py`，由 AI 在聊天提供带中文逻辑注释的完整 `src/mo_harness/security/hooks.py` 及关键逻辑讲解，用户写入后，由 AI 直接编写并执行注册加载、执行顺序、输出解释、重写、异常反馈和取消边界测试。
