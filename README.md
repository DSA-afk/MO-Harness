# MO-Harness

MO-Harness 是用于学习 Agent 工程的 Python 项目。V1 以冻结的 AgentForge Harness 源码为依据，按职责调整目录、导入、命令入口和资源定位，并按既定规则中文化框架提示与说明；保留原有逻辑、协议、默认值和异常边界。

**V1 的确认依据是源码对照，不是运行验收。** 当前流程不运行测试、评测、导入冒烟、安装、构建或真实服务。源码和配置存在，不代表模型接口、浏览器交互、平台兼容性或安装包已经验证。各阶段的真实状态以[进度目录](docs/progress/README.md)中编号最大的记录为准。

- [项目文档入口](docs/README.md)：版本设计、阶段和决定。
- [Windows 启动说明](LOCAL_START.md)：启动脚本、参数与密钥处理。
- [协作规则](AGENTS.md)：源码分工、冻结对照及接续方式。
- [冻结清单](docs/baseline/manifest.json)：参考文件、独立快照位置与哈希。

## 源码范围与调用链

终端和 Web 接收输入后进入同一个 `Session`。主循环组织上下文和模型请求，处理工具调用、权限与 Hook，再记录消息和事件；不同界面消费这些事件并展示结果。

```text
CLI / 终端 / Web
    → Session.send
    → 上下文组装与 Provider 流式请求
    → 工具调用、权限、Hook 与结果回传
    → 消息、事件、转录与界面输出
```

| 源码目录 | 职责 |
| --- | --- |
| `src/mo_harness/core/` | 消息、事件和流式响应组装 |
| `src/mo_harness/runtime/` | 完整 Session 主循环、取消、压缩及子任务协调 |
| `src/mo_harness/providers/` | OpenAI 兼容请求与流式响应转换 |
| `src/mo_harness/context/` | 上下文预算、提示词组装与工具结果打包 |
| `src/mo_harness/security/` | 工具权限、审批相关规则、Hook 和沙箱 |
| `src/mo_harness/storage/` | JSONL 转录与恢复读取 |
| `src/mo_harness/tools/` | 文件、Shell、计划、搜索、Web 和 Judge 等工具 |
| `src/mo_harness/extensions/` | Agent、Skill、MCP、Jev 及内置资源 |
| `src/mo_harness/interfaces/` | CLI、终端、Web 服务、静态页面与文件预览 |
| `src/mo_harness/evaluation/` | 冻结原版的单轮、无工具推理评测 |

Jev 是针对类型化问题提供第二意见并记录结果的独立模块。推理评测比较 `bare`、`playbooks`、`critic` 三种分支，使用关键词或模型裁判评分；它不等同于 V3 的完整 Agent 轨迹评测、策略优化或递归改进。

## 环境与使用入口

工程配置要求 Python 3.12+。Web 依赖放在 `web` 可选依赖组；Windows 启动器还要求 Git Bash。Linux 文件系统隔离依赖对应平台和工具，不能从 Windows 的 `sandbox = "auto"` 推断隔离已生效。

以下命令仅说明使用方式，本阶段没有执行。Windows 环境准备的示例为：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[web]"
```

准备好环境后，可通过根目录 `start.cmd` 使用 DashScope 配置。首次需要密钥时，脚本以隐藏输入接收，并按冻结逻辑使用 Windows DPAPI 保存；已有 `DASHSCOPE_API_KEY` 环境变量优先。具体选项见[本机启动说明](LOCAL_START.md)。当前 V1 也不执行 `start.cmd -Check`，因为它会修改进程环境并运行导入检查。

安装工具按 [pyproject.toml](pyproject.toml) 注册三个命令：

| 命令 | 模块入口 | 用途 |
| --- | --- | --- |
| `mo-harness` | `mo_harness.interfaces.cli:main` | 终端、无界面执行、Web 与会话恢复 |
| `mo-harness-jev` | `mo_harness.extensions.jev:main` | `ask` 提问、`outcome` 登记真实结果、`report` 汇总 |
| `mo-harness-eval` | `mo_harness.evaluation.reason_eval:main` | 推理评测、续跑及结果比较 |

例如，安装后的命令用法为：

```text
mo-harness --model qwen3.8-max
mo-harness --model qwen3.8-max --web
mo-harness --model qwen3.8-max --resume last
mo-harness-jev report
mo-harness-eval --model qwen3.8-max --arms bare,playbooks --limit 5
```

示例模型 ID 来自冻结配置，不代表当前厂商服务或账户已确认可用。命令尚未通过安装后执行验证；直接调用 Python 模块时也需要相应环境和依赖。

## 配置与资源

模型注册表首先读取根 [models.toml](models.toml)，随后读取配置目录中的同名文件。后者按模型 ID 补充或覆盖字段；模型条目优先于合并后的 `defaults`。`settings.toml` 则在 `Settings` 默认值上覆盖已声明字段。

| 配置项 | 含义 |
| --- | --- |
| `AGENTFORGE_HARNESS_CONFIG` | 覆盖配置目录；默认是用户目录下的 `.config/agentforge-harness` |
| `AGENTFORGE_WORKSPACE` | 覆盖工作区根目录 |
| `AGENTFORGE_SESSIONS_DIR` | 覆盖会话数据目录 |
| 模型的 `key_env` | API Key 所在环境变量的名称，不是密钥值 |

这些环境变量名及原有默认路径属于冻结兼容契约，不随项目名称统一替换。读取模型密钥时，环境变量优先于配置目录中的 `secrets.env`。

[DashScope 模型配置](config/dashscope/models.toml)与[行为配置](config/dashscope/settings.toml)由 Windows 启动器通过 `AGENTFORGE_HARNESS_CONFIG` 选中，默认模型为 `qwen-plus`。启动器默认传入 `--no-mcp` 和 `--no-hooks`，需显式使用 `-EnableMcp`、`-EnableHooks` 才允许加载对应外部配置。

三类包内资源按迁移后的目录登记打包：

- [Web 页面](src/mo_harness/interfaces/web/static/index.html)：位于 `interfaces/web/static/`。
- 内置剧本：位于 `extensions/playbooks/*/SKILL.md`，由 Skill 加载器及推理评测读取。
- [评论者提示词](src/mo_harness/extensions/builtin_agents/critic.md)：位于 `extensions/builtin_agents/`。

根模型表、DashScope 配置、[评测用例](evals/cases.toml)和启动脚本继续使用源码仓库布局；本阶段没有扩展原版的包内资源范围。资源映射对齐不等同于 wheel 安装后路径已验证。

评测用例的题目、陷阱说明、字段、顺序及评分正则均保留冻结数据。中文字段说明与逐条标题是注释，不进入模型输入。评测入口仍要求显式指定 `--model`，不会使用 `settings.toml` 的 `default_model`；默认 `--max-tokens=2000` 会覆盖模型调用配置中的对应上限。

## 版本边界与验证口径

| 版本 | 范围 |
| --- | --- |
| [V1](docs/V1-严格复现开发文档.md) | 冻结源码复现、既定分层与自然语言中文化 |
| [V2](docs/V2-能力完善开发文档.md) | 后续的可恢复任务、调度、安全与交付能力完善 |
| [V3](docs/V3-Agent评测与受控自我改进开发文档.md) | 后续的 Agent 评测、受控策略优化与有限预算研究实验 |
| [V4](docs/V4-治理与可观测性开发文档.md) | 后续的上下文与记忆治理、日志、可观测性及运行稳定性 |

V2/V3/V4 文档描述规划，不能据此宣称能力已经实现或实验已运行。完成 V1 源码对照也不会自动切换版本；后续实施需依据阶段记录和用户明确要求。V4 复用 V2 可靠执行和 V3 核心评测，V3-04 研究实验不是前置；已有安全、恢复与验收要求不因新增 V4 后移。

V1 按 [ADR-0007](docs/decisions/ADR-0007-v1-source-comparison-only.md) 只做静态文本、哈希、TOML 和 AST 等源码对照。已有 `tests/`、历史结果及失败记录保留，不新增、修改或执行测试，也不以启动、安装或真实服务替代源码验收。

冻结的 spike 文件用于历史实验参考，其用途与边界登记在 [V1-09](docs/stages/V1-09.md)；不把它们复制为本阶段待运行检查。原版已知限制继续保留，参见 [V1-08](docs/stages/V1-08.md) 和 [V1-09](docs/stages/V1-09.md)。

## 来源与协作

冻结快照纳入了参考仓库当时的修改及行为相关未跟踪文件，不能仅用参考仓库路径或 Git HEAD 代替固定内容。来源与文件哈希见[基线清单](docs/baseline/manifest.json)，选择范围见[基线选择说明](docs/baseline/SELECTION.md)。

新项目根目录暂不创建 `LICENSE`、`NOTICE`，工程配置也不引用这两个不存在的文件；冻结快照中的原许可证和第三方声明继续保留，并随本仓库源码收录于[上游来源与许可声明](docs/UPSTREAM_ATTRIBUTION.md)。相关决定与对外分发边界见 [ADR-0003](docs/decisions/ADR-0003-license-files-deferred.md)。

接续开发时，从 [AGENTS.md](AGENTS.md)、[进度规则](docs/progress/README.md)、最新进度、阶段文档和实际文件开始。文档、聊天中提供的代码以及旧验证摘要均不能代替本轮实际源码核对。
