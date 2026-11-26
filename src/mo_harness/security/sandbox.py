"""在独立进程组中运行 Shell 命令，可选在 bubblewrap 沙箱内。

命令在新会话中运行；POSIX 使用进程组信号，Windows 使用 taskkill 清理进程树。
超时或取消等待清理完成，无法确认回收时报告原因，不把主进程退出当作整树退出。
使用 bubblewrap 时，文件系统为只读，项目目录、临时目录和设置中的额外路径除外。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from mo_harness.security import processes
from mo_harness.security.offline import offline_command, require_offline

_logger = logging.getLogger(__name__)

# 单次 Shell 采集上限按原始字节计数，与模型展示上限分开。
SHELL_OUTPUT_LIMIT_BYTES = 8 * 1024 * 1024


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
    # 工具专用环境可以显式保留，模型凭证名始终剔除，Windows 按系统名称语义匹配。
    normalized = (lambda key: key.upper()) if os.name == "nt" else (lambda key: key)
    blocked = {normalized(key) for key in secret_env}
    return processes.build_env(
        os.environ,
        secret_env=secret_env,
        keep=tuple(key for key in keep if normalized(key) not in blocked),
        case_sensitive=os.name != "nt",
        secret_pattern=SECRET_ENV,
    )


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
        if mode not in ("auto", "bwrap", "off", "offline"):
            raise ValueError(f"未知 sandbox 模式：{mode!r}")
        if mode == "offline":
            require_offline()
            self.enabled = True
            self.writable = []
            return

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
        if self.mode == "offline":
            return offline_command("/bin/bash", "-c", command)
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
        startup = processes.ProcessStartup(self, "Shell", _cleanup_startup)
        process = await processes.start_exec(
            *self.argv(command),
            cwd=str(cwd),
            env={} if self.mode == "offline" else scrubbed_env(self.secret_env, self.env_keep),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            startup=startup,
        )


        # 保留限额内的完整原始输出；超限由泵抛错，再由外层负责进程清理。
        buffer = bytearray()

        async def pump() -> None:
            assert process.stdout is not None
            while chunk := await process.stdout.read(65536):
                processes.append_output(buffer, chunk, limit=SHELL_OUTPUT_LIMIT_BYTES)

        # 输出泵与主进程同时受监视，防止泵已超限却仍只等待主进程退出。
        pump_task = asyncio.create_task(pump())

        async def wait_process() -> None:
            waiter = asyncio.create_task(processes.wait_exit(process))
            try:
                done, _ = await asyncio.wait(
                    (waiter, pump_task),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if pump_task in done:
                    # EOF 只说明输出读完；超限或读取错误立即向外传播。
                    await pump_task
                # 即使输出提前 EOF，也要等待真正的进程退出。
                await waiter
            finally:
                # 超时、取消或泵出错时，仅撤销等待任务；主进程由外层清理。
                if not waiter.done():
                    waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)

        timed_out = False
        try:
            try:
                # 外层截止时间覆盖整个监视过程，EOF 不会重置超时预算。
                await asyncio.wait_for(wait_process(), timeout)
                # 超过宽限仍无 EOF 时明确失败，不将部分输出返回为成功。
                try:
                    await asyncio.wait_for(asyncio.shield(pump_task), 1.0)
                except TimeoutError as error:
                    raise processes.OutputDrainTimeout(
                        "Shell 主进程已退出，但输出管道在 1 秒内未关闭，输出不完整"
                    ) from error
            except (
                TimeoutError,
                asyncio.CancelledError,
                processes.OutputLimitExceeded,
                processes.OutputDrainTimeout,
                OSError,
            ) as exc:
                timed_out = isinstance(exc, TimeoutError)
                cancellation = exc if isinstance(exc, asyncio.CancelledError) else None

                async def cleanup() -> str:
                    # 进程回收与输出任务收尾都属于受保护的清理，重复取消不能打断。
                    failures: list[str] = []
                    try:
                        failure = await _kill_group(process)
                        if failure:
                            failures.append(failure)
                    finally:
                        if cancellation is None:
                            # 超时保留已输出内容；清理结束后允许剩余输出短暂排空。
                            # 泵的超限错误已由调用方处理，不能在收尾时覆盖树清理诊断。
                            with contextlib.suppress(
                                TimeoutError, OSError, processes.OutputLimitExceeded,
                            ):
                                await asyncio.wait_for(pump_task, 1.0)
                        if not pump_task.done():
                            pump_task.cancel()
                        await asyncio.gather(pump_task, return_exceptions=True)
                        # 进程树无法确认时仍释放客户端管道；这不代表后代已经退出。
                        failure = processes.close_output_pipes(process)
                        if failure:
                            failures.append(failure)
                    return "；".join(failures)

                cleaning = asyncio.create_task(cleanup())
                while True:
                    try:
                        failure = await asyncio.shield(cleaning)
                        break
                    except asyncio.CancelledError as repeated:
                        if cleaning.cancelled():
                            raise
                        if cancellation is None:
                            cancellation = repeated
                if failure:
                    _logger.warning("Shell 进程 %s 清理未完成：%s", process.pid, failure)
                if cancellation is not None:
                    raise cancellation
                if isinstance(exc, (processes.OutputLimitExceeded, processes.OutputDrainTimeout)):
                    # 超限或输出未结束均失败；树清理诊断不能被普通超时结果掩盖。
                    if failure:
                        raise type(exc)(
                            f"{exc}；进程清理未完成：{failure}"
                        ) from exc
                    raise
                if isinstance(exc, OSError) and not timed_out:
                    # TimeoutError 也是 OSError；普通超时仍沿用原来的部分输出结果。
                    # 其他读取／等待错误先清理，再传播原系统错误。
                    raise
                if failure:
                    # Bash.run 会把普通超时写成“进程已终止”；清理未确认时必须报错。
                    raise RuntimeError(f"Shell 超时，进程清理未完成：{failure}")
        finally:
            # 正常返回、取消、清理失败或其他异常都不能遗留输出读取任务。
            if not pump_task.done():
                pump_task.cancel()
                await asyncio.gather(pump_task, return_exceptions=True)
            output_error = None if pump_task.cancelled() else pump_task.exception()

        # 超时后的排空也可能首次发现超限；不能随后返回不完整的普通结果。
        if isinstance(output_error, processes.OutputLimitExceeded):
            raise output_error
        return ShellResult(process.returncode, buffer.decode("utf-8", errors="replace"), timed_out)


async def _cleanup_startup(process: asyncio.subprocess.Process) -> str:
    """启动被放弃时尚无输出泵；并行丢弃排空，避免 wait 被继承管道阻塞。"""
    failures: list[str] = []
    draining = asyncio.create_task(processes.drain_output(process))
    try:
        failure = await _kill_group(process)
        if failure:
            failures.append(failure)
    finally:
        try:
            await asyncio.wait_for(draining, 2.0)
        except (TimeoutError, OSError) as error:
            failures.append(f"启动输出排空失败：{type(error).__name__} {error}")
        failure = processes.close_output_pipes(process)
        if failure:
            failures.append(failure)
    return "；".join(failures)


async def _kill_group(process: asyncio.subprocess.Process) -> str:
    """回收 进程树Shell ；非空返回值表示清理失败或无法确认完整回收。"""
    failures: list[str] = []
    if os.name == "nt":
        failure = await processes.taskkill_tree(process)
        if failure:
            failures.append(failure)
        # 主进程兜底不消除前面的树清理诊断。
        failure = processes.kill_main(process)
        if failure:
            failures.append(failure)
        failure = await processes.wait_main(process, 2.0)
        if failure:
            failures.append(failure)
        return "；".join(failures)

    # Shell 保留 TERM 等待 2 秒、KILL 再等待 2 秒。
    return await processes.stop_posix_group(
        process, term_timeout=2.0, kill_timeout=2.0,
    )
