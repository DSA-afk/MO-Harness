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
