"""Linux 工具进程的离线环境。父进程通过标准输入输出交付请求及结果。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def namespace_flags(*, nested: bool = False) -> list[str]:
    # 由空根开始，只提供系统程序库。每次调用都有私有 /work 与 /tmp。
    argv = [
        "/usr/bin/bwrap", "--unshare-all", "--unshare-user",
        "--cap-drop", "ALL", "--new-session", "--die-with-parent", "--clearenv",
        "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/work",
        "--setenv", "LANG", "C.UTF-8",
    ]
    if not nested:
        argv.append("--disable-userns")
    for name in ("bin", "lib", "lib64"):
        source = "/usr/" + name
        if Path(source).is_dir():
            argv.extend(["--ro-bind", source, source, "--symlink", source, "/" + name])
    return [*argv, "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--tmpfs", "/work", "--chdir", "/work"]


def offline_command(*command: str) -> list[str]:
    return [*namespace_flags(), "--", *command]


def require_offline() -> None:
    # 使用与实际请求完全相同的挂载及命名空间探测，失败即停止装配。
    if sys.platform != "linux":
        raise RuntimeError("offline 工具进程隔离仅支持 Linux bubblewrap")
    try:
        subprocess.run(offline_command("/bin/true"), check=True, env={}, cwd="/",
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("Linux 内核未能启动 offline 工具进程隔离") from error
