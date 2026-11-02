# 0005：V1-00-B 已验收，V1-00-C 代码已提供

- 记录日期：2026-10-18。
- 当前版本：V1。
- 当前阶段：[V1-00：固定基线、工程骨架与测试入口](../stages/V1-00.md)。
- 当前工作项：V1-00-C，记录原版运行环境、依赖与基线测试。
- 当前状态：代码已提供，等待用户执行。
- 上一条记录：[0004：V1-00-B 快照脚本只读预演通过](0004-2026-10-18-V1-00-B-preflight-passed.md)。
- 记录性质：完整状态快照。

## 当前完整状态

- V1-00-A 已验收：已形成 78 个来源文件的精确白名单和排除说明。
- V1-00-B 已验收：78 个文件已保存到独立只读用途快照；捕获脚本与 AI 的独立复核均确认文件数量、字节数和 SHA-256 一致；[基线 manifest](../baseline/manifest.json) 已更新为 `frozen`。
- V1-00-C 的完整 PowerShell 脚本已经提供，并通过静态解析与首次写入前的只读预检；环境与原版基线测试尚未实际执行。
- V1-00-D 至 V1-00-F 尚未开始。
- MO-Harness 尚无 `pyproject.toml`、`src/`、`tests/` 和 `.git`，没有业务代码、工程安装或 MO-Harness 测试结果。
- V2 仍是设计方案，当前阶段不引入 V2 能力。

## 当前协作边界

- 用户负责所有代码相关内容及落盘操作，包括源码、测试、工程配置、脚本、目录、依赖环境、基线运行副本和 Git 操作。
- AI 提供完整代码或补丁、命令、原版对照、设计解释、审查和验证方法。
- AI 可直接维护 `docs/`、`AGENTS.md`、项目 Skill 以及其他协作规则、进度、决定和验收证据文件。
- 未获某一次操作的明确授权时，AI 不替用户执行代码相关写操作。

## 本次新增事实

- 用户执行 V1-00-B 后提供了以下汇总：快照根目录为 `D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018`，Git HEAD 为 `b0bdc57bf20303a7683f0e8defe71711436b946c`，文件数为 78，`SourceUnchanged=True`，`CopyMatchesSource=True`。
- AI 只读检查了实际快照、外部 `snapshot-manifest.json`、当前来源文件和捕获前后 Git 状态证据；78 个文件全部匹配，未发现缺失、多余或哈希差异。
- [基线 manifest](../baseline/manifest.json) 已写入固定快照位置、冻结时间、外部 manifest 的字节数与 SHA-256，以及全部 78 个文件条目；`reference_test_results_recorded` 仍为 `false`。
- 当前主机默认 `python` 为 3.11.3，不满足原项目 `requires-python >=3.12`；参考虚拟环境解释器为 Python 3.12.14，可作为阶段 C 的引导解释器。
- 已新增[V1-00-C 用户执行脚本](../stages/V1-00-C-环境与基线测试.md)。脚本从冻结快照建立独立运行副本，创建新的 Python 3.12 虚拟环境，记录依赖与平台，隔离秘密和运行状态，执行测试，并在测试后重新核对冻结快照。
- 旧进度记录 `0001` 至 `0004` 均未修改。

## 已存在产物与证据

- [来源文件白名单](../baseline/source-files.txt)：78 个文件。
- [基线选择与排除说明](../baseline/SELECTION.md)。
- [已冻结基线 manifest](../baseline/manifest.json)：包含 78 个路径、字节数和 SHA-256。
- 外部快照根目录：`D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018`。
- 外部快照 manifest：`D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018/evidence/snapshot-manifest.json`。
- [V1-00-B 快照脚本](../stages/V1-00-B-快照执行.md)。
- [V1-00-C 环境与基线测试脚本](../stages/V1-00-C-环境与基线测试.md)。
- [V1-00 阶段计划](../stages/V1-00.md)。
- [上一条完整状态](0004-2026-10-18-V1-00-B-preflight-passed.md)。

## 实际验证

2026-10-18，在 `D:/My/MO-Harness` 使用 PowerShell 7.6.5 进行只读检查，实际结果如下：

- 用户提供的 V1-00-B 脚本汇总：`FileCount=78`、`SourceUnchanged=True`、`CopyMatchesSource=True`。
- 外部快照 manifest 状态：`verified`；条目数：78；路径唯一数：78。
- 快照 `content/` 实际文件数：78；相对路径与 manifest 双向差异：0。
- 独立重新计算快照文件字节数与 SHA-256：78/78 匹配，问题数 0。
- 当前来源目录与固定快照：78/78 匹配，证明复核时来源仍与所冻结内容一致。
- 捕获前后 Git 状态证据逐行一致；未暂存补丁为 256181 字节，已暂存补丁为 0 字节；来源 HEAD 与记录值一致。
- 项目内 manifest 与外部 manifest 的 78 个文件条目差异：0。
- 外部 manifest 当前字节数：19948；当前 SHA-256：`54eeb49ad9a74474b8cd0d5b7b04286a1a1de9749497474ddf783ac52e5af9cc`；与项目内记录一致。
- V1-00-C PowerShell 代码静态解析错误数：0。
- V1-00-C 首次 `New-Item` 前的只读预检：快照状态 `verified`，文件数 78，引导解释器 `Python 3.12.14`，运行目标尚不存在。
- 阶段 C 的安装、pytest 收集和完整测试未运行；静态解析与只读预检不能替代实际执行。

## 尚未验证

- 尚未创建阶段 C 的独立运行副本和虚拟环境。
- 尚未记录隔离环境中的最终依赖解析结果。
- 尚未执行固定基线上的 pytest 收集和完整测试，原版通过数、失败数及平台差异未知。
- 尚未在测试后复核快照是否仍保持 78 个哈希一致；当前只能证明阶段 B 完成后和阶段 C 执行前一致。
- 尚未创建、安装、导入或测试 MO-Harness 工程。
- 尚未进行真实模型、CLI、Web、MCP、Jev 或其他集成验收。

## 工作区与 Git 状态

- MO-Harness：当前没有 `.git`，未初始化、未提交、无版本标签。
- MO-Harness：当前没有 `pyproject.toml`、`src/` 或 `tests/`；业务工程尚未创建。
- 原版参考目录：HEAD 为 `b0bdc57bf20303a7683f0e8defe71711436b946c`，工作区存在已修改和未跟踪文件；本轮只读复核未改动参考目录。
- 固定快照位于项目外独立目录，项目内只保存其路径和校验清单。

## 阻塞与风险

- 当前无已确认业务阻塞。
- 阶段 C 依赖安装可能访问 Python 包索引；网络或包索引失败必须保留日志，不能改用不符合要求的 Python 3.11。
- 原版部分测试涉及 Shell、沙箱或平台行为；Windows 下若出现失败，应依据日志分类，不得修改冻结快照、删除断言或提前混入 V2 修复。
- pytest 非零退出码不自动等于阶段 C 失败；阶段 C 的目标是保存真实、可解释的基线结果。

## 下一步

用户完整执行[V1-00-C 环境与基线测试脚本](../stages/V1-00-C-环境与基线测试.md)，把终端最后的完整汇总发给 AI。若安装失败，同时提供 `pip-install.txt` 末尾约 30 行；若 pytest 非零，保留并提供 `pytest.txt`。AI 随后只读检查运行证据、分类原版失败，并在状态变化后创建下一编号完整进度记录。
