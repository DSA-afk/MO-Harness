# 0002：V1-00-B 快照脚本兼容性修正

- 记录日期：2026-10-18。
- 当前版本：V1。
- 当前阶段：[V1-00：固定基线、工程骨架与测试入口](../stages/V1-00.md)。
- 当前工作项：V1-00-B，保存选定文件实际内容和 SHA-256，核对复制一致性。
- 当前状态：代码已提供，兼容性修正完成，等待用户执行。
- 上一条记录：[0001：V1-00 进度机制迁移快照](0001-2026-10-18-V1-00-migration-snapshot.md)。
- 记录性质：完整状态快照。

## 当前完整状态

- V1-00-A 已验收：已经形成 78 个来源文件的精确白名单和排除说明。
- V1-00-B 已提供并修正完整 PowerShell 快照脚本，但用户尚未运行；没有快照、逐文件哈希或复制一致性结果。
- V1-00-C 至 V1-00-F 尚未开始。
- MO-Harness 尚无 `pyproject.toml`、`src/`、`tests/` 和 `.git`，没有业务代码、工程安装或 MO-Harness 测试结果。
- 原版基线仍为 `not_frozen`，不得进入 V1-01。
- V2 仍是设计方案，当前阶段不引入 V2 能力。

## 当前协作边界

- 用户负责所有代码相关内容及落盘操作，包括源码、测试、工程配置、脚本、目录、依赖环境、基线快照和 Git 操作。
- AI 提供完整代码或补丁、命令、原版对照、设计解释、审查和验证方法。
- AI 可直接维护 `docs/`、`AGENTS.md`、项目 Skill 以及其他协作规则、进度、决定和验收证据文件。
- 未获某一次操作的明确授权时，AI 不替用户执行代码相关写操作。

## 本次新增事实

- 用户请求进入下一步后，AI 按最新进度记录进行了只读执行前检查。
- 快照目标 `D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018` 尚不存在，来源白名单存在且仍为 78 项，参考目录存在。
- 参考仓库 HEAD 仍为 `b0bdc57bf20303a7683f0e8defe71711436b946c`。
- 原脚本的 Git 参数 `core.excludesFile=NUL` 在当前 Git 上返回 `fatal: cannot use NUL as an exclude file`，因此未让用户执行该版本。
- 已只读验证 `core.excludesFile=` 和 `core.excludesFile=/dev/null` 均能在当前环境正常执行 `git status`，退出码为 0；脚本采用更直接的空值覆盖 `core.excludesFile=`。
- 此次修正只修改执行说明和进度文档，没有创建快照或业务文件。

## 已存在产物与证据

- [来源文件白名单](../baseline/source-files.txt)：78 个文件。
- [基线选择与排除说明](../baseline/SELECTION.md)。
- [基线 manifest](../baseline/manifest.json)：`baseline_status` 仍为 `not_frozen`。
- [已修正的 V1-00-B 用户执行脚本](../stages/V1-00-B-快照执行.md)。
- [V1-00 阶段计划](../stages/V1-00.md)。
- [上一条完整状态](0001-2026-10-18-V1-00-migration-snapshot.md)。

## 实际验证

2026-10-18 已完成以下只读预检：

- `Test-Path`：快照目标不存在，白名单存在，参考目录存在。
- 白名单非空行计数：78。
- `git rev-parse HEAD`：`b0bdc57bf20303a7683f0e8defe71711436b946c`。
- `git -c core.excludesFile= ... status --short --branch`：退出码 0，能够读取当前脏工作区状态。
- `git -c core.excludesFile=/dev/null ... status --short --branch`：退出码 0，作为备选方案已验证。
- 原参数 `core.excludesFile=NUL`：实际失败，错误为 `fatal: cannot use NUL as an exclude file`。
- 未运行快照脚本，未创建任何快照内容。

## 尚未验证

- 修正后的完整脚本尚未由用户实际执行。
- 未创建或读取固定源码快照。
- 未生成或核对 78 个文件的快照 SHA-256。
- 未记录原版 Python、依赖、操作系统和隔离环境。
- 未重新执行固定基线上的原版测试。
- 未创建、安装、导入或测试 MO-Harness 工程。
- 未进行真实模型、CLI、Web、MCP、Jev 或其他集成验收。

## 工作区与 Git 状态

- MO-Harness：最新只读检查仍未发现 `.git`；未初始化、未提交、无版本标签。
- 原版参考目录：HEAD 为 `b0bdc57bf20303a7683f0e8defe71711436b946c`，`main` 落后 `origin/main` 2 个提交，工作区存在已修改和未跟踪文件。
- 此次修正未执行 Git 写操作。

## 阻塞与风险

- 原脚本兼容性阻塞已在用户执行前发现并修正。
- 当前无已确认业务阻塞。
- 原版参考工作区可能继续变化；用户运行脚本前应停止可能修改参考文件的任务。
- 在快照和哈希核对完成前，`baseline_status` 必须保持 `not_frozen`。

## 下一步

用户完整执行[已修正的 V1-00-B 快照脚本](../stages/V1-00-B-快照执行.md)，然后把终端最后的 `SnapshotRoot`、`GitHead`、`FileCount`、`SourceUnchanged`、`CopyMatchesSource` 和 `Manifest` 汇总提供给 AI。AI 只读检查实际快照与 manifest；若证据通过，则创建 `0003` 完整进度记录并更新基线过程文档。
