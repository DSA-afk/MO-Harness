# Windows 启动入口：由 start.cmd 转发参数，也可以单独调用。
# 本轮仅复现源码；检查、密钥输入和服务启动分支均未执行。
param(
    [int]$Port = 8765,
    [switch]$Check,
    [switch]$SetKey,
    [switch]$NoBrowser,
    [switch]$NoPrompt,
    [switch]$EnableHooks,
    [switch]$EnableMcp
)
# PowerShell 错误按原版中止；外部程序退出码在各调用位置单独处理。
$ErrorActionPreference = 'Stop'
$OutputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
# 以脚本所在目录定位项目，不依赖启动终端当前所在目录。
$repo = $PSScriptRoot
# 只使用项目虚拟环境中的 Python；缺失时给出提示，不自动创建或安装依赖。
$python = Join-Path $repo '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw '缺少 .venv 虚拟环境。请运行： python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e ".[web]"'
}

# 运行时创建本地数据目录，并为子进程指定配置、工作区和会话目录。
# AGENTFORGE_* 环境变量名属于兼容契约，保持冻结原值。
$localData = Join-Path $repo '.local'
New-Item -ItemType Directory -Force -Path $localData | Out-Null
$env:PYTHONUTF8 = '1'
$env:PYTHONUNBUFFERED = '1'
$env:AGENTFORGE_HARNESS_CONFIG = Join-Path $repo 'config\dashscope'
$env:AGENTFORGE_WORKSPACE = $repo
$env:AGENTFORGE_SESSIONS_DIR = Join-Path $localData 'sessions'

# 优先选择 Git Bash，避开 Windows 中同名的 WSL 启动器 bash.exe。
$git = Get-Command git.exe -ErrorAction SilentlyContinue
$candidates = @()
# 依次检查 git.exe 附近的位置，再检查 Program Files 下的 Git Bash。
if ($git) {
    $gitFolder = Split-Path $git.Source -Parent
    $candidates += (Join-Path $gitFolder 'bash.exe')
    $candidates += (Join-Path (Split-Path $gitFolder -Parent) 'bin\bash.exe')
}
if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles 'Git\bin\bash.exe') }
$bash = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $bash) { throw '未找到 Git Bash，请先安装 Git for Windows。' }
$gitRoot = Split-Path (Split-Path $bash -Parent) -Parent
# 将找到的 Bash 和配套工具目录置于 PATH 前部，供后续工具调用使用。
$env:PATH = "$(Split-Path $bash -Parent);$(Join-Path $gitRoot 'usr\bin');$env:PATH"

# 检查分支会导入配置与 Web 模块，并查询 Bash 版本，然后提前退出。
# 它不会启动 Web 或请求模型，但并非纯静态检查；V1 源码对照不执行此分支。
if ($Check) {
    @'
from mo_harness.config import load_models, load_settings
from mo_harness.interfaces.web.server import create_app
settings = load_settings()
model = load_models()[settings.default_model]
print("模型：", model.id)
print("接口地址：", model.base_url)
print("配置及依赖导入检查通过")
'@ | & $python -
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $bashVersion = & $bash --version
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Write-Host ($bashVersion | Select-Object -First 1)
    # 仅报告环境变量非空或加密文件存在，不解密、不输出密钥，也不验证鉴权。
    $available = [bool]$env:DASHSCOPE_API_KEY -or (Test-Path -LiteralPath (Join-Path $localData 'dashscope-key.dpapi'))
    Write-Host "API Key 配置状态：$(if ($available) { '已配置' } else { '未配置' })"
    exit 0
}

# 保存原有密钥环境变量，供下面的 finally 在结束时恢复。
$keyFile = Join-Path $localData 'dashscope-key.dpapi'
$previousKey = $env:DASHSCOPE_API_KEY
try {
    # 显式更新密钥，或环境变量与本地密钥文件都缺失时，才进入输入流程。
    # NoPrompt 禁止交互；此分支直接报错，不尝试空密钥启动。
    if ($SetKey -or (-not $env:DASHSCOPE_API_KEY -and -not (Test-Path -LiteralPath $keyFile))) {
        if ($NoPrompt) { throw '缺少 DASHSCOPE_API_KEY，请运行 start.cmd 在本地输入。' }
        $secureKey = Read-Host '请输入北京地域的 DashScope API Key（输入不会显示）' -AsSecureString
        if ($secureKey.Length -eq 0) { throw 'API Key 不能为空。' }
        # 使用 Windows DPAPI 为当前 Windows 用户加密，保留原版存储方式。
        $encrypted = ConvertFrom-SecureString $secureKey
        [IO.File]::WriteAllText($keyFile, $encrypted, [Text.Encoding]::ASCII)
    }
    # 更新密钥或环境变量为空时，读取 DPAPI 文件并临时注入进程环境。
    # 已有环境变量优先；SetKey 会显式改用刚保存的值。
    if ($SetKey -or -not $env:DASHSCOPE_API_KEY) {
        $secureKey = Get-Content -LiteralPath $keyFile -Raw | ConvertTo-SecureString
        # 只在转换时取得明文指针，finally 负责清零并释放这块内存。
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
        try { $env:DASHSCOPE_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
    }
    # 只更新密钥时在此退出，外层 finally 仍负责恢复原环境变量。
    if ($SetKey) { Write-Host 'API Key 已为当前 Windows 用户加密保存。'; exit 0 }
    # 进入迁移后的 CLI 模块，传入项目路径和端口；其余参数保持原版。
    $pythonArgs = @('-m', 'mo_harness.interfaces.cli', '--cwd', $repo, '--port', "$Port")
    # NoBrowser 仅启动 Web；否则使用 open 分支同时打开浏览器窗口。
    if ($NoBrowser) { $pythonArgs += '--web' } else { $pythonArgs += '--open' }
    # 启动器默认禁用外部 Hook 和 MCP；只有显式开关才允许 CLI 加载。
    if (-not $EnableHooks) { $pythonArgs += '--no-hooks' }
    if (-not $EnableMcp) { $pythonArgs += '--no-mcp' }
    # 等待前台 Python 进程结束，并沿用它的退出码。
    & $python @pythonArgs
    exit $LASTEXITCODE
} finally {
    # 正常结束、异常或 SetKey 提前退出时，都恢复进入脚本前的密钥变量。
    $env:DASHSCOPE_API_KEY = $previousKey
}
