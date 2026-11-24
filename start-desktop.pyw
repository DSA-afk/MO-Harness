"""Windows 桌面快捷方式入口。由虚拟环境的 pythonw.exe 无控制台启动。"""

import ctypes
import os
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path


def main() -> int:
    repo = Path(__file__).resolve().parent
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0"
    # 优先从系统 PowerShell 加载 DPAPI 模块，密钥与项目配置仍由 start.ps1 处理。
    env = os.environ.copy()
    env["PSModulePath"] = os.pathsep.join([str(powershell / "Modules"), env.get("PSModulePath", "")])
    try:
        if find_spec("webview") is None:
            raise RuntimeError("当前环境缺少桌面组件 pywebview。")
        # 隐藏整个控制台启动链。禁止在不可见终端中等待输入；沿用启动脚本的退出码。
        result = subprocess.run(
            [str(powershell / "powershell.exe"), "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(repo / "start.ps1"), "-NoPrompt", *sys.argv[1:]],
            cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, check=False,
        )
        if result.returncode == 0:
            return 0
        message = f"工作台退出时返回错误码 {result.returncode}。"
    except (OSError, RuntimeError) as error:
        message = str(error)

    # 仅失败时显示提示，保留原命令行入口供用户查看具体原因或设置密钥。
    ctypes.windll.user32.MessageBoxW(0, f"{message}\n可运行 {repo / 'start.cmd'} 查看详情。", "MO-Harness", 0x10)
    return 1


if __name__ == "__main__":
    sys.exit(main())
