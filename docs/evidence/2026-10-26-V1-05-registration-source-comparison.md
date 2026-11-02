# V1-05 正式注册源码对照与阶段收尾

- 日期：2026-10-26；工作目录：`D:/My/MO-Harness`。
- 环境：Windows/PowerShell，项目 `.venv/Scripts/python.exe`，Python 3.12.14。
- 首次对照的实际目标：[tools/__init__.py](../../src/mo_harness/tools/__init__.py)，1,389 字节，SHA-256 `cfda8a565f9d1f747a58f2c44c7737224ba5ec79482a121e659facd4a5123655`；收尾期间的注释变化见下文。
- 结论：**源码对照一致（未运行测试）**。本轮完成正式注册确认，V1-05 其余模块保持已有完成范围与限制。

## 冻结核验

使用 [manifest](../baseline/manifest.json) 的冻结 content 根目录，以下大小和 SHA-256 均匹配；其中 skills.py、agents.py、mcp_client.py 仅用于下一阶段准备，不代表已迁移：

| 冻结路径（相对 agentforge_harness） | 字节数 | SHA-256 |
| --- | ---: | --- |
| tools/__init__.py | 960 | 2b63adf442a1b46fb1454bf1f666f4658a40286b5c409c1d0e1a0f99dfc01081 |
| loop.py | 35369 | cbe2278bae71f5fd26222bc5f064bc3fd3cd3bcc612ac88175f239695d624606 |
| skills.py | 6916 | a22eb78990c56b41977bc205daeaa4d93418ec5b94f311b09140ee646e066045 |
| agents.py | 4911 | 8a2d87936c698ad88421d82943c5114056cf8874ab26d31121d471f47f41ee94 |
| mcp_client.py | 24105 | a2a32b327fccb5b64348a32bdf783db1399d71afde713c527bf7faba650f80db |

## 注册源码与调用位置

仅将冻结 tools/__init__.py 的 7 个导入模块前缀 `agentforge_harness.tools` 映射为 `mo_harness.tools`：base、files、judge、plan、shell、todo、web。完整 AST 与用户实际文件相同，`ast.dump(..., include_attributes=False)` 的 SHA-256 为 `65cf8bb5da93e17bea577261f749e64d50d3da2610b244f6f670c8f04041e470`。文档字符串和其他运行字符串无差异；未忽略字符串。

只读解析对应实际模块，14 个导入类（3 个基础类型及 11 个具体工具）均存在。源码逐项确认：

- 签名为 `default_tools(web_allow_private: bool = False) -> dict[str, Tool]`。
- 实例顺序为 Bash、Read、Write、Edit、Glob、Grep、TodoWrite、ExitPlanMode、WebFetch、WebSearch、Judge。
- 仅 WebFetch 接收 web_allow_private；其他实例使用冻结默认构造调用。
- 每次调用新建列表与工具实例，再按 tool.name 构造字典；无实例缓存、去重检查或新增异常捕获。
- __all__ 保留 Tool、ToolContext、ToolResult、default_tools 四项；ToolSearch、Skill、Task 和 MCP 不进入默认列表。
- 冻结 loop.py:127 在 tools 为 None 时调用 default_tools(settings.web_allow_private)，显式空字典仍保留；137–142 按条件额外注册 Skill/Task；199–200 单独构造共享 loaded 集合的 ToolSearch。
- 新项目尚无 runtime/loop.py。本次是注册文件与冻结调用点的源码对照，未验证实际导入、Session 初始化或工具执行。

## 执行与变更范围

使用 Get-Content、rg、Get-ChildItem、Test-Path 读取实际文件和调用位置。AST/哈希检查通过 PowerShell 单引号 here-string 经 stdin 传给 `./.venv/Scripts/python.exe -B -I -`，只使用标准库读取与解析文件，没有导入、执行目标业务或创建检查脚本。

预期：冻结哈希一致、7 处导入映射后完整 AST 相同、注册类存在。实际：检查退出 0，各项一致。

与上一轮本聊天保留的 82 文件哈希快照对照，仅 `src/mo_harness/tools/__init__.py` 由用户从空文件写入；其他 81 个既有文件保持，另有上一轮新建的 0026 进度。当前审查以 83 个源码、测试、根工程配置、基线元数据和历史进度文件为只读保护范围。

本轮只维护阶段计划/索引并新增本证据、0027 进度；业务实现、配置、测试、依赖、基线和 Git 不由 AI 修改。项目未初始化 Git，无提交号。

**未运行测试（按用户要求，仅源码对照）**；未运行 Ruff、构建、安装、导入冒烟、启动、真实服务或工具构造。旧测试/失败/跳过记录不回写，V1-05 历史运行结果不作为本次执行结果。

收尾复核时，工具注册文件在 AI 未写入的情况下再次变化：第 23 行普通注释中的“传给”变为“传e给”。实际最新文件为 1,390 字节，SHA-256 `b41c643adc0409557fb597e1382cdc1ef06e26b9d4e44c6f8c9bd48de756fd53`；逐行核对仅此注释差异，完整 AST 仍相同，其余 82 个受保护文件未变。保留用户编辑，没有覆盖业务文件；0027 记录保留首次对照时的文件哈希，最新字节状态以此补充为准。此变化不构成新的模块里程碑。

## 阶段收尾与下一阶段准备

V1-05 的 base/files/shell/todo/plan/web/Jev/Judge 保持已记录的完成范围，ToolSearch 与正式注册按 ADR-0007 完成源码对照。Jev 已记录的非阻塞说明笔误及平台限制未在本轮处理或复验；完整 Session、运行、集成和真实环境仍未验证。

下一步为 extensions/skills.py。读取冻结完整 skills.py、agents.py 及相关 Session/终端调用位置后，聊天候选代码按 2 处导入、10 个明确自然语言字符串常量（包含 Command.render 文档字符串）映射，内存完整 AST 与冻结一致，dump SHA-256 为 `e8d34162ee362b7ba9bd6bec10c8a6383b6e27e2a46839665a45a1341c2f81f4`。该草稿未写入业务文件；实际 extensions/skills.py 尚不存在，内置 playbooks/builtin_agents 也尚未迁移。
