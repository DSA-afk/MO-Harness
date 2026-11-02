"""在独立进程组中运行 Shell 命令，可选在 bubblewrap 沙箱内。

命令在新会话中运行，因此取消或超时可通过一次 ``killpg`` 杀死整个进程树
（由脚本启动的 bash 启动的 ``sleep 60``）。
使用 bubblewrap 时，文件系统为只读，项目目录、临时目录和设置中的额外路径除外。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ShellResult:
    exit_code: int | None
    output: str
    timed_out: bool = False


def bwrap_works() -> bool:
    """当 bubblewrap 已安装且内核允许其创建命名空间时返回 True。"""
    # 先查找程序，再实际探测命名空间能力；安装存在不代表可运行。
    binary = shutil.which("bwrap")
    if not binary:
        return False
    try:
        probe = subprocess.run(
            [binary, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "true"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


# Shell 命令由可能刚读取了恶意页面的模型编写。它不获取 API Key：
# 名称看起来像密钥的环境变量会被移除。
SECRET_ENV = re.compile(r"(API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE_KEY)", re.I)
# 对沙箱命令完全隐藏（在其上挂载空 tmpfs）。
PRIVATE_DIRS = (".ssh", ".gnupg", ".aws", ".config/agentforge-harness", ".config/gh", ".qwen")


def scrubbed_env(
    secret_env: frozenset[str] = frozenset(), keep: frozenset[str] = frozenset()
) -> dict[str, str]:
    # keep 优先于显式密钥集合和名称匹配，保留原版配置优先级。
    return {
        name: value
        for name, value in os.environ.items()
        if name in keep or not (name in secret_env or SECRET_ENV.search(name))
    }


class Sandbox:
    def __init__(
        self,
        mode: str,
        writable: list[Path],
        secret_env: frozenset[str] = frozenset(),
        env_keep: frozenset[str] = frozenset(),
    ) -> None:
        # mode 决定是否探测隔离；构造时不运行用户命令。
        self.mode = mode
        self.secret_env = secret_env
        self.env_keep = env_keep
        if mode not in ("auto", "bwrap", "off"):
            raise ValueError(f"sandbox 必须为 auto、bwrap 或 off，当前值为 {mode!r}")

        # off 不进行探测；auto 允许回退，显式 bwrap 不可用则报错。
        available = bwrap_works() if mode != "off" else False
        if mode == "bwrap" and not available:
            raise RuntimeError("已配置 sandbox = bwrap，但当前环境无法运行 bubblewrap")
        self.enabled = available
        self.writable = [p.resolve() for p in writable]

    @property
    def warning(self) -> str:
        """当 ``auto`` 回退到无沙箱时设置：此情况不应静默通过。"""
        if self.enabled or self.mode == "off":
            return ""
        return (
            "当前环境无法运行 bubblewrap，Shell 命令将不受沙箱隔离 "
            '（sandbox = auto）。请安装 bubblewrap；或设置 sandbox = "off" 明确关闭沙箱'
        )

    def argv(self, command: str) -> list[str]:
        # 此处只组装参数。未启用隔离时仍通过 bash -c 执行。
        if not self.enabled:
            return ["bash", "-c", command]

        argv = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]

        # 私密目录默认覆盖为空目录；显式可写范围位于其内部时沿用原版例外。
        for name in PRIVATE_DIRS:
            private = Path.home() / name
            if private.is_dir() and not any(
                w == private or private in w.parents for w in self.writable
            ):
                argv += ["--tmpfs", str(private)]

        # 可写范围必须已存在，才追加覆盖只读根文件系统的 bind。
        for path in self.writable:
            if path.exists():
                argv += ["--bind", str(path), str(path)]

        return [*argv, "--die-with-parent", "bash", "-c", command]

    async def run(self, command: str, cwd: Path, timeout: float) -> ShellResult:
        # 调用链：Bash 工具 -> Sandbox.run -> argv。
        # 子进程使用过滤后的环境，标准错误合并到标准输出。
        process = await asyncio.create_subprocess_exec(
            *self.argv(command),
            cwd=str(cwd),
            env=scrubbed_env(self.secret_env, self.env_keep),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )

        # 输出泵入缓冲区，以便超时时仍返回已打印的内容。
        buffer = bytearray()

        async def pump() -> None:
            assert process.stdout is not None
            while chunk := await process.stdout.read(65536):
                buffer.extend(chunk)

        # 输出读取与等待退出并行，防止管道写满后阻塞子进程。
        pump_task = asyncio.create_task(pump())
        timed_out = False
        try:
            await asyncio.wait_for(process.wait(), timeout)
        except TimeoutError:
            # 超时先清理进程，再返回已收集输出与超时标记。
            timed_out = True
            await _kill_group(process)
        except asyncio.CancelledError:
            # 取消先清理进程和读取任务，再将取消异常交回调用方。
            await _kill_group(process)
            pump_task.cancel()
            raise

        # 后台子进程可能在 bash 退出后保持管道打开；不等待它。
        with contextlib.suppress(TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(pump_task, 1.0)

        return ShellResult(process.returncode, buffer.decode("utf-8", errors="replace"), timed_out)


async def _kill_group(process: asyncio.subprocess.Process) -> None:
    # Windows 使用 taskkill 清理进程树。
    if os.name == "nt":
        killer = await asyncio.create_subprocess_exec(
            "taskkill", "/PID", str(process.pid), "/T", "/F",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        await killer.wait()
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                process.kill()
        await process.wait()
        return

    # POSIX 先发送 SIGTERM；等待超时后，再发送 SIGKILL。
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, sig)
        try:
            await asyncio.wait_for(process.wait(), 2.0)
        except TimeoutError:
            continue
        return