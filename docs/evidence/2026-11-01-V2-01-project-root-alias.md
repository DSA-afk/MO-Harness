# V2-01：项目根目录联接的名称丢失修复

- 日期：2026-11-01；目录：`D:/My/MO-Harness`。
- 环境：Windows 11，内核 10.0.22621，Python 3.12.14，pytest 9.1.1。
- 性质：冻结原版既有缺陷的行为修复。比较基准为本次修改前的 MO；原版另外做只读源码核对，未运行原仓库业务或测试。
- 实现：三个业务文件，两个新增测试文件，一处既有 Web 测试夹具补齐字段；无依赖、环境、Git 或前端修改。

## 触发与后果

在独立临时目录创建真实 Windows 目录联接 `.ssh -> storage`，目标只有普通测试标记 `storage/sample.txt`，从 `.ssh` 作为项目根构造 Session。随后执行 `Read(file_path="sample.txt")`，或省略 path 的 Glob/Grep。

修改前，Session 和 Permissions 各自仅保存 resolve 后的 `storage`。权限检查再拼接相对输入时，只能得到 `storage/sample.txt`；即便检查解析前后两端，也已无法看到项目入口 `.ssh`。`secret-files` 未命中；目标又属于项目，读操作被放行。Read 实际返回 `JUNCTION_MARKER`，Grep 返回该标记及文件名。正常 Session 会把成功的工具结果追加回消息历史，因此存在受限内容进入模型上下文的后果；本轮隔离复现没有调用模型或真实凭证。

同一根因还影响：

- 从 `notes/inbox -> storage` 作为项目根执行相对 Write/Edit，`curated-inbox` 未命中。测试证实错误放行的权限决策，未实际修改受限文件。
- 普通项目入口 `selected -> storage`，自定义规则限制 `/selected/private.txt`。搜索根可正常通过，但 Glob/Grep 枚举的绝对候选为 `storage/private.txt`，其入口限制丢失，原测试返回了私有测试文件名／内容。
- 子 Session 只继承父会话解析后的 cwd；Web 显式创建先 resolve、默认创建继承解析后的 cwd，两条入口均丢失限制。

这不是把所有链接或同一物理文件的所有别名都视为凭证；本次仅保留当前会话已知的项目入口及真实目标上的拒绝规则。

## 原版证据及调用链

冻结根：`D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018/content`。以下文件的字节数和 SHA-256 均与冻结清单一致：

| 冻结文件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| agentforge_harness/loop.py | 35369 | cbe2278bae71f5fd26222bc5f064bc3fd3cd3bcc612ac88175f239695d624606 |
| agentforge_harness/permissions.py | 10506 | 20e55b93b799c855037245cd9f2392abd03c58900d29fde4dc787d6f5b280d89 |
| agentforge_harness/web/server.py | 24564 | 9ed6573fb344fbe75bce1df25715a07f81d9eb09ca2059966b96e91d08b429c5 |

原版 `loop.py:121` 为 `self.cwd = cwd.resolve()`，随后 `Permissions(..., self.cwd, ...)`；`permissions.py:142` 仅保存 `project.resolve()`；子会话 `loop.py:358` 传 `cwd=self.cwd`；Web `server.py:402` 传 `self.factory(cwd.resolve(), model)`。原版 denied 还仅以实际路径字符串执行 read 正则，其他分隔符及搜索缺陷已由前面批次分别处理。

修改前 MO 已有原生／正斜杠规则匹配、显式路径两端检查、默认搜索目录和候选过滤，但保留上述根目录信息丢失链条：

`Panel.new_tab / CLI -> Session.__init__ -> Permissions.__init__ -> Session._run_one_tool -> PreToolUse -> Permissions.decide -> denied -> Read/Glob/Grep.run -> Session._run_tools -> Message(user, tool_results)`。

搜索内部是 `Glob/Grep.run -> ToolContext.search_path_allowed -> Permissions.search_path_allowed -> denied`；根目录解析后生成的绝对候选也要补回入口视图，否则只改构造函数仍不足以修复。

## 逐文件修改

| 文件／函数 | 修改前 MO | 本次实现 |
| --- | --- | --- |
| runtime/loop.py / Session.__init__ | 只存 self.cwd；权限接收真实目录 | 新存 requested_cwd = cwd.absolute()；cwd 仍 resolve；权限接收 requested_cwd |
| runtime/loop.py / run_agent | 子会话接收 self.cwd | 接收 self.requested_cwd；子会话再自行构造两种路径 |
| security/permissions.py / __init__ | 只存 self.project | 新存 requested_project；project 和 read_roots 仍为真实路径 |
| security/permissions.py / _target_rule_forms | 无此函数，各分支各自拼接 | 合并输入在项目入口下的完整路径、真实目标、项目内目标在入口下的对应路径，输出原生／正斜杠形式并保序去重 |
| security/permissions.py / denied | read／编辑 read 检查从真实 project 拼接的路径；path 检查原文和真实目标 | 三种路径规则分支调用同一候选方法；原文、相对写法匹配和规则顺序保持 |
| interfaces/web/server.py / Panel.new_tab | 默认继承真实 cwd；factory 前 resolve | 默认继承 requested_cwd；factory 前只 absolute，由 Session 同时保存两种路径 |
| tests/v2/test_web_tab_activation.py / PanelStub.factory | 替身仅有 cwd | 补 requested_cwd；原有激活、并发、拒绝断言均保留 |

`_target_rule_forms(raw, target)` 不做 I/O：target 已由共用解析函数得到；先保留输入名称和真实目标，再调用 `target.relative_to(self.project)`。仅项目内目标补回 `requested_project / relative`；外部目标的 ValueError 只表示不添加这项候选，不表示放行。实际读写根、沙箱和转录路径均未改为别名；路径解析异常仍沿原调用边界传播。

保持工具 schema、模型参数、默认搜索目录、权限模式、强制拒绝优先、审批及 Hook 顺序、排序／输出模式／数量上限。改变的是原先漏掉入口限制时的 allow 结果，现按既有规则 deny 或过滤搜索候选。本次没有性能优化主张，没有重写 Hook 或扩张读取授权。

## 实际验证

设置 `PYTHONIOENCODING=utf-8`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`。每次 basetemp 先确认不存在；真实目录联接均在本轮目录内创建，夹具核对边界和链接类型后用非递归 `os.rmdir` 删除链接本身。

修改前命令：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-win-paths-before-20261101-r1/tmp tests/v2/test_windows_project_alias.py tests/v2/test_windows_path_semantics.py
```

实际 **20 failed, 23 passed in 1.18s**。失败来自项目根别名 10 项、编辑入口规则 2 项、Session 实际工具调用 3 项、搜索候选 2 项、子会话 1 项及 Web 显式／默认创建 2 项。[原始失败日志](2026-11-01-V2-01-project-alias-before.txt)保留。

修复后命令：

```powershell
./.venv/Scripts/python.exe -B -m pytest -q --tb=short -p no:cacheprovider --basetemp=D:/My/MO-Harness/.local/test-tmp/v201-win-paths-after-20261101-r1/tmp tests/v2/test_windows_project_alias.py tests/v2/test_windows_path_semantics.py tests/v2/test_permission_path_forms.py tests/v2/test_search_path_policy.py tests/v2/test_edit_path_policy.py tests/v2/test_read_path_alias_policy.py tests/v2/test_search_candidate_policy.py tests/unit/test_permissions.py tests/unit/test_tools_base.py tests/unit/test_tools_files.py tests/v2/test_web_tab_activation.py tests/v2/test_subagent_chat.py
```

预期：原 43 项全部通过，直接相关旧用例不回退。实际 **327 passed in 3.99s**，退出 0、无失败或跳过；[通过日志](2026-11-01-V2-01-project-alias-after.txt)。未改弱断言。三个业务文件 AST 解析通过、类内无重复方法定义。

新增 43 项由真实目录联接场景 33 项和不访问网络的 PureWindowsPath 盘符／大小写／UNC 归属 10 项组成。调用真实 Session、Permissions、文件工具和 Panel.new_tab；模型／Hook 使用隔离替身，子会话使用受控 send 检查实际子权限。没有真实模型、Shell、MCP、全量测试、真实浏览器或桌面验收。

真实符号链接能力探测返回 **WinError 1314：客户端没有所需的特权**；目录联接创建成功且 is_junction 为真、is_symlink 为假，不能将目录联接结果替代符号链接验收。[能力探测日志](2026-11-01-V2-01-windows-link-capabilities.txt)。未更改系统权限。未访问真实 UNC 共享；实际磁盘 I/O 只在 D 盘的隔离测试目录。

保存日志时核对源／目标哈希相同；检查三个本轮临时目录的绝对边界、祖先链和子项无残留重解析点后清理，均已确认删除。

| 证据 | SHA-256 |
| --- | --- |
| windows-link-capabilities.txt | B9C274BDDB83F135175DFDDA1FA3BAB498E47CC885A601CDC401FEFA8A0438C6 |
| project-alias-before.txt | 558D1CBB4D742B314E7B1BA64312CC12F2EFEE5CE90B2F062C04F0119ACB942F |
| project-alias-after.txt | 471D81DF16DEF47AD01D88E2C37E11F39598C54BD96E085358F5105111D6CF50 |

## 修复后文件标识及剩余边界

| 文件 | SHA-256 |
| --- | --- |
| src/mo_harness/security/permissions.py | 7518e19d7891115e918aa5d6cc73f00d107cf11622ce7dc513b9d1da20d40a50 |
| src/mo_harness/runtime/loop.py | 15d1fcf5d18d6840e2b36abf7f4782944079affe0e79f69af07104a39844d9dc |
| src/mo_harness/interfaces/web/server.py | a5e3d3b75f27bc24fbba666d3d3c7b32a7d9d2560b74e9f3c74cbb1b4bd410e4 |
| tests/v2/test_windows_project_alias.py | cb9ab87151cadbe939eb14dafb031a77da1909ce994fe35ffd602b4e9ef4e98b |
| tests/v2/test_windows_path_semantics.py | 521429ce9851f51af4f651ae47a4b3f3ce9f0f401db40b938bea8ae50129ea92 |
| tests/v2/test_web_tab_activation.py | e24494e68452c07089c014e501c245c8880ad44ddf510608b16f6a07b8e7e957 |

当前无 `.git`，未提交／推送。前端 index.html 哈希保持本轮开始值 `39dd2e08d75b196b985bd2b8d981d67b13bb7f554b81143916856663b6fd2d8a`；未重启已有服务，本结果不证明其已加载新代码。

真实符号链接、真实 UNC 共享 I/O、底层目录枚举、检查后目标变化和完整 OS 隔离仍未验收；历史转录没有入口字段，不追溯推断旧入口。Hook 重写后 schema／合并顺序及跨平台进程生命周期仍属 V2-01 后续批次；本次闭环不代表整个阶段完成。
