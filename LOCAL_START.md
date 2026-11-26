# 本机启动

项目目录：`D:/My/MO-Harness`。当前版本和阶段见 [进度入口](docs/progress/README.md)。下方冻结配置说明来自早期 V1 源码对照；不代表当前运行模型配置，也不代表真实模型调用已经验证。

## Windows 桌面窗口

用户已授权可选 Windows 桌面外壳，本机 `.venv` 已安装所批准的七项依赖，未升级已有包。`start.cmd` 启动的 Web 服务在检测到 `pywebview` 时打开 WebView2 原生窗口，采用与页面同色的标题栏；没有该可选依赖时保留原 Edge / Chrome 回退。工程配置中以 `desktop` 可选依赖记录此入口，普通 Web 使用不要求安装。

双击桌面的 **MO-Harness** 图标即可打开工作台。快捷方式由项目虚拟环境的 `pythonw.exe` 运行 `start-desktop.pyw`，启动期间隐藏控制台。需要输入密钥或查看启动错误时，在项目目录双击 `start.cmd`。使用 `start.cmd -NoBrowser` 可以单独启动浏览器服务。

原生标题栏支持拖动、最小化、最大化／还原和关闭。点击 × 或按 Alt+F4 会结束原生窗口，工作台随后取消未结束的前台轮次、关闭会话并释放本地服务端口。最小化可保留窗口稍后继续。已显式启动的独立后台任务由各自的 Supervisor 管理。早期 UI 验证见 [记录](.local/web-polish-20261031/evidence.md)。

## 启动入口与前置条件

仓库根目录的 `start.cmd` 将参数转交给同目录的 `start.ps1`。PowerShell 脚本使用项目内 `.venv\Scripts\python.exe`，并查找 Git Bash；缺失时直接报错，不自动创建虚拟环境或安装依赖。Web 所需依赖也需要事先准备。

准备好环境后，启动入口为 `start.cmd`。没有可用密钥时，脚本要求输入北京地域的 DashScope API Key，输入不会显示；保存后进入 Web 启动流程。这里描述的是源码设计的使用方式，不代表本机已经启动成功。

| 项目 | 冻结配置与目标路径 |
| --- | --- |
| 默认模型 | `qwen-plus` |
| API 端点 | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| 模型与行为配置 | `config/dashscope/models.toml`、`config/dashscope/settings.toml` |
| Python 环境 | `.venv` |
| 会话数据 | `.local/sessions` |
| 本地密钥文件 | `.local/dashscope-key.dpapi` |
| 默认端口 | `8765` |
| Python 模块入口 | `mo_harness.interfaces.cli` |

脚本把 `AGENTFORGE_HARNESS_CONFIG` 指向本项目的 `config/dashscope`，把 `AGENTFORGE_WORKSPACE` 指向项目根目录，并将 `AGENTFORGE_SESSIONS_DIR` 指向 `.local/sessions`。这些环境变量名保持原版兼容契约。

## 密钥处理

普通启动优先使用已有的 `DASHSCOPE_API_KEY` 环境变量；没有该变量时才读取本地 DPAPI 文件。需要输入密钥时，使用 `Read-Host -AsSecureString`，再按冻结逻辑通过 Windows DPAPI 为当前 Windows 用户加密保存。

`-SetKey` 会显式更新保存的密钥，完成后退出，不启动服务。解密后只把明文临时放入进程环境，转换用的 BSTR 指针在 `finally` 中清零并释放；脚本结束时恢复进入脚本前的 `DASHSCOPE_API_KEY`。本轮没有读取、生成、保存或验证真实密钥。

## 参数说明

以下为使用示例，当前 V1 不执行，包括 `-Check`。

```powershell
.\start.cmd -Check                 # 配置与依赖导入、Bash 版本及密钥配置状态检查
.\start.cmd -SetKey                # 更新当前 Windows 用户保存的 API Key 后退出
.\start.cmd -Port 8766             # 使用指定端口
.\start.cmd -NoBrowser             # 启动 Web 服务，但不自动打开浏览器
.\start.cmd -NoPrompt              # 需要输入密钥时直接报错，不弹出交互提示
.\start.cmd -EnableMcp             # 允许 CLI 加载外部 MCP 配置
.\start.cmd -EnableHooks           # 允许 CLI 加载外部 Hook 配置
```

`-Check` 会创建 `.local`、设置进程环境、运行 Python 导入和 Bash 版本命令，因此不是只读的源码检查。它不启动 Web 或请求模型；密钥配置状态仅依据环境变量非空或 DPAPI 文件存在，不证明密钥可解密、有效或有余额。

启动器默认传入 `--no-mcp` 与 `--no-hooks`，所以即使行为配置中 `mcp_enabled = true`，普通启动也不会加载外部 MCP；需要显式提供对应启用开关。

## 浏览器与停止方式

默认传入 `--open`；`-NoBrowser` 改为 `--web`。浏览器应使用终端打印的完整地址，其中包含本次服务的访问令牌。关闭浏览器不等于结束前台服务；停止方式为在启动终端按 `Ctrl+C`。

PowerShell 脚本等待 Python 进程结束并沿用其退出码。批处理保留原版的 `if errorlevel 1 pause`，便于双击后查看错误，没有额外改写批处理退出码逻辑。

Windows 下沿用 Git Bash 执行工具命令及现有权限检查；`sandbox = "auto"` 继续使用既有的平台选择和降级行为，不能把配置存在视为文件系统隔离已验证。

界面静态文案修改后需要刷新页面；后端代码或提示词变化后需要重新启动服务。上述操作及实际平台行为均未在本阶段运行验证。

## 计划、文件回退与备份核对

以下命令用于 V2 后台任务。在仓库根目录打开 PowerShell，将 `$db`、`$session`、`$task` 设为正在使用的任务库绝对路径、会话 ID 和任务 ID。

### 保存任务计划与查看进度

每个任务库最多容纳 128 个待处理任务，其中 4 个位置预留给受控子任务。运行中、等待中及可手动恢复的暂停任务保留位置，满载时可在已有任务完成或取消后用原请求键重试。

先运行 `status` 取得当前版本。任务仍排队时，可保存 UTF-8 JSON 计划文件。例如 `plan.json` 保存以下内容。

```json
{
  "plan": "先核对尺寸，再准备交付稿",
  "steps": [
    {"step_id": "order-137-dimensions", "description": "核对尺寸"},
    {"step_id": "order-137-draft", "description": "准备交付稿", "depends_on": ["order-137-dimensions"]}
  ]
}
```

```powershell
$py = ".\.venv\Scripts\python.exe"
$state = & $py -m mo_harness.interfaces.tasks --db $db status $task --session $session | ConvertFrom-Json
& $py -m mo_harness.interfaces.tasks --db $db save-plan $task --session $session --version $state.version --file .\plan.json
```

每次保存提交完整计划。修改已有步骤时，沿用该步骤在 `work_state.steps` 中的版本。CLI 的 `status` 与工作台顶栏「任务」中的任务详情显示已提交的计划、步骤、会话待办及未决事项。待办的来源可追溯到成功的 `TodoWrite` 调用；未确认的调用保留调用 ID，供人工核对。

### 预览与回退一组选定文件

在工作台打开任务，点「查看文件与回退点」，选择写入记录并预览。CLI 使用相同的调用 ID，请将示例中的 `$first`、`$second` 替换为所选调用 ID。先让本次执行及可能写同一文件的外部程序停止。

```powershell
& $py -m mo_harness.interfaces.tasks --db $db preview-files $task --session $session --invocation $first --invocation $second
& $py -m mo_harness.interfaces.tasks --db $db rewind-files $task --session $session --invocation $first --invocation $second
```

系统按写入逆序逐项恢复，保留每一项的事件和结果。后续编辑、权限变化或未确认的写入会阻止相应回退。进程中断后，先预览同一清单。状态为 `restored` 的项目已经完成，再次提交会跳过。状态为 `restoring` 的项目需要核对现场，包括目录归属、原文件是否存在、当前内容及其他编辑行为。确认已经恢复原内容时，使用预览返回的 `restore_started_seq` 及现场依据登记结论。

```powershell
& $py -m mo_harness.interfaces.tasks --db $db reconcile-file $task --session $session --invocation $first --started-seq $seq --observed restored --note "现场核对依据"
```

确认仍是这次工具写出的内容时，使用 `--observed written`。两种结论都会重新核对当前内容，并记录对应的回退尝试、人工主体和依据。结论与文件不符时，任务库继续保留待核对状态。文件快照覆盖受控 Write／Edit 的工作区普通小文件，Shell 改动、外部服务与任意编辑器操作需要分别核对。

### 在独立目录核对升级前备份

对已有任务库运行 `init` 升级时，程序先取得执行锁，并通过 SQLite Backup API 读取升级前的一致快照；完成后在任务库同级的 `backups` 目录生成 `<库名>.schema-<版本>-<随机标识>.sqlite3`。失败可能留下 `.partial`，核对时选择已发布的完整备份。先保留当前库与备份原件，将选定备份复制到一个新的空目录，并将 `$copy` 设为该副本的绝对路径。使用**与备份迁移版本、名称和校验和一致**的项目代码和 Python 环境，重新打开副本。

```powershell
@'
from pathlib import Path
import sys
from mo_harness.storage.database import Database

# read() 以只读模式打开，先核验数据库身份及完整迁移历史。
with Database(Path(sys.argv[1])).read() as connection:
    print("SQLite 核对", connection.execute("PRAGMA quick_check").fetchall()[0][0])
    print("迁移版本", connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0])
    print("任务数量", connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
'@ | & $py -B - $copy
```

新版程序可能提示副本「尚未升级」，更早程序可能提示「数据库版本高于当前程序」。此时先选用匹配代码核对。需要验证升级时，再复制一份，在该副本上执行新版 `init`。业务切回旧库还需停止旧 Supervisor、Worker 和观察入口，并核对备份时点之后实际发生的工具及外部副作用。

任务库保存任务、事件、调用结果、权限依据及受控快照。完整对话正文仍在各个会话 JSONL 中，产物在实际工作目录，数据库内的路径继续指向原位置。独立核对只读 SQLite，恢复执行前还要核实对应转录、工作区文件、权限和配置。V2 默认保留记录。仍有待核对任务、未投递事件或回退引用时，继续保留相关库、转录、产物和备份。
