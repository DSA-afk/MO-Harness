# MO-Harness

MO-Harness 是面向开发者的 AI Agent 执行框架与本地工作台，将模型对话、工具调用、子智能体协作和外部服务接入整合到同一套任务执行流程中，提供终端、Web 和 Windows 桌面交互界面。

通过自然语言发起任务，Agent 可以读取与编辑项目文件、执行命令、搜索信息、拆分子任务，并在交互界面中展示回复、工具输入输出和需要确认的操作。适用于代码仓库分析、开发辅助、文件处理和多步骤任务执行。

## 主要功能

| 功能 | 说明 |
| --- | --- |
| 多模型接入 | 通过 OpenAI 兼容接口连接模型，按模型配置服务地址、密钥环境变量及请求参数；框架上下文窗口统一为 1M Token，支持流式响应。 |
| 文件与命令工具 | 提供文件读取、写入、编辑、目录匹配、内容搜索和 Bash 命令执行，围绕当前项目完成操作。 |
| 网络与任务工具 | 提供网页读取、网络搜索、待办列表、计划确认和第二意见工具。 |
| 子智能体协作 | 通过 Task 派发子任务；子智能体拥有独立上下文，可配置模型、提示词和工具范围，最终结果返回主会话。 |
| MCP 扩展 | 接入 stdio 与 HTTP MCP 服务，发现外部工具，并通过 ToolSearch 按需加载工具定义。 |
| 上下文管理 | 跟踪上下文用量，支持手动与自动压缩历史，对较长工具结果进行打包处理。 |
| 会话记录与接续 | 保存 JSONL 会话转录，通过会话 ID 或最近会话入口加载历史，继续对话。 |
| 权限与执行控制 | 提供工具权限模式、操作审批、路径拒绝规则及 Hook 扩展，在执行过程中处理授权与拦截。 |
| 可视化工作台 | 查看流式回复、模型返回的思考内容、工具详情、任务计划、文件与差异；支持主会话与子智能体过程查看。 |

## 交互方式

- **终端交互**：在项目目录中启动对话，切换模型与权限模式，执行任务或接续历史会话。
- **命令行调用**：通过 `-p` 执行单次任务，支持从标准输入读取提示词，便于脚本集成。
- **Web 工作台**：在本地浏览器中管理会话，查看工具调用、审批、文件与任务过程，支持深浅主题和回复复制。
- **Windows 桌面窗口**：安装可选桌面依赖后，通过 WebView2 打开同一工作台，提供独立窗口与原生窗口操作。

## 快速开始

需要 Python 3.12+。Windows 启动器还需要 Git for Windows 提供的 Git Bash。

### 安装与启动

```powershell
git clone https://github.com/DSA-afk/MO-Harness.git
cd MO-Harness
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[web]"
.\start.cmd
```

如需 Windows 桌面窗口，将安装命令中的 `.[web]` 改为 `.[web,desktop]`，并确保系统具备 WebView2 Runtime。未安装桌面依赖时，启动器使用浏览器打开工作台。

启动器使用 `config/dashscope/` 下的模型与行为配置。优先读取 `DASHSCOPE_API_KEY` 环境变量；未配置时，通过隐藏输入接收密钥，并使用 Windows DPAPI 保存到本地。默认模型以 `config/dashscope/settings.toml` 为准。

可通过 `start.cmd -Port 8766` 指定端口，或用 `start.cmd -NoBrowser` 仅启动服务。服务默认监听 `127.0.0.1`；手动打开时使用终端打印的完整地址，在终端按 `Ctrl+C` 停止服务。更多参数见 [Windows 启动说明](LOCAL_START.md)。

### 命令行使用

激活虚拟环境，并配置好模型、行为设置及对应的密钥环境变量后，可直接调用：

```powershell
# 交互式终端
mo-harness

# 执行一次任务
mo-harness -p "阅读当前项目，概括主要模块及其调用关系"

# 接续当前目录最近的会话
mo-harness --resume last

# 启动 Web 界面并打开窗口
mo-harness --open

# 指定项目目录
mo-harness --cwd D:/path/to/project
```

启动后进入侧栏“后台运行”，首次点击“启用后台运行”即可准备当前工作区的任务库，再填写任务、提交并明确启动执行。默认任务库位于当前项目的 `.local/tasks.db`，无需额外终端初始化；`--task-db` 仍可覆盖库路径。查看页面不会创建库，启用也不会自动提交或执行任务。

点击左下角“本地工作区”，再点击齿轮，弹窗左侧会显示与顶部下拉框一致的全部模型，选中任意项即可在右侧编辑模型名、Base URL 和 API Key。“保存配置”仅保存所选项，不切换当前会话或修改默认项；“保存并使用”同时切换当前会话并设为下次启动默认模型。执行中不能切换当前模型，可单独保存配置；切换编辑项前会提示未保存内容。API Key 留空保持现有值，新输入密钥由 Windows 当前用户的 DPAPI 加密，读取设置不返回明文。页面配置保存在配置目录的 `web-models.json`；原 TOML 及未编辑预设保留，修改名称会保存为新名称配置，不覆盖另一个现有模型。该私人文件及临时文件已加入忽略规则。

上下文容量统一为 1,000,000 Token，自动压缩阈值为 800,000 Token，不再由各模型条目覆盖；旧 `context_window`／`soft_budget` 键兼容读取但不生效。这是框架本地策略，服务商实际支持的容量仍由对应接口决定。后台单次请求保守预留整个窗口，默认三次请求的总额度为 3,000,000 Token。

`--model` 指定模型注册表中的模型 ID，`--mode` 选择权限模式，`--agent` 配合 `-p` 运行指定子智能体。Windows 启动器设置的配置路径与密钥只作用于其进程；单独运行 CLI 时需在当前终端配置相应环境。

## 配置与扩展

| 入口 | 用途 |
| --- | --- |
| [models.toml](models.toml) | 模型注册表，配置兼容接口地址、密钥环境变量、上下文与请求选项。 |
| [config/dashscope/](config/dashscope/) | Windows 启动器使用的模型覆盖配置与运行设置。 |
| [.claude/agents/](.claude/agents/) | 项目级子智能体定义，配置提示词、模型与工具范围。 |
| [内置 Skills](src/mo_harness/extensions/playbooks/) | 以 `SKILL.md` 组织可复用的任务指导与推理剧本。 |
| [MCP 接入](src/mo_harness/extensions/mcp_client.py) | 外部 MCP 服务配置加载、连接与工具接入。 |
| [Hook 扩展](src/mo_harness/security/hooks.py) | 在会话、工具调用和上下文压缩等生命周期节点执行扩展逻辑。 |

模型配置先加载仓库根目录的 `models.toml`，再由配置目录中的同名文件补充或覆盖。密钥通过模型的 `key_env` 指定环境变量，也可由配置目录中的 `secrets.env` 提供；环境变量优先。

| 环境变量 | 用途 |
| --- | --- |
| `AGENTFORGE_HARNESS_CONFIG` | 指定模型覆盖、行为设置及秘密配置所在目录。 |
| `AGENTFORGE_WORKSPACE` | 指定工作区根目录。 |
| `AGENTFORGE_SESSIONS_DIR` | 指定会话转录保存目录。 |

上述变量名保留现有兼容约定。Windows 启动器默认关闭外部 MCP 与 Hook 加载，可通过 `-EnableMcp`、`-EnableHooks` 分别启用。

## 执行流程与模块

```text
终端 / Web / 桌面工作台
    → Session 组织上下文与模型请求
    → 模型返回文本或工具调用
    → Hook、权限检查与必要审批
    → 内置工具 / 子智能体 / MCP 服务
    → 结果回传模型，记录事件与会话转录
```

| 目录 | 职责 |
| --- | --- |
| `src/mo_harness/core/` | 消息、事件与流式响应组装。 |
| `src/mo_harness/runtime/` | 会话循环、工具调度、取消、压缩与子任务协调。 |
| `src/mo_harness/providers/` | OpenAI 兼容接口请求与响应转换。 |
| `src/mo_harness/context/` | 提示词组装、上下文预算与工具结果打包。 |
| `src/mo_harness/security/` | 权限、审批规则、Hook 与平台沙箱。 |
| `src/mo_harness/storage/` | 会话转录保存与历史读取。 |
| `src/mo_harness/tools/` | 文件、命令、搜索、计划、网络与 Judge 工具。 |
| `src/mo_harness/extensions/` | 子智能体、Skills、MCP 与 Jev 第二意见模块。 |
| [frontend/](frontend/) | Web 与桌面共用的前端。页面结构在 `index.html`，原生 ES 模块和样式分别在 `assets/js/`、`assets/styles/`。 |
| `src/mo_harness/interfaces/` | CLI、终端、Web HTTP／WebSocket 服务、桌面窗口桥与文件预览接口。 |
| `tests/`、`evals/` | 回归测试与推理评测用例。 |

项目还提供 `mo-harness-jev` 用于第二意见与结果记录，`mo-harness-eval` 用于比较 `bare`、`playbooks`、`critic` 三种无工具推理分支。

## 开发状态与文档

当前处于 V2 能力完善阶段，持续改进路径权限、Hook 最终输入校验和进程生命周期。已有定向回归与界面验证覆盖具体场景，模型服务、外部 MCP 和平台沙箱需结合实际环境验证；会话历史接续不等同于中断任务的自动恢复。V3 评测与策略改进、V4 治理与可观测性属于后续规划。

- [文档索引](docs/README.md)：架构设计、版本计划与设计决定。
- [开发进度](docs/progress/README.md)：各模块的实现状态、验证范围与后续工作。
- [协作规则](AGENTS.md)：开发、审查和验收约定。
- [界面设计](DESIGN.md)与[产品说明](PRODUCT.md)：工作台交互与视觉规范。

## 上游来源

项目基于 AgentForge Harness 的冻结源码演进，包含目录分层、中文交互、工作台界面与执行能力改进。来源文件与哈希见[基线清单](docs/baseline/manifest.json)，上游版权及 MIT 许可文本见[上游来源与许可声明](docs/UPSTREAM_ATTRIBUTION.md)。
