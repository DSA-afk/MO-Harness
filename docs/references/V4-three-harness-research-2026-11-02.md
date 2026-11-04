# V4 三方调研：DeepSeek Harness、Codex、Claude Code

- 日期：2026-11-02（Asia/Shanghai）。
- 任务依据：用户要求深入研究三家在上下文、记忆、日志、可观测性和运行时五方向的做法，再为 MO 制定方案；随后明确允许分三个子智能体研究、主智能体汇总。
- 对应方案：[V4 总设计](../V4-治理与可观测性开发文档.md)。本文件保存研究依据与取舍，不另建动态进度或第二份实施计划。
- 实际实施状态读取[最新进度](../progress/README.md)。本轮没有修改业务实现、配置、依赖、测试或 Git，没有运行三家产品、MO 服务、真实模型或测试。

## 1 来源、版本与证据等级

“DeepSeek Harness”已定位为官方 [deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness)，不替换成 Deep Agents 或使用 DeepSeek 模型的第三方框架。

| 对象 | 本次读取依据 | 能证明与不能证明的内容 |
| --- | --- | --- |
| DeepSeek Harness | commit `ce7073d51254c26cd63b22a60835b8f948deb447`；提交时间 2026-10-29 16:13:15 UTC；官方 subsystem 文档和下列 owning code | 能核对已读分支；未运行，不能宣称平台行为或效果验收 |
| Codex | 2026-11-02 实际打开的官方文档；部分 developers.openai.com 地址重定向至 learn.chatgpt.com | 是公开产品/配置/协议行为；本次未审查 owning source 或固定代码 SHA，不推断数据库事务及内部记忆算法 |
| Claude Code | 同日实际打开的官方文档；官方仓库 commit `f0b737f94f3b09bafd851ce47414f9877e06922e`，提交时间 2026-11-02 07:12:56 UTC；只读下列两个内置 mod | 部分组件有源码证据，不等于完整核心公开；动态文档行为不自动适用于所有旧版本 |
| MO-Harness | 本机 HEAD `5e483b094119211c0c32549e0fe16893a8750785` 加当前未提交文件；按本任务入口定向读取 | 描述当前代码和设计的差异；HEAD 不代表未提交工作区，文档不是业务能力证据 |

本记录用“源码核对”“官方契约/行为”“MO 设计”“未建立证据”区分结论。没有用社区文章、论坛或第三方拆包替代官方实现证据。社区包使用类似官方 namespace，也不能据此认定官方归属。

## 2 DeepSeek Harness

### 2.1 上下文：追加事实，派生活动视图

**源码核对。** `Session.append` 对事件做 JSON 快照、校验与深冻结，再按序提交；`deriveMessages` 从活动 surface 派生模型历史，替换视图不删除原事件。已读 `append`、`commit`、`deriveMessages`。[Session owning source](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/packages/core/session/src/index.ts)

**源码核对。** `SystemPrompt.assemble` 按 scope 合并并确定性排序贡献；`refreshContext` 处理动态上下文。稳定 prompt 与运行时内容、工具 schema 的职责分开。[System prompt owning source](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/packages/core/system-prompt/src/index.ts)

**源码核对。** `BasicCompactionEngine` 自动压力/溢出路径挂载可选 toolResultPruner 时先裁剪；手动 compactRegion 不必经过此路径。溢出重试要求替换 generation 前进；模型切换失败不直接覆盖路由。[Compaction owning source](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/packages/compaction/compaction-basic/src/index.ts)

**官方契约。** 压缩边界维护工具调用与结果配对，替换针对模型视图，不能将摘要当成执行事实。[Compaction contract](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/docs/subsystems/compaction.md)

**MO 取舍。** 采用来源明确的活动视图、稳定/动态区分、先裁剪后摘要、无改善停止重试；继续使用 V2 权威记录，不复制 Cordis、TypeScript service seam 或第二套执行状态机。

### 2.2 记忆：先分清 session 与跨会话知识

**官方契约。** Session 是内存事件记录，持久化由独立 backend 装配；创建 Session 不自动保证耐久。会话可恢复和派生，不等于具备用户偏好、TTL、纠正与删除的完整跨会话治理。[Session contract](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/docs/subsystems/session.md)

**未建立证据。** 本次已读核心和 subsystem 中，没有建立官方完整长期记忆生命周期的证据；这不等于断言整个仓库绝对没有相关能力。检索遇到的社区 memory 扩展不作为官方能力依据。

**MO 取舍。** 将会话、任务事实、摘要、记忆和策略版本分开。记忆类型/权限、候选采纳、有效期、替代、撤销及派生清理由 MO 自行设计，不冠以“复现 DeepSeek 记忆”。

### 2.3 日志：接受、持久化与投影不是一个承诺

**官方契约。** 内存 append、backend 接受和 flush 的耐久屏障分开；恢复保留有效连续前缀，取得写所有权后才追加业务中断收尾，只读观察不擅自落盘修复。[Persistence contract](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/docs/subsystems/persistence.md)

**源码核对。** JSONL provider 的 `persistBatch` 区分物化与追加，存在 fsync、写租约、损坏尾修复和失败回滚；`open` 的锁释放错误及资源装配亦已读。[JSONL provider owning source](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/packages/session/session-persistence-jsonl/src/index.ts)

**MO 取舍。** 采用明确的 accepted/committed/projected/exported 语义；V2 SQLite 事务和 outbox 保持权威，不照搬 JSONL 为第二权威，也不把内存事件通知当作崩溃恢复保证。

### 2.4 可观测性：采集与交付、ledger 与 ops 分开

**官方契约。** Session telemetry 区分 canonical event 镜像 ledger 与无原日志位置的 ops；游标不是交付确认，emit 只应入队。脱敏在副本上执行，失败扣住导出；redaction seam 本身不带默认规则。[Session telemetry contract](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/docs/subsystems/session-telemetry.md)

**有限源码核对。** 已读 sink 类型和抽象接口，没有完整审查 coordinator 实现；不把非阻塞与故障隔离契约说成已做压力实测。[Telemetry interface source](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/packages/session/session-telemetry/src/index.ts)

**官方契约。** OTel 基础设施创建独立 channel，不替产品决定内容、身份和分享策略；product telemetry 与 session telemetry 分工不同。[OTel contract](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/docs/subsystems/otel.md)、[Product telemetry contract](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/docs/subsystems/product-telemetry.md)

**MO 取舍。** 借鉴采集与交付隔离、来源 envelope、幂等关联及失败计数；默认字段白名单与外发关闭，不复制“没有脱敏规则也继续导出原文”的边界。

### 2.5 运行时：进程退出不等于管理范围已收敛

**官方契约，未读 owning implementation。** subprocess 明确 pipe/inherit/collect，内存尾缓冲及 spill 各有限额，输出丢失需显式标记；`done` 与管理范围的 `waitForExit` 不同，主进程退出后的管道排空有界。[Subprocess contract](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/docs/subsystems/subprocess.md)

**官方契约。** Scope 的 disposer 将可见范围和资源所有权关联；spill 层负责保存原文/locator，消费者自己决定预览与失败回退，不能推导无限 inline 是安全策略。[Scope contract](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/docs/subsystems/scope.md)、[Spill contract](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/docs/subsystems/spill.md)

**MO 取舍。** 采用 owner、幂等清理、退出/排空/后代/未知分离及真实字节限额；MCP 协议不使用普通日志的丢字节策略。V2 基础清理先完成，V4 深化多消费者压力、关闭和容量。

## 3 Codex

### 3.1 上下文：指令链与渐进加载

**官方行为。** AGENTS 从全局到项目层级构造指令链，每级选定文件并受总预算约束；Skill 初始提供元数据，使用时再读正文。[AGENTS](https://learn.chatgpt.com/docs/agent-configuration/agents-md)、[Skills](https://learn.chatgpt.com/docs/build-skills)

**MO 取舍。** 采用作用域、预算和按需正文；不机械复制某个客户端的字符/百分比限制。规则优先级、导入权限和内容来源由受信程序处理，各区用量在清单中分项保存。

**边界。** Responses API 的 compaction 是可用供应商能力，不能据此断言所有 Codex 客户端内部使用相同算法。MO 保留通用 compactor 和可选 Provider 适配。[Codex Prompting Guide](https://developers.openai.com/cookbook/examples/gpt-5/codex_prompting_guide)

### 3.2 记忆：默认开关、后台生成与使用分离

**官方行为。** 当前 Codex 已有本地记忆，总功能默认关闭；启用后避开活跃/短会话并等待闲置后台生成。生成与使用可独立关闭，支持清空本机 store；与 ChatGPT web memory 不同。[Memories](https://learn.chatgpt.com/docs/customization/memories)

**官方配置。** memories 配置公开提取/整合模型、闲置/年龄/批次数等控制；另有 history.persistence/max_bytes、log_dir、SQLite state 目录。单个 history 上限不代表所有 rollout、诊断及数据库共用清理规则。[Config reference](https://learn.chatgpt.com/docs/config-file/config-reference)

**MO 取舍。** 采用生成/召回独立和低优先后台工作，但明确保存可用，自动提取默认关且仅产候选。逐条更正、撤销 epoch、派生清理和备份恢复规则是 MO 增量，不能宣称 Codex 已公开相同算法。

### 3.3 日志与可观测性：不能混淆几种遥测开关

**官方行为。** OTel 日志导出默认关闭，原始用户 prompt 单独 opt-in；事件关联会话、模型、请求与工具。另一方面，匿名 analytics/metrics 有独立默认行为，不能概括成“Codex 所有遥测默认关闭”。[Advanced config](https://learn.chatgpt.com/docs/config-file/config-advanced)

**MO 取舍。** 采用结构化事件、内容采集独立、后台批量导出；自行选择全部外部导出默认关闭。本地安全诊断与权威执行记录分开，指标标签保持有界，不复制产品匿名统计默认。

### 3.4 运行时与协议：读历史、执行恢复、限流分别建模

**官方协议。** app-server 分 Thread/Turn/Item，审批携带对应身份；`thread/read` 与 `thread/resume` 分开，历史可分页，压缩有生命周期事件。WS 入站队列满返回 `-32001`，该传输仍有 experimental/unsupported 标记。[App-server](https://learn.chatgpt.com/docs/app-server)

**MO 取舍。** 用现有业务 ID 建立生命周期，读历史不隐式恢复执行；接入限额和客户端输出限额分别实现。重连先补事件，再恢复订阅；无法确认的写操作不自动重做。

**未建立证据。** 上述 WS 入站限流不能证明全部输出、进程树与关闭资源均有界；本次没有核对 Codex 内部 schema、事务原子性、逐条删除传播或操作系统进程回收实现。MO 对应保证必须自己验证。

## 4 Claude Code

### 4.1 上下文：索引常驻、正文按需、压缩后重注入

**官方行为。** 压缩后根指令、无路径规则和自动记忆从磁盘重注入；路径规则重新按需触发，后台工作不因压缩重启。Skill 描述和正文分别加载。[Context window](https://code.claude.com/docs/en/context-window)、[Skills](https://code.claude.com/docs/en/skills)

**有限源码核对。** `agents-md` mod 在 prompt.context 合并来源，Read 成功且未拒绝才附加子目录指令；按 loop/子 Agent 去重，切换项目根清状态。[Instruction mod source](https://github.com/anthropics/claude-code/blob/f0b737f94f3b09bafd851ce47414f9877e06922e/mods/agents-md/hooks/register.ts)

**MO 取舍。** 采用重新构建必要上下文和来源缓存失效，压缩不重复启动后台资源。缓存键关联项目、权限、来源与 Agent 身份；不把进入 prompt 的文字当作强制权限。

### 4.2 记忆：短索引与主题文件，不等于完整撤销

**官方行为。** 自动记忆按仓库跨 worktree 共享，本地 MEMORY.md 初始最多读 200 行或 25KB；主题文件按需读取。查看/编辑/关闭与删除是不同操作，记忆不随普通转录 TTL 自动清理。[Memory](https://code.claude.com/docs/en/memory)

**官方行为。** 普通子 Agent 不加载主对话自动记忆，可配置 user/project/local 独立记忆；开启后有对应读写工具的产品取舍。[Subagents](https://code.claude.com/docs/en/sub-agents)

**MO 取舍。** 采用短索引和作用域，记忆权限不自动扩大工具权限；SQLite 版本权威、Markdown 为投影，worktree 环境事实不无条件共享。官方文件删除没有证明清除全部旧上下文、摘要和备份，MO 另定义派生失效与删除状态。

### 4.3 日志：数据类别和删除范围需要明确

**官方行为。** 本地转录为内部 JSONL 格式，不能当稳定集成接口；恢复不等于重跑中断工具或重建所有后台进程。[Sessions](https://code.claude.com/docs/en/sessions)

**官方行为。** 转录/历史可能保存明文敏感内容；普通会话有自动清理，记忆、历史和其他入口范围不同。purge 展示计划，但临时内容与备份有边界；供应商侧保留又是另一层。[Application data](https://code.claude.com/docs/en/claude-directory)、[Data usage](https://code.claude.com/docs/en/data-usage)

**MO 取舍。** 分类保留、引用保护与清理预览；诊断默认安全引用。自己的导出 schema 要版本化，不依赖别人的内部 JSONL；不把按天删转录套到恢复/审计事实。

### 4.4 可观测性：等待与执行分离，内容和目的地受控

**官方行为。** OTel 可分别观察交互、模型及工具等待/执行；trace 为 beta，原文另行开启。仓库配置不能改向遥测；OTEL_* 不直接继承给 Bash/Hook/MCP/LSP。Hook 跨度另有 detailed beta tracing 与接入条件，普通开关不足以保证可用。[Monitoring](https://code.claude.com/docs/en/monitoring-usage)

**有限源码核对。** 已读 telemetry mod 的调用方 gate、发送器和结束 flush；它是内置第一方 analytics 接口，不等于用户 OTel exporter。[Telemetry mod source](https://github.com/anthropics/claude-code/blob/f0b737f94f3b09bafd851ce47414f9877e06922e/mods/telemetry/hooks/register.ts)

**MO 取舍。** 采用等待/执行分解和受信配置边界；本地时间线先行，OTLP 可选。业务关联、秘密字段、队列容量和导出失败都独立于任务成功判定。

### 4.5 运行时：重连不等于重试业务，异步 Hook 不是审批

**官方行为。** MCP 连接重试、调用和远端任务分别处理；stdio 关闭有平台差异，远端任务可能在客户端退出后继续。[MCP lifecycle](https://code.claude.com/docs/en/mcp#how-claude-code-stops-a-stdio-server)

**官方行为。** 异步 Hook 不参与当前授权，后台超时/teardown 与前台不同。PreToolUse 的超时默认可继续正常权限流程，也可配置失败阻断；明确拒绝仍会阻断。Bash 沙箱不自动覆盖 Hook、MCP、文件工具或原生 Windows。[Hooks](https://code.claude.com/docs/en/hooks)、[Sandboxing](https://code.claude.com/docs/en/sandboxing)

**MO 取舍。** 采用明确资源归属、平台分列与重连/重执行分离；不复制无界后台等待、策略失败默认继续或平台隔离缺口。已有 V2 最终权限、清理和隔离要求保持。

## 5 MO 当前入口核对

下表只陈述本次已读入口，不据此声称已审查全库。工作区已有并行未提交改动，研究未覆盖、重置或提交这些文件。

| 当前文件/符号 | 本次看到的机制 | 方案接续点 |
| --- | --- | --- |
| [context.py](../../src/mo_harness/context/context.py)：build_system_prompt / ContextMeter | 规则导入、MEMORY.md 索引、响应 usage 软预算 | 分项预算与版本来源在 V2 基础上接入，V4 加取舍清单和信任治理 |
| [skills.py](../../src/mo_harness/extensions/skills.py)：skills_prompt / SkillTool | 描述索引与按需正文已经分开 | 保留机制，补来源、作用域和预算证据，不能重复包装成新发明 |
| [observation_pack.py](../../src/mo_harness/context/observation_pack.py)：pack_observations | 请求视图归档旧大结果，原历史保留；归档失败回退全文 | 补全总预算内的失败处理和治理记录，不能将显示截断说成采集有界 |
| [loop.py](../../src/mo_harness/runtime/loop.py)：system_prompt / _request_specs / compact / _stream / _add | 系统前缀缓存、MCP 按需 schema、模型摘要替换、内存消息后转录追加 | 沿 V2 存储/预算契约扩展；来源 revision、事务切换与失效传播尚不能从这些入口认定完成 |
| [transcript.py](../../src/mo_harness/storage/transcript.py)：_write / load_messages / repair_history | JSONL 追加、摘要起点、坏行跳过、缺结果报告 unknown | 保留兼容消费者，不能视为完整任务/审批/资源恢复系统 |
| [events.py](../../src/mo_harness/core/events.py)：EventBus.emit | 同步顺序调用监听器 | 非关键消费者需隔离且有界；关键持久化不能改成一概吞错 |
| [server.py](../../src/mo_harness/interfaces/web/server.py)：Panel.broadcast / socket | 连接独立 asyncio.Queue，当前创建未设 maxsize | V4 方案定义条数/字节限额及游标补齐；本次未改代码或做压力复现 |
| [hooks.py](../../src/mo_harness/security/hooks.py)、[mcp_client.py](../../src/mo_harness/extensions/mcp_client.py) | 已有定向修复、日志与各自清理机制 | 共用进程与基础输出上限仍按 V2-01 当前计划，不能推迟至 V4 |

本次同时核对了 [V2 设计第 9/11/12 节](../V2-能力完善开发文档.md)、[V3 契约与数据隔离](../V3-Agent评测与受控自我改进开发文档.md)、[V2-01 阶段](../stages/V2-01.md)和 [0069 快照](../progress/0069-2026-11-02-V2-01-hook-credentials-fixed.md)。TaskService、SQLite/outbox、上下文预算及恢复等既定要求不因本轮研究改归 V4。

## 6 汇总取舍

| 方向 | 主要借鉴 | MO 固定策略 | 不照搬/需补强 |
| --- | --- | --- | --- |
| 上下文 | DeepSeek 活动视图；Codex 指令链；Claude 按需加载和重注入 | 复用 V2 assembler，记录来源/哈希/取舍，完整交互单元压缩，校验后切换 | 不复制整个插件栈；不靠摘要维护授权；不把专有压缩设为多模型唯一实现 |
| 记忆 | Codex 后台生成与使用分离；Claude 短索引与作用域 | 显式保存优先，自动候选默认关；SQLite 版本权威；撤销及派生失效 | 不把会话当长期记忆；不自动扩大子 Agent 权限；文件删除不等于彻底遗忘 |
| 日志 | DeepSeek 耐久承诺；Codex 内容开关；Claude 分类清理 | 执行/审计/转录/诊断分流，事实不采样，诊断有限保留 | 不对所有数据套 TTL；不把可丢弃诊断策略用于执行数据库 |
| 可观测性 | DeepSeek capture/delivery；Codex 生命周期；Claude 等待分解 | 本地先行、业务 ID 关联、有界指标、外发默认关、故障可见 | 不把 telemetry 成功当任务成功；不收集未公开内部推理 |
| 运行时 | DeepSeek owner/采集契约；Codex 接入限流；Claude MCP 生命周期 | 接入/输出/协议分别有界、资源登记、关闭期限、按平台核对 | 不靠重试消除 unknown；不把主进程退出当整树收敛；不照搬平台缺口 |

完整策略、初始默认值、阶段闭环和验收条件统一维护在 [V4 总设计第 3～10 节](../V4-治理与可观测性开发文档.md)。本记录的“MO 取舍”是研究推导与本轮设计，不是三家的产品声明或运行证明。

## 7 研究限制与复核点

- GitHub connector 初期成功读取 DeepSeek 固定 SHA 的文档和核心文件，后续出现 backend-api/ps/mcp 传输失败；固定 raw 链接的 web 回退亦有 Cache miss。subprocess-local 与 telemetry coordinator 未完整审查，报告已降为契约证据，没有把失败包装成实现核验。
- Codex 依据实际打开的官方文档；未审查内部 schema、事务、删除传播及资源回收实现。API/SDK 功能没有被直接归因于所有 Codex 客户端。
- Claude Code 只核对两个公开 mod；第一方 analytics、客户 OTel、SDK、产品核心和 sandbox runtime 是不同层。未拿有限组件推断完整核心。
- 本轮未运行真实模型、产品、平台或性能实验，不给出成功率、节省 Token、时延、召回质量或内存峰值收益。默认值是工程起点，需按 V4-00 的定向场景校准。
- V4 启动时刷新实际采用的来源日期、产品版本/源码 SHA、V2/V3 接口与平台能力。此前计划和外部链接都不能代替届时的实现证据。
