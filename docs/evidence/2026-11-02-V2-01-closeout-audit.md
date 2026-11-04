# V2-01 阶段收尾核对

- 日期：2026-11-02；目录：`D:/My/MO-Harness`；本轮为源码与既有证据审查，没有执行 pytest、目标业务、模型、真实 MCP、浏览器或服务。
- 比较入口：[0046 原故障](../progress/0046-2026-10-30-V2-00-started.md)、[当前阶段](../stages/V2-01.md)、[0067](../progress/0067-2026-11-02-V2-01-mcp-lifecycle-fixed.md)；阶段标准没有修改。
- 结论：原始 5 项故障已有对应修复通过证据；V2-01 尚不满足全部收尾条件，不能标完成、转入 V2-02，或把测试库称为全绿。
- 核对 Git HEAD 为 `5e483b094119211c0c32549e0fe16893a8750785`，此前业务、测试、规则及文档未提交差异保持。本轮只新增本审查和阶段进行中交接记录，不改业务、配置、依赖、测试、基线或 Git。

## 原始 5 项故障的闭环

下表的测试数字是历史执行结果，本轮只核对代码、日志与哈希，未重跑。不同批次覆盖重叠，不能相加成一个测试总数。

| 0046 原失败 | 当时后果 | 当前源码／已有修复证据 | 判定 |
| --- | --- | --- | --- |
| 最终输入缺字段、类型错误，2 项 | Hook 重写后非法参数仍到达工具入口 | runtime/loop.py 在 PreToolUse 后再次 Tool.check，再进入 Permissions；0064 修复与 0065 Hook 定向集覆盖原参数化用例 | 已有修复通过证据 |
| Windows Read(~/.ssh/id_rsa)，1 项 | 分隔符使凭证拒绝未命中，得到 ask | permissions.py 同时检查原生／正斜杠及原始／实际目标；0048 的权限回归含原失败用例，后续路径与项目入口补齐 | 已有修复通过证据 |
| Windows Hook 超时、取消，2 项 | os.killpg 的 AttributeError 覆盖原结果 | hooks.py 按平台做清理，等待回收并保留取消；0065 对原两项和真实进程树验证 | 已有修复通过证据 |

核对当前原非法输入测试与旧 PreToolUse 并行测试函数 AST，均与 HEAD 的对应函数一致；不是通过改弱断言得出通过。Hook 超时／取消旧用例保留失败／取消语义，并按异步清理补齐假进程接口。历史失败不删除、不回写。

## 按阶段批次核对

| 范围 | 已有证据 | 尚未覆盖或落地 |
| --- | --- | --- |
| 第一批凭证规则 | 0048：126 passed，正常路径及原生自定义规则控制通过 | 不能由此推断全部实际路径形态都已验收 |
| 第二批统一路径／搜索候选 | 0057：272 passed；0063：327 passed，包含 33 项真实目录联接及 10 项 PureWindowsPath | 真正符号链接、UNC 共享 I/O、跨盘实际 I/O 未验收；底层枚举和检查后变化不由应用层检查保证 |
| 第三批最终输入与 Hook 顺序 | 0064／0065：顺序传递、授权失效、最终复检、后台快照和非前置事件并行；最新 Hook 集 98 passed, 1 deselected | 既有 Tool.check 只做声明的部分 schema 检查；审批持久化／恢复绑定随后续任务契约，不拿来替代当前执行边界 |
| 第四批进程清理 | 0065 Hook、0066 Shell、0067 MCP 的 Windows 故障及真实进程内定向验证；MCP 最终 27 passed | 三处实现仍独立，security/processes.py 不存在；启动／环境尚未统一；主进程提前退出、脱离树、启动中断、WSL 跨边界及真实 POSIX 等仍未验收 |

## 环境边界的具体缺口

[hooks.py 的 _run_one](../../src/mo_harness/security/hooks.py) 当前把 os.environ 全量展开后补充兼容变量，再作为 env 传给 create_subprocess_shell。HookEngine 构造接口及 Session 装配处没有传入模型密钥环境变量名称集合。冻结原版沿用同一继承方式。

[Session](../../src/mo_harness/runtime/loop.py) 已知道 self.models 中的 spec.key_env：Shell 的 Sandbox 收到该集合，MCP 的 HARNESS_SECRET_ENV 也会登记名称；Hook 没有使用它。三条策略实际不同：

| 主体 | 当前环境策略 | 审查含义 |
| --- | --- | --- |
| Shell | scrubbed_env 按模型名称集合及敏感名称正则过滤，env_keep 例外优先 | 保留现有显式例外语义，不能笼统称绝对禁止一切凭证 |
| Hook | 直接继承 os.environ，添加 CLAUDE_PROJECT_DIR／AGENTFORGE_HARNESS | 如果父环境存在已配置模型的凭证键，会被构造进 Hook 环境；本轮是源码结论，未读取真实环境值或制造真实泄漏 |
| 本地 MCP | 排除 HARNESS_SECRET_ENV，再合并服务器显式 env | 与 Hook／Shell 不同；业务服务器显式凭证与模型凭证的边界需要分别核对，不能直接套用 Shell 的全部名称正则 |

V2 总设计 8.3／8.4 已要求秘密保护及明确凭证范围，不能因为当前清理测试通过就把环境边界记为完成。现有 Hook 单元夹具还明确验证继承虚构 MODEL_API_KEY；它是旧行为证据，不是新设计的秘密保护验收。下一批应先用显式虚构的 model.key_env 复现，再做最小修复，保留普通 Hook 环境及兼容字段。没有证据表明本轮存在真实密钥外传，也没有读取或输出任何密钥值。

## 输出上限与共用模块的范围

- Shell 仍在 pump 中持续 buffer.extend；Bash 返回后才调用 ToolContext.cap。后者限制模型展示文本并保存完整内容，不是采集阶段内存上限。
- Hook 仍使用 communicate 一次收集 stdout／stderr。MCP 的 STDIO_LINE_LIMIT 只限制单条协议消息，不等于三主体统一的资源上限。
- V2 总设计 8.3 的基础输出上限仍需落实到阶段实施范围；V4 的事件／慢消费者背压和观测治理不提前实现，也不能用未来 V4 代替既有 V2 安全要求。本轮不新增阈值、配置或依赖。
- 共用 processes.py 是已规划但未实现的结构目标；现有重复实现本身不等于已证明漏洞或性能问题。后续共用底层可处理启动、环境、进程树终止、等待及诊断，但应保留主体契约：Hook 的 POSIX 直接 KILL、Shell 的 TERM → KILL／部分输出、MCP 的单请求通知与连接 EOF 关闭，不把它们强行合并成一种行为。此处是边界建议，未写新业务模块或将方案记为已接受。

## 旧失败、环境限制与后续版本事项

1. **旧契约冲突**：PreToolUse 并行测试历史 1 failed；与已接受 V2 顺序变换相矛盾，函数／断言不变。不能改回并行来让旧测试通过，也不能把它称为本轮新回归。
2. **默认 WSL 输出**：Shell 定向历史 3 failed, 76 passed, 1 skipped；三项输出失败在修改前源码同样 3 failed。Windows Git Bash 真实进程测试不等于默认 WSL 及其 Linux 后代验收；原有输出断言保留。
3. **平台证据边界**：0063 的符号链接探测为 WinError 1314，目录联接成功；这是 11-01 的历史能力记录，本轮没有重测、更改系统权限、建立共享或挂载新盘。UNC／盘符测试只有纯路径语义，不能代表实际 I/O。
4. **后续契约**：任务审批持久化、恢复绑定和中断期间逐项持久化随后续任务执行契约；不因它们尚未启动就扩大本次阶段验收范围。Tool.check 当前接受的部分校验不能宣称完整 JSON Schema。
5. **其他未验收**：真实模型／用户 MCP、原生桌面、服务加载本轮改动、高并发长时、恢复与 OS 完整隔离，均不由当前局部通过替代。

## 本轮实际检查与完整性

命令类别：rg 源码／阶段／证据定位，git status --short、git diff --check、git rev-parse HEAD，以及项目 Python `-B -` 执行仅使用标准库的只读哈希／AST／日志解析；未导入目标业务模块或运行测试。

- 冻结 permissions、hooks、sandbox、mcp_client、loop、tools/files 六份 owning source 大小及 SHA-256：**6/6 与 manifest 一致**。
- 原始失败、路径、搜索、目录联接、Hook 最新通过／旧契约失败、Shell 最新／修改前环境失败、MCP 最新共九份日志：**9/9 与既有记录 SHA-256 一致**。
- 当前 permissions.py、目录联接及纯 Windows 路径测试哈希与 0063 对应记录一致；Hook／Shell／MCP／Session 四份当前源码与各自最新证据哈希一致。最新源码标识如下，本轮未改动它们。

| 文件 | SHA-256 |
| --- | --- |
| security/permissions.py | 7518e19d7891115e918aa5d6cc73f00d107cf11622ce7dc513b9d1da20d40a50 |
| security/hooks.py | e0fdccde2f00bde8a5774cb169b0f3ac2a1b86c0491f8609bacb551cd29a1293 |
| security/sandbox.py | 1b52f6d50aa3b2ed602ef5f48851d6dbc993dcf60e45d73ca935cf2ac6146edf |
| extensions/mcp_client.py | 2ed120264f988a2a46ab6a7edeae829579300e4dd41098f9b952edfe1eba10ea |
| runtime/loop.py | ed3914519f180d0da17b7e038ff277b0aff2a7f751afb3bc342702850ef9416a |

没有将历史结果写成“本轮测试通过”，没有为了收尾运行全量、改弱断言、修改旧日志、移动版本或调整阶段标准。

## 唯一下一步

先推进 Hook 子进程的模型凭证过滤：用虚构凭证与 Session 已知模型键名称复现继承缺口，完成最小修复及必要定向验证，再明确共用进程管理、基础输出上限与平台补验的剩余交付。新增共享模块和其他结构改造仍按协作分工，不借缺陷授权一并写入。
