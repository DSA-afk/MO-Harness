# V1-05 ToolSearch 冻结源码对照证据

- 日期：2026-10-26；执行目录：`D:/My/MO-Harness`。
- 环境：Windows/PowerShell，项目 `.venv/Scripts/python.exe`，Python 3.12.14。
- 实际文件：[tools/search.py](../../src/mo_harness/tools/search.py)。
- 依据：[ADR-0007](../decisions/ADR-0007-v1-source-comparison-only.md) 与 [ADR-0005](../decisions/ADR-0005-chinese-natural-language.md)。
- 结论：**源码对照一致（未运行测试）**。只读文本、哈希与 AST 解析；没有导入或执行目标业务模块。

## 冻结来源与当前文件

按 [manifest](../baseline/manifest.json) 指定的 `D:/My/MO-Harness-baselines/agentforge-harness-b0bdc57-dirty-20261018/content` 核对以下文件，大小和 SHA-256 均匹配：

| 冻结文件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| agentforge_harness/tools/search.py | 3083 | 62809afcdb171128961bb6c524c1d48398ad02e98b6a810434a6a768b913f0e4 |
| agentforge_harness/tools/base.py | 3096 | a08deea679e96e4179445d516c53b407c354d200da1bf768a5b7078151f7c491 |
| agentforge_harness/tools/__init__.py | 960 | 2b63adf442a1b46fb1454bf1f666f4658a40286b5c409c1d0e1a0f99dfc01081 |
| agentforge_harness/loop.py | 35369 | cbe2278bae71f5fd26222bc5f064bc3fd3cd3bcc612ac88175f239695d624606 |

快照清单 `evidence/snapshot-manifest.json` 同时匹配 manifest：19,948 字节，SHA-256 `54eeb49ad9a74474b8cd0d5b7b04286a1a1de9749497474ddf783ac52e5af9cc`。

当前 `src/mo_harness/tools/search.py`：4,613 字节，SHA-256 `e156d93ce57493f95919fd1018647b5e364ec56742a00e7ce2f143533782d7e8`。

## 明确映射与完整 AST

仅映射导入 `agentforge_harness.tools.base` → `mo_harness.tools.base`，以及下表 7 个字符串常量。每项在冻结 AST 中恰好匹配一次；保留其他全部字符串、文档字符串、签名、表达式和控制流。

| 位置 | 冻结文本 | 当前文本 |
| --- | --- | --- |
| query 描述 | `"select:NAME1,NAME2" loads those exact tools; any other text is a keyword search over tool names and descriptions` | `"select:NAME1,NAME2" 精确加载这些工具；其他文本按工具名称和描述进行关键词搜索` |
| max_results 描述 | `keyword search only (default 5)` | `仅用于关键词搜索（默认 5）` |
| 动态描述 | `These tools exist but their definitions are not loaded. Before calling one, load it with this tool; it can be called from the next step on. Deferred tools:\n` | `以下工具已存在，但其定义尚未加载。调用前请先通过本工具加载定义，从下一步起即可调用。延迟工具：\n` |
| 无匹配结果前缀 | `no deferred tool matches ` | `没有延迟工具匹配 ` |
| 部分缺失说明 | `\nNot found: ` | `\n未找到：` |
| 成功结果前缀 | `Loaded ` | `已加载 ` |
| 成功结果数量后缀 | ` tools:\n` | ` 个工具：\n` |

表中 `\n` 表示实际换行，英文/中文前缀及数量后缀中的空格保留。f-string 的变量、`!r`、列表内容与 JSON 调用未修改。模块顶部文档字符串已与冻结文件相同，无需映射。普通注释和排版不影响 AST，没有统一忽略字符串。

对两棵完整语法树执行 `ast.dump(..., include_attributes=False)` 后相同；UTF-8 编码的 dump SHA-256 均为 `6452153b5633740a5a7807e5a1f933d995a7a75617e68fc27b7367622c11d090`。另外直接比较当前与冻结 `Tool.spec` 方法 AST，结果相同。

## 分支、状态与调用点

- `ToolSearch` 的名称、`read_only=True`、schema 结构与 required 保持；`query` 是必需字段，`max_results` 仅在关键词分支读取。`ctx` 保留原签名但不使用。
- 每次访问 description 都调用 deferred 回调并对名称排序；每次 run 单独获取一次 deferred 字典。构造器保存 loaded 原对象，不复制集合。
- `query` 保留 `str(...).strip()`，`select:` 前缀区分大小写。精确选择按逗号拆分、去除空项，保留输入顺序和重复项；found 与 missing 分别保序，不采用 max_results。
- 关键词保留小写 ASCII 字母数字分词、重复词及子串匹配。命中名称计 3 分，否则命中描述计 1 分；按 `(-score, name)` 排序，同分按原始名称排序。
- 保留 `int(tool_input.get("max_results") or 5)`：缺省和零值回退到 5；负值按 Python 负切片处理，不新增范围限制。
- 无匹配直接返回 `is_error=True`，不更新 loaded；全部缺失时也走该分支。部分命中则返回已找到定义，并附缺失名称。重复命中会重复生成 spec 和计数，集合自身仍去重。
- `loaded.update(found)` 发生在 spec 生成之前。spec 或 JSON 序列化失败时不回滚 loaded；回调、描述访问、转换与生成结果的异常均不在本模块捕获。
- 结果保留 `json.dumps(specs, indent=1)`，没有新增 `ensure_ascii=False`、`ctx.cap` 或 JSON 协议字段。
- 冻结 Session：`loop.py:199–200` 创建共享 loaded 集合及 ToolSearch；`218–226` 仅在启用延迟模式时筛选尚未加载的 `mcp__` 工具；`228–233` 在请求中排除这些定义，并按 deferred/loaded 状态加入 ToolSearch spec。
- 冻结 `loop.py:654` 单独路由 ToolSearch；`657–693` 保持 check → PreToolUse → 应用重写 → Permissions → 必要时 refusal/审批 → run 的顺序。Hook 重写后未再次 check；通用异常包装在 Session 层，取消不在 TOOL_CRASHES 中。
- 冻结 `loop.py:596、620、704` 将 content/is_error 交给消息和 Hook；本次核对的调用链未按上述英文前缀解析状态。自然语言映射不更改工具返回结构，但不据此保证真实模型行为相同。

以上是实际源码关系；新项目完整 Session 尚未迁移，不能写成当前运行链已验证。

## 实际执行与写入边界

读取命令使用 `Get-Content -LiteralPath ...`、`rg -n ...`、`Get-Item` 与 `Test-Path -LiteralPath '.git'`。两次 AST 对照和受保护文件哈希核对均使用 PowerShell 单引号 here-string 将只读 Python 代码经 stdin 传入：

`@' ... '@ | ./.venv/Scripts/python.exe -B -I -`

其中第一项只调用标准库 ast/hashlib/json/pathlib/sys：读取 manifest、核验快照大小和哈希、按上表精确转换冻结 AST、比较完整 dump，并记录实际文件哈希。第二项只在内存解析拟交付的注册代码，与冻结 tools/__init__.py 的 7 处导入映射后 AST 比较。没有执行 ast 对应的业务代码，也没有创建检查脚本文件。

预期：哈希均匹配、明确映射后的完整 AST 相同、不改变受保护文件。实际：各项只读检查退出 0；82 个既有文件在源码审查前后 SHA-256 均未变化（src、tests、docs/baseline、既有 progress 和现存根工程配置）。按相对路径排序并以 `path:sha256` 换行拼接后的聚合 SHA-256 为 `40fd26e68c8a0c0476d9885c532b3cb6e0cd89459a3f3a6499964238c64d4811`。

本轮仅新增本证据与对应进度记录。业务源码、测试、工程配置、依赖、冻结基线、历史进度和 Git 均未修改。项目 `.git` 不存在，无提交号或标签。

**未运行测试（按用户要求，仅源码对照）**；未执行 Ruff、构建、安装、导入冒烟、启动或真实服务调用。历史测试结果、失败与跳过未复验或回写。

## 下一步边界

`src/mo_harness/tools/__init__.py` 实际仍为 0 字节。拟交付注册代码仅在聊天提供，由用户写入；内存中的代码按 7 处包路径映射后与冻结完整 AST 相同，dump SHA-256 为 `65cf8bb5da93e17bea577261f749e64d50d3da2610b244f6f670c8f04041e470`，不代表目标文件已实现。

注册保持 11 个默认工具的顺序、web_allow_private 仅传给 WebFetch、4 项 __all__；ToolSearch 仍由 Session 单独构造，不加入 default_tools。写入后再做实际文件源码对照，V1-05 整体尚未完成。
