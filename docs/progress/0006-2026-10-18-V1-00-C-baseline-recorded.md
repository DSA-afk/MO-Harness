# 0006：V1-00-C 原版环境与测试基线已记录

- 记录日期：2026-10-18。
- 当前版本：V1。
- 当前阶段：[V1-00：固定基线、工程骨架与测试入口](../stages/V1-00.md)。
- 当前工作项：V1-00-D，提供最小工程代码和说明，由用户编写。
- 当前状态：待开始。
- 上一条记录：[0005：V1-00-B 已验收，V1-00-C 代码已提供](0005-2026-10-18-V1-00-B-verified-C-code-provided.md)。
- 记录性质：完整状态快照。

## 当前完整状态

- V1-00-A 已验收：已形成 78 个来源文件的精确白名单和排除说明。
- V1-00-B 已验收：78 个文件已冻结到独立快照，捕获脚本和独立复核的字节数、路径与 SHA-256 均一致。
- V1-00-C 已验收：Windows/Python 3.12 隔离环境、固定依赖和原版 pytest 结果已经记录；219 个测试中 204 个通过、14 个失败、1 个跳过，失败已按证据分类。
- V1-00-D 至 V1-00-F 尚未开始。
- MO-Harness 尚无 `pyproject.toml`、`src/`、`tests/` 和 `.git`，没有业务代码、工程安装或 MO-Harness 测试结果。
- V2 仍是设计方案，当前阶段不修复基线暴露的跨平台问题或契约漂移。

## 当前协作边界

- 用户负责所有代码相关内容及落盘操作，包括源码、测试、工程配置、脚本、目录、依赖环境、快照和 Git 操作。
- 本次用户明确授权 AI 直接执行阶段 C 脚本；该单次授权已经完成，不自动扩展到 V1-00-D 的工程代码写入。
- AI 默认继续提供完整代码或补丁、命令、原版对照、设计解释、审查和验证方法；AI 可直接维护项目过程文档。

## 本次新增事实

- AI 按用户明确授权执行了[阶段 C 脚本](../stages/V1-00-C-环境与基线测试.md)。
- 首次运行在依赖安装成功后、pytest 前因日志参数不接受 `pip --version` 的尾随空字符串而中止；首次目录和部分日志均保留，没有被删除或覆盖。
- 文档脚本增加 `AllowEmptyString` 并改用新的 `-r2` 运行目录；修正版 PowerShell 解析错误数为 0，写入前只读预检通过。
- 第二次运行完成：Python 3.12.14、25 个精确依赖约束、pytest 收集退出码 0、完整测试退出码 1、冻结快照测试后不变。
- 原版测试结果为 204 passed、14 failed、1 skipped、1 warning，总耗时 31.92 秒。
- 14 个失败被分为：10 个 Windows/POSIX Hook Shell 差异、1 个 Windows 符号链接权限、1 个缺少 POSIX `cat`、1 个 Windows 路径分隔符敏感规则缺陷、1 个中文本地化源码与英文测试断言漂移。
- AI 独立复核冻结快照及成功运行副本：两边选定的 78 个文件均与 manifest 一致，问题数均为 0；隔离环境的 25 个固定包版本与约束差异为 0。
- [基线 manifest](../baseline/manifest.json) 已写入环境、测试数量、证据路径和哈希，并将 `reference_test_results_recorded` 更新为 `true`。
- 旧进度记录 `0001` 至 `0005` 均未修改。

## 已存在产物与证据

- [已冻结基线 manifest](../baseline/manifest.json)：包含 78 个文件条目以及阶段 C 环境与测试摘要。
- [阶段 C 完整结果与失败分类](../stages/V1-00-C-基线测试结果.md)。
- [阶段 C 修正版执行脚本](../stages/V1-00-C-环境与基线测试.md)。
- 成功运行目录：`D:/My/MO-Harness-baseline-runs/agentforge-b0bdc57-20261018-windows-py312-r2`。
- 成功运行汇总：`D:/My/MO-Harness-baseline-runs/agentforge-b0bdc57-20261018-windows-py312-r2/evidence/run-summary.json`。
- pytest 原始日志：`D:/My/MO-Harness-baseline-runs/agentforge-b0bdc57-20261018-windows-py312-r2/evidence/pytest.txt`。
- 首次中止运行目录：`D:/My/MO-Harness-baseline-runs/agentforge-b0bdc57-20261018-windows-py312`。
- [上一条完整状态](0005-2026-10-18-V1-00-B-verified-C-code-provided.md)。

## 实际验证

2026-10-18，在 `D:/My/MO-Harness` 发起脚本，在项目外独立运行目录执行；环境为 Windows NT 10.0.22621.0 X64、PowerShell 7.6.5 Core、Python 3.12.14、pip 25.0.1。实际结果：

- 修正版脚本 PowerShell 静态解析错误：0。
- 写入前只读预检：快照状态 `verified`，manifest 文件数 78，运行目标不存在。
- 隔离环境安装成功；25 个精确约束包与最终固定包版本差异：0。
- pytest 收集：219 tests collected in 0.64s，退出码 0。
- pytest 完整测试：14 failed、204 passed、1 skipped、1 warning in 31.92s，退出码 1。
- 冻结快照测试后复核：78/78 匹配，问题数 0。
- 成功运行副本测试后复核：78/78 匹配，问题数 0。
- 运行汇总 SHA-256：`c56e3c5c9f784f5b20e0661ab0f70f4ea5b2ded5968b587db25e6db904b5e3dc`。
- pytest 日志 SHA-256：`1667b41060de14897e9764156c0948f1c0c631740860eeada4a0053be121f709`。
- 本轮未执行真实模型调用或外部业务系统交互。

## 尚未验证

- 原版在 Linux、WSL 或启用 Windows 符号链接权限后的测试结果尚未执行；当前分类基于 Windows 实际失败、测试夹具和对应源码调用点。
- 14 个原版失败尚未修复；V1 基线阶段也不要求修复。
- 尚未创建、安装、导入或测试 MO-Harness 工程。
- 尚未进行真实模型、CLI 交互、Web、MCP、Jev 或其他集成验收。

## 工作区与 Git 状态

- MO-Harness：当前没有 `.git`，未初始化、未提交、无版本标签。
- MO-Harness：当前没有 `pyproject.toml`、`src/` 或 `tests/`；业务工程尚未创建。
- 原版参考目录：仍作为只读参考；阶段 C 从冻结快照复制到独立运行目录，没有在原版目录安装或测试。
- 两个阶段 C 运行目录均位于 `D:/My/MO-Harness-baseline-runs`，没有放入新项目业务目录。

## 阻塞与风险

- 当前无已确认业务阻塞，可以进入 V1-00-D。
- 以后判断 V1 等价性时，应以同一 Windows 环境下的这组真实基线为参照，不能要求原版不存在的“全绿”结果。
- 14 个失败中的 Windows 路径敏感规则问题具有安全意义，但根据 V1 严格复现边界只能记录为后续候选改动，不能在迁移中静默修复。
- pytest 日志中部分中文存在终端编码乱码；数量、英文断言和异常证据仍可读取，逐字中文证据需另行复测。

## 下一步

AI 按[V1-00 阶段计划](../stages/V1-00.md)提供 V1-00-D 最小工程的完整文件内容、原版对应关系、设计理由、用户写入顺序、验证命令和预期结果；用户亲自创建 `pyproject.toml`、`src/mo_harness/`、`tests/unit/` 等代码相关文件。除非用户再次明确授权，AI 不直接写入这些工程文件。
