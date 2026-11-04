"""Shell、Hook 与本地 MCP 共用的环境构造和启动入口。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import signal
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping
from typing import Any
from weakref import WeakKeyDictionary

_logger = logging.getLogger(__name__)
START_SETTLE_TIMEOUT = 5.0
START_CANCEL_TIMEOUT = 2.0
# 强引用只保留尚未交付或清理失败的启动，不按 PID 保存历史目标。
_startups: set[ProcessStartup] = set()
# EOF 前关闭过的管道不能在重试时被误认为自然结束；弱键不额外持有进程。
_closed_outputs: WeakKeyDictionary[asyncio.subprocess.Process, str] = WeakKeyDictionary()


class StartupAborted(RuntimeError):
    """本次启动已被关闭，不得进入正常执行或握手。"""


async def wait_cleanup(task: asyncio.Future[Any]) -> Any:
    """等待同一个收尾任务，重复取消在任务结束后按首次消息传播。"""
    cancellation = None
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError as error:
            if task.cancelled():
                if cancellation is not None:
                    raise cancellation
                # shield 对内部取消可能生成空消息；从实际任务取回原取消。
                task.result()
                raise error
            if cancellation is None:
                cancellation = error
        except Exception as error:
            # 等待方已取消时，清理异常只补充诊断，不能替换首次取消。
            if cancellation is not None:
                cancellation.add_note(f"清理失败：{type(error).__name__} {error}")
                for note in getattr(error, "__notes__", ()):
                    cancellation.add_note(note)
                raise cancellation from error
            raise
    if cancellation is not None:
        raise cancellation
    return result


async def run_cleanup(*steps: Callable[[], Awaitable[Any]]) -> None:
    """按顺序尝试全部关闭步骤，保留首个错误，其余错误作为说明。"""
    async def finish() -> None:
        first: BaseException | None = None
        for step in steps:
            try:
                await step()
            except (Exception, asyncio.CancelledError) as error:
                _logger.warning("关闭步骤失败：%s %s", type(error).__name__, error)
                if first is None:
                    first = error
                else:
                    first.add_note(f"后续清理失败：{type(error).__name__} {error}")
                    for note in getattr(error, "__notes__", ()):
                        first.add_note(note)
        if first is not None:
            raise first

    # 独立任务只隔开调用方取消；调用方必须在关闭事件循环之前等待它。
    await wait_cleanup(asyncio.create_task(finish()))


@contextlib.asynccontextmanager
async def cleanup_on_exit(*steps: Callable[[], Awaitable[Any]]) -> AsyncIterator[None]:
    """成功、异常和取消都执行关闭；已有业务异常优先传播。"""
    try:
        yield
    except BaseException as original:
        try:
            await run_cleanup(*steps)
        except (Exception, asyncio.CancelledError) as error:
            detail = f"退出清理失败：{type(error).__name__} {error}"
            original.add_note(detail)
            for note in getattr(error, "__notes__", ()):
                original.add_note(note)
            _logger.warning("%s", detail)
        raise
    else:
        await run_cleanup(*steps)


class ProcessStartup:
    """在业务取得 Process 前持有启动任务；取消后的迟到结果由本对象清理。"""

    def __init__(
        self,
        owner: object,
        label: str,
        cleanup: Callable[[asyncio.subprocess.Process], Awaitable[str]],
    ) -> None:
        self.owner = owner
        self.label = f"{label}#{id(self):x}"
        self.cleanup = cleanup
        self.process: asyncio.subprocess.Process | None = None
        self.abandoned = False
        self.transferred = False
        self.failure = ""
        self.start_error = ""
        self._starting: asyncio.Task[asyncio.subprocess.Process] | None = None
        self._cleaning: asyncio.Task[str] | None = None
        self._ready: asyncio.Future[None] | None = None
        self._settle_deadline: float | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._shutting_down = False

    @property
    def needs_cleanup(self) -> bool:
        # 已交付对象由业务运行期负责；失败的真实进程继续保留，供按 owner 重试。
        return self in _startups and self.abandoned

    async def start(
        self, create: Callable[[], Awaitable[asyncio.subprocess.Process]],
    ) -> asyncio.subprocess.Process:
        if self.abandoned or self._starting is not None:
            raise StartupAborted(f"{self.label}: 启动已关闭或已经开始")

        async def spawn() -> asyncio.subprocess.Process:
            if self.abandoned:
                raise StartupAborted(f"{self.label}: 创建前已取消")
            # 获取结果后立即保存，不在资源落地与归属记录之间插入 await。
            self.process = await create()
            return self.process

        self._loop = asyncio.get_running_loop()
        _startups.add(self)
        self._ready = self._loop.create_future()
        self._starting = asyncio.create_task(spawn())

        def wake(task: asyncio.Task[asyncio.subprocess.Process]) -> None:
            if self._ready is not None and not self._ready.done():
                self._ready.set_result(None)

        self._starting.add_done_callback(wake)
        try:
            # close 也能唤醒等待方；底层启动仍由独立任务继续完成。
            await asyncio.shield(self._ready)
            if self.abandoned:
                await self.abort()
                raise StartupAborted(f"{self.label}: 启动期间已关闭")
            process = self._starting.result()
        except asyncio.CancelledError as cancellation:
            try:
                await self.abort()
            except asyncio.CancelledError:
                pass  # abort 已完成受保护等待；继续传播最早的调用方取消。
            if self.failure:
                cancellation.add_note(self.failure)
            raise cancellation
        except Exception:
            if not self.abandoned:
                _startups.discard(self)
            raise
        self.transferred = True
        _startups.discard(self)
        return process

    def abandon(self, *, retry: bool = False) -> None:
        """同步标记放弃，先阻止交付，再创建唯一的后台接管任务。"""
        if self.transferred:
            return
        self.abandoned = True
        if self._starting is None:
            return
        if self._settle_deadline is None:
            # 同一次放弃启动只建立一次截止时间，外层 close／重试也不续期。
            self._settle_deadline = asyncio.get_running_loop().time() + START_SETTLE_TIMEOUT
        if retry and self._cleaning is not None and self._cleaning.done() and self.needs_cleanup:
            self._cleaning = None
        if self._cleaning is None:
            _startups.add(self)
            self._cleaning = asyncio.create_task(self._settle_and_cleanup())
        if self._ready is not None and not self._ready.done():
            self._ready.set_result(None)

    async def abort(self, *, retry: bool = False) -> str:
        """启动收敛最多等五秒；超时保留后台任务，得到进程后沿用主体清理上限。"""
        self.abandon(retry=retry)
        if self._starting is None or self._cleaning is None:
            return ""
        assert self._settle_deadline is not None
        deadline = self._settle_deadline
        cancellation = None
        while not self._starting.done():
            remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            try:
                done, _ = await asyncio.wait((self._starting,), timeout=remaining)
            except asyncio.CancelledError as error:
                if cancellation is None:
                    cancellation = error
                continue  # 重复取消不重置截止时间，也不取消底层启动。
            if not done and not self._starting.done():
                action = "转入最终关闭" if self._shutting_down else "后台继续接管"
                failure = f"{self.label}: 启动在 {START_SETTLE_TIMEOUT:g} 秒内未收敛，{action}，清理尚未完成"
                if self.failure != failure:
                    _logger.warning("%s", failure)
                self.failure = failure
                if cancellation is not None:
                    raise cancellation
                return failure
        try:
            result = await wait_cleanup(self._cleaning)
        except asyncio.CancelledError as error:
            cancellation = cancellation or error
            result = self.failure
        if cancellation is not None:
            raise cancellation
        return result

    async def _settle_and_cleanup(self) -> str:
        assert self._starting is not None
        try:
            try:
                await wait_cleanup(self._starting)
            except asyncio.CancelledError:
                # 接管任务自身取消不等于启动取消，必须检查真实启动结果。
                if not self._starting.done():
                    raise
            process = self._starting.result()
        except StartupAborted:
            self.failure = ""
            _startups.discard(self)
            return ""
        except asyncio.CancelledError:
            state = "底层启动任务已取消" if self._starting.cancelled() else "启动结果尚未取得"
            self.failure = f"{self.label}: {state}，未取得进程对象，无法确认清理"
        except Exception as error:
            # 启动最终失败仍要取走异常；没有公开 Process 时只能保留底层清理边界。
            self.start_error = f"{self.label}: 启动失败，未取得进程对象：{type(error).__name__} {error}"
            self.failure = ""
            _startups.discard(self)
            _logger.warning("%s", self.start_error)
            return ""
        else:
            try:
                self.failure = await self.cleanup(process)
                if not self.failure and process.returncode is None:
                    self.failure = "清理返回后主进程仍在运行"
            except asyncio.CancelledError:
                self.failure = "后台启动清理被取消，无法确认资源回收"
            except Exception as error:
                self.failure = f"启动清理失败：{type(error).__name__} {error}"
            if not self.failure:
                _startups.discard(self)
                return ""
        _logger.warning("进程启动接管 %s 清理未完成：%s", self.label, self.failure)
        return self.failure


async def retry_startups(owner: object) -> str:
    """只重试同一业务 owner 已放弃的启动，不触碰其他调用和正常执行。"""
    loop = asyncio.get_running_loop()
    records = [record for record in _startups if record.owner is owner and record.abandoned and record._loop is loop]
    if not records:
        return ""
    group = asyncio.gather(*(record.abort(retry=True) for record in records), return_exceptions=True)
    results = await wait_cleanup(group)
    return "；".join(str(result) or type(result).__name__ for result in results if result)


async def shutdown_startups(owner: object) -> str:
    """关闭同一 owner、本事件循环尚未交付的启动；不再只依赖后台接管。"""
    loop = asyncio.get_running_loop()
    records = [record for record in _startups if record.owner is owner and record._loop is loop]
    # 在第一次 await 前全部标记放弃，迟到结果不得再交付给业务。
    for record in records:
        record._shutting_down = True
        record.abandon(retry=True)

    async def finish(record: ProcessStartup) -> str:
        await record.abort()
        starting = record._starting
        if starting is not None and not starting.done():
            # 原五秒期限不续期；最终关闭额外给底层取消收尾两秒。
            starting.cancel("所属资源正在关闭")
            done, _ = await asyncio.wait((starting,), timeout=START_CANCEL_TIMEOUT)
            if not done:
                record.failure = f"{record.label}: 关闭时底层启动取消在 {START_CANCEL_TIMEOUT:g} 秒内未收敛，资源回收无法确认"
                _logger.warning("%s", record.failure)
                return record.failure
        # 启动已收敛后等待迟到清理；已有清理失败允许最后重试一次。
        return await record.abort(retry=True)

    results = await wait_cleanup(asyncio.gather(*(finish(record) for record in records), return_exceptions=True))
    failure = "；".join(str(result) or type(result).__name__ for result in results if result)
    if failure:
        _logger.warning("关闭时进程启动清理未完成：%s", failure)
    return failure


def build_env(
    source: Mapping[str, str],
    *,
    secret_env: Collection[str] = (),
    keep: Collection[str] = (),
    secret_pattern: re.Pattern[str] | None = None,
    case_sensitive: bool = True,
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """返回环境副本；策略由调用方显式提供，不读取宿主环境。"""
    # 输入只读；比较用的名称可以规范化，输出仍保留原始名称和值。
    def normalize(name: str) -> str:
        return name if case_sensitive else name.upper()

    blocked = {normalize(name) for name in secret_env}
    kept = {normalize(name) for name in keep}
    env: dict[str, str] = {}
    for name, value in source.items():
        key = normalize(name)
        # 保留 Shell 原有 keep 优先级；其他主体不传 keep，就没有此例外。
        if key in kept:
            env[name] = value
            continue
        if key in blocked:
            continue
        # 正则只按调用方要求启用，不自动扩展 Hook 或 MCP 的拒绝范围。
        if secret_pattern is not None and secret_pattern.search(name):
            continue
        env[name] = value

    # 覆盖发生在过滤之后：Hook 写兼容字段，MCP 合并显式服务器环境。
    # 不自动重滤 overrides，保留现有显式覆盖契约；原 source 始终不变。
    if overrides is not None:
        env.update(overrides)
    return env


async def start_exec(
    *argv: str,
    env: Mapping[str, str],
    startup: ProcessStartup | None = None,
    **options: Any,
) -> asyncio.subprocess.Process:
    """按独立参数启动进程，返回原始 asyncio 进程对象。"""
    # 必须显式传入环境；cwd、stdio、limit 等现有参数原样向下传递。
    # 三个调用方都使用独立会话；调用方不再重复传 start_new_session。
    def create() -> Awaitable[asyncio.subprocess.Process]:
        return asyncio.create_subprocess_exec(
            *argv, env=env, start_new_session=True, **options,
        )
    # 可选参数兼容独立调用；三个业务主体显式传入启动记录。
    return await startup.start(create) if startup is not None else await create()


async def start_shell(
    command: str,
    *,
    env: Mapping[str, str],
    startup: ProcessStartup | None = None,
    **options: Any,
) -> asyncio.subprocess.Process:
    """通过系统默认 Shell 启动 Hook，返回原始进程对象。"""
    # 保留原始命令字符串，既不拆词，也不改成 Bash 或拼装另一层命令。
    def create() -> Awaitable[asyncio.subprocess.Process]:
        return asyncio.create_subprocess_shell(
            command, env=env, start_new_session=True, **options,
        )
    return await startup.start(create) if startup is not None else await create()


async def taskkill_tree(
    process: asyncio.subprocess.Process,
    *,
    threaded: bool = False,
    exited_message: str = "主进程已退出，无法通过 taskkill 确认后代进程已退出",
) -> str:
    """调用 Windows 树终止工具，返回非空诊断；调用方继续负责主进程兜底。"""
    # 只操作本次仍存活的进程；已退出时不向可能复用的旧 PID 再发命令。
    if process.returncode is not None:
        return exited_message

    failures: list[str] = []
    if threaded:
        # MCP 保留原线程后端、关闭 stdin 及 subprocess.run 自身的超时回收。
        try:
            result = await asyncio.to_thread(
                subprocess.run,
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5.0,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode != 0:
                failures.append(
                    f"taskkill 退出码为 {result.returncode}，无法确认后代进程已退出"
                )
        except (OSError, subprocess.TimeoutExpired) as error:
            failures.append(f"taskkill 未完成：{type(error).__name__} {error}")
        return "；".join(failures)

    # Shell／Hook 保留异步后端，不经过 Shell，也不改变原有启动参数。
    try:
        killer = await asyncio.create_subprocess_exec(
            "taskkill", "/PID", str(process.pid), "/T", "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError as error:
        return f"无法启动 taskkill：{error}"

    try:
        code = await asyncio.wait_for(killer.wait(), 5.0)
        if code != 0:
            failures.append(f"taskkill 退出码为 {code}，无法确认后代进程已退出")
    except (TimeoutError, OSError) as error:
        failures.append(f"taskkill 未完成：{type(error).__name__} {error}")
        # 清理工具本身也要尽力停止并有界回收；错误继续追加，不覆盖前因。
        with contextlib.suppress(OSError):
            killer.kill()
        try:
            await asyncio.wait_for(killer.wait(), 2.0)
        except (TimeoutError, OSError) as error:
            failures.append(f"taskkill 回收失败：{type(error).__name__} {error}")
    # 不在这里 kill／wait 业务主进程或读取管道，保留三个主体原来的收尾顺序。
    return "；".join(failures)


def kill_main(process: asyncio.subprocess.Process) -> str:
    """仅尽力终止仍存活的主进程；不等待，也不确认后代退出。"""
    # Hook 需要先排空管道再 wait，故终止与等待保持为两个独立步骤。
    if process.returncode is not None:
        return ""
    try:
        process.kill()
    except ProcessLookupError:
        pass
    except OSError as error:
        return f"停止主进程失败：{error}"
    return ""


async def wait_exit(process: asyncio.subprocess.Process) -> int:
    """只观察主进程退出状态；不把继承管道的 EOF 当作主进程退出条件。"""
    code = process.returncode
    while code is None:
        await asyncio.sleep(0.05)
        code = process.returncode
    return code


def close_output_pipes(process: asyncio.subprocess.Process) -> str:
    """排空失败后关闭本客户端的两条输出管道；不能据此确认后代已退出。"""
    failures: list[str] = []
    if any(reader is not None and not reader.at_eof() for reader in (process.stdout, process.stderr)):
        _closed_outputs[process] = "输出未完整结束，已尝试关闭本地管道，无法确认后代已退出"
    if process in _closed_outputs:
        failures.append(_closed_outputs[process])
    # asyncio.Process 没有公开的输出关闭方法；将 CPython transport 依赖集中在此处。
    transport = getattr(process, "_transport", None)
    if transport is None:
        failures.append("无法取得输出管道 transport，无法确认本地句柄关闭")
        return "；".join(failures)
    for fd in (1, 2):
        try:
            pipe = transport.get_pipe_transport(fd)
            if pipe is not None:
                pipe.close()
        except (AttributeError, OSError, RuntimeError) as error:
            failures.append(f"关闭输出管道 {fd} 失败：{type(error).__name__} {error}")
    return "；".join(failures)


async def wait_main(process: asyncio.subprocess.Process, timeout: float) -> str:
    """有界等待主进程，返回原有诊断；取消与其他异常继续传播。"""
    # 不隐含 kill、管道读取或重试，由调用方决定此步骤出现的位置。
    try:
        await asyncio.wait_for(wait_exit(process), timeout)
    except (TimeoutError, OSError) as error:
        return f"主进程回收失败：{type(error).__name__} {error}"
    return ""


def signal_group(
    process: asyncio.subprocess.Process,
    sig: int,
    *,
    ignore_permission_error: bool = False,
) -> None:
    """向 POSIX 进程组发信号；只按调用方原有约定忽略异常。"""
    # 不检查主进程 returncode：组长退出后，原进程组仍可能有后代。
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass
    except PermissionError:
        # 只有 Hook 沿用此例外；Shell／MCP 继续记录权限错误。
        if not ignore_permission_error:
            raise


async def stop_posix_group(
    process: asyncio.subprocess.Process,
    *,
    term_timeout: float,
    kill_timeout: float,
) -> str:
    """按 TERM → KILL 升级，保留各调用方的等待上限与诊断顺序。"""
    failures: list[str] = []

    async def wait_group() -> None:
        while True:
            try:
                # 组长已退出仍要检查原进程组；只等主进程会过早跳过 KILL。
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                await wait_exit(process)
                return
            await asyncio.sleep(0.05)

    for sig, timeout in (
        (signal.SIGTERM, term_timeout),
        (signal.SIGKILL, kill_timeout),
    ):
        try:
            signal_group(process, sig)
        except OSError as error:
            failures.append(f"停止进程组失败：{error}")
        try:
            await asyncio.wait_for(wait_group(), timeout)
        except TimeoutError:
            continue
        except OSError as error:
            failures.append(f"进程组退出确认失败：{error}")
            continue
        return "；".join(failures)
    else:
        failures.append("SIGTERM 和 SIGKILL 后仍无法确认主进程及进程组均已退出")
    return "；".join(failures)


class OutputLimitExceeded(RuntimeError):
    """进程输出超过采集字节限额；调用方必须清理并按失败处理。"""


class OutputDrainTimeout(RuntimeError):
    """主进程已退出，继承输出管道仍未结束；不能将部分输出视为完整成功。"""


def check_output_limit(size: int, *, limit: int) -> None:
    """检查追加后的原始字节总量；单缓冲和多管道共用相同超限错误。"""
    if size > limit:
        raise OutputLimitExceeded(
            f"进程输出超过采集上限（{limit} 字节），本次输出不完整"
        )


def append_output(buffer: bytearray, chunk: bytes, *, limit: int) -> None:
    """在追加原始输出前检查限额；超限不把当前块写入缓冲区。"""
    # Shell 继续按自身缓冲计数，检查位置和异常语义保持。
    check_output_limit(len(buffer) + len(chunk), limit=limit)
    buffer.extend(chunk)


async def communicate_bounded(
    process: asyncio.subprocess.Process,
    data: bytes | None,
    *,
    limit: int,
) -> tuple[bytes, bytes]:
    """并行写入 stdin、读取两路输出；stdout/stderr 共享本次字节额度。"""
    stdout, stderr = bytearray(), bytearray()
    used = 0

    async def feed() -> None:
        if process.stdin is None:
            return
        try:
            if data is not None:
                process.stdin.write(data)
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            # 与 asyncio.communicate 一样，忽略子进程提前关闭输入。
            pass
        finally:
            # 正常写完或取消都关闭输入；管道和主进程仍由调用方负责收尾。
            process.stdin.close()

    async def read(reader: asyncio.StreamReader | None, buffer: bytearray) -> None:
        nonlocal used
        if reader is None:
            return
        while chunk := await reader.read(65536):
            next_size = used + len(chunk)
            check_output_limit(next_size, limit=limit)
            # 检查、追加与计数之间没有 await，两路读取不会并发占用同一份额度。
            buffer.extend(chunk)
            used = next_size

    jobs = [
        asyncio.create_task(feed()),
        asyncio.create_task(read(process.stdout, stdout)),
        asyncio.create_task(read(process.stderr, stderr)),
    ]
    collected = asyncio.gather(*jobs)
    exited = asyncio.create_task(wait_exit(process))
    try:
        done, _ = await asyncio.wait((collected, exited), return_when=asyncio.FIRST_COMPLETED)
        if collected in done:
            await collected  # 读取错误／超限立即传播；EOF 后仍等待主进程。
        await exited
        try:
            # 主进程结束后只给一秒输出宽限，不能等到整个 Hook 注册超时。
            await asyncio.wait_for(asyncio.shield(collected), 1.0)
        except TimeoutError as error:
            raise OutputDrainTimeout("主进程已退出，但输出管道在 1 秒内未关闭，输出不完整") from error
        return bytes(stdout), bytes(stderr)
    finally:
        # 一路出错或采集取消后，必须停止并取走全部任务结果，才能重新排空管道。
        for job in jobs:
            if not job.done():
                job.cancel()
        if not exited.done():
            exited.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await asyncio.gather(collected, exited, return_exceptions=True)


async def drain_output(process: asyncio.subprocess.Process) -> None:
    """只丢弃排空 stdout/stderr，不保存正文；由调用方设置排空截止时间。"""
    if process.stdin is not None:
        process.stdin.close()

    async def discard(reader: asyncio.StreamReader) -> None:
        while await reader.read(65536):
            pass  # 每次只持有一个读取块，不重新积累已经放弃的输出。

    jobs = [
        asyncio.create_task(discard(reader))
        for reader in (process.stdout, process.stderr)
        if reader is not None
    ]
    try:
        await asyncio.gather(*jobs)
    finally:
        # 排空超时或一路失败时也不遗留另一条管道读取任务。
        for job in jobs:
            if not job.done():
                job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
