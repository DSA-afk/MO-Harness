"""MCP 客户端：``.mcp.json`` 中的服务器变为 ``mcp__server__tool`` 工具。

两种传输方式：stdio（换行分隔的 JSON-RPC 到子进程）和可流式 HTTP
（POST，以 JSON 或服务器发送事件流响应）。

服务器进程在首次工具调用时启动，而非会话开始时。模型预先需要的工具列表
来自缓存文件，以服务器配置和所运行脚本的修改时间为键，因此会话打开时
无需启动六个进程。``refresh`` 重新列出。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from mo_harness.config import config_dir, workspace_root
from mo_harness.security import processes
from mo_harness.security.offline import offline_command
from mo_harness.tools.base import Tool, ToolContext, ToolResult

# 协议版本、客户端标识与超时保持冻结原版的值。
PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "agentforge-harness", "version": "0.1.0"}
DEFAULT_TIMEOUT = 120.0
START_TIMEOUT = 60.0
STDIO_LINE_LIMIT = 64 * 1024 * 1024  # 单条 JSON-RPC 消息可能携带 base64 图像。
STDIO_STDERR_LIMIT = 8 * 1024 * 1024  # 每条连接的 stderr 原始字节总额。
STDIO_LOG_LIMIT = 8 * 1024 * 1024  # 单个日志文件的追加边界，旧内容不截断。
_logger = logging.getLogger(__name__)

# Session 后续会将框架使用的模型密钥名称加入此集合。
HARNESS_SECRET_ENV: set[str] = {"TYPESAFE_API_KEY"}

def server_env(configured: dict[str, str]) -> dict[str, str]:
    # 服务器专用变量可显式传递；模型凭证名即使写入 MCP 配置也不能进入工具进程。
    normalized = (lambda key: key.upper()) if os.name == "nt" else (lambda key: key)
    blocked = {normalized(key) for key in HARNESS_SECRET_ENV}
    return processes.build_env(
        os.environ,
        secret_env=HARNESS_SECRET_ENV,
        case_sensitive=os.name != "nt",
        overrides={key: value for key, value in configured.items() if normalized(key) not in blocked},
    )


class McpError(Exception):
    """无法连接服务器，或服务器返回 JSON-RPC 错误。"""


@dataclass
class ServerConfig:
    name: str
    transport: str  # stdio | http
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    timeout: float = DEFAULT_TIMEOUT
    cwd: Path | None = None
    offline: bool = False
    operation_queries: dict[str, str] = field(default_factory=dict)

    def fingerprint(self) -> str:
        """生成配置及相关脚本修改时间的指纹。"""
        stamps = []
        for arg in [self.command, *self.args]:
            path = Path(arg)
            # 只记录已存在的绝对文件路径，保留纳秒级修改时间。
            if path.is_absolute() and path.is_file():
                stamps.append(f"{arg}:{path.stat().st_mtime_ns}")
        # 沿用原版指纹字段：env 只包含键名，headers、timeout 和 cwd 不参与。
        raw = json.dumps(
            [self.transport, self.command, self.args, sorted(self.env), self.url, stamps]
        )
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


def default_mcp_files(cwd: Path) -> list[Path]:
    # 项目配置优先，其次为工作区配置和用户配置目录中的 mcp.json。
    return [cwd / ".mcp.json", workspace_root() / ".mcp.json", config_dir() / "mcp.json"]


def load_server_configs(paths: list[Path]) -> dict[str, ServerConfig]:
    """读取 Claude Code 格式的 mcpServers，同名服务器采用首个文件中的定义。"""
    configs: dict[str, ServerConfig] = {}
    for path in paths:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            # 转换文件读取和 JSON 解析错误，保留原异常与路径。
            raise McpError(f"{path}: {exc}") from exc
        for name, entry in (data.get("mcpServers") or {}).items():
            if name in configs or not isinstance(entry, dict):
                continue
            # 配置中的毫秒转换为秒；缺省和零值使用默认超时。
            timeout_ms = entry.get("timeout")
            timeout = float(timeout_ms) / 1000 if timeout_ms else DEFAULT_TIMEOUT
            # 同时提供 url 和 command 时，按原版优先选择 HTTP。
            if entry.get("url"):
                queries = {}
                # 只有本机用户配置能声明服务端幂等协议，项目配置和 tools/list 注解都没有此权限。
                trusted = (config_dir() / "mcp.json").absolute()
                if path.absolute() == trusted and not path.is_symlink():
                    queries = entry.get("operationQueries", {})
                    if (not isinstance(queries, dict)
                            or any(not isinstance(n, str) or not n.strip() for n in (*queries, *queries.values()))
                            or set(queries).intersection(queries.values())):
                        raise McpError("operationQueries 必须从写工具名映射到只读查单工具名，两者不能重叠")
                configs[name] = ServerConfig(
                    name,
                    "http",
                    url=str(entry["url"]),
                    headers={str(k): str(v) for k, v in (entry.get("headers") or {}).items()},
                    timeout=timeout,
                    operation_queries=queries,
                )
            elif entry.get("command"):
                # 此处只保存启动信息；进程启动交给后续连接层。
                configs[name] = ServerConfig(
                    name,
                    "stdio",
                    command=str(entry["command"]),
                    args=[str(a) for a in entry.get("args") or []],
                    env={str(k): str(v) for k, v in (entry.get("env") or {}).items()},
                    timeout=timeout,
                    cwd=path.parent,
                )
    return configs



class StdioConnection:
    def __init__(self, config: ServerConfig, stderr_log: Path | None = None) -> None:
        self.config = config
        self.stderr_log = stderr_log
        self._process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task[None] | None = None
        self._stderr_reader: asyncio.Task[None] | None = None
        # 请求 ID 对应一个等待结果的 Future，由后台读取任务填入响应。
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = 0
        self._stderr_file: Any = None
        self._failure = ""
        self._cleanup_failure = ""
        self._startup: processes.ProcessStartup | None = None
        self._starting = False
        # 多个关闭调用共享同一清理任务，调用方取消不能中断资源回收。
        self._close_task: asyncio.Task[str] | None = None

    async def start(self) -> None:
        if self._starting or (self._startup is not None and self._startup.needs_cleanup):
            raise McpError(f"{self.config.name}: 启动或启动清理尚未完成")
        if self._close_task is not None and not self._close_task.done():
            raise McpError(f"{self.config.name}: 连接正在关闭")
        if self._process is not None:
            raise McpError(f"{self.config.name}: 连接仍持有进程，请先完成关闭")
        self._close_task = None
        self._failure = ""
        self._cleanup_failure = ""
        self._starting = True
        self._startup = processes.ProcessStartup(self, f"MCP {self.config.name}", self._cleanup_startup)
        try:
            if self.stderr_log is not None:
                self.stderr_log.parent.mkdir(parents=True, exist_ok=True)
                # 无缓冲写入使同一事件循环内的其他连接能看到最新文件大小。
                self._stderr_file = self.stderr_log.open("ab", buffering=0)
            argv = [self.config.command, *self.config.args]
            if self.config.offline:
                argv = offline_command(*argv)
            self._process = await processes.start_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                # 即使不保存日志，也必须读取并限制服务器的 stderr 输出。
                stderr=asyncio.subprocess.PIPE,
                env={} if self.config.offline else server_env(self.config.env),
                cwd=self.config.cwd,
                limit=STDIO_LINE_LIMIT,
                startup=self._startup,
            )
        except (OSError, asyncio.CancelledError, processes.StartupAborted) as exc:
            # 尚未接管读取任务时，启动失败也不能遗留已打开的日志句柄。
            if self._stderr_file is not None:
                try:
                    self._stderr_file.close()
                except OSError as error:
                    _logger.warning("MCP %s 启动后的日志关闭失败：%s", self.config.name, error)
                self._stderr_file = None
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, processes.StartupAborted):
                raise McpError(str(exc)) from exc
            raise McpError(f"无法启动 {self.config.command}: {exc}") from exc
        finally:
            self._starting = False
        # 持续读取由独立协程负责，发送请求的方法等待各自的 Future。
        self._reader = asyncio.create_task(self._read_loop())
        self._stderr_reader = asyncio.create_task(self._read_stderr())

    def _fail_pending(self, reason: str) -> None:
        # 先唤醒全部请求再清空索引；request 的 finally 负责取走异常。
        for future in self._pending.values():
            if not future.done():
                future.set_exception(McpError(f"{self.config.name}: {reason}"))
        self._pending.clear()

    def _fail_connection(self, reason: str) -> None:
        # 首个错误为根因；后续 EOF／关闭错误不能覆盖它。
        if not self._failure:
            self._failure = reason
        self._fail_pending(self._failure)
        if self._close_task is None:
            _logger.warning("MCP %s 连接失败：%s", self.config.name, self._failure)
            # reader 只发起清理而不等待，避免 _close 回收 reader 时互相等待。
            self._close_task = asyncio.create_task(self._close())

    async def _read_loop(self) -> None:
        assert self._process and self._process.stdout
        try:
            while True:
                try:
                    line = await self._process.stdout.readline()
                except ValueError:
                    # readline 将 StreamReader 的行超限转换为 ValueError；不解析残片。
                    self._fail_connection(f"stdout 单条消息超过 {STDIO_LINE_LIMIT} 字节上限")
                    return
                if not line:
                    self._fail_connection("stdout 已关闭，无法继续接收响应")
                    return
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue  # 仍跳过限额内的非 JSON 横幅，不截断协议正文。
                if not isinstance(message, dict):
                    continue
                if "method" in message and "id" in message:
                    # 对端不读取 stdin 时，后台回复也必须有截止时间。
                    await asyncio.wait_for(self._answer_server_request(message), 1.0)
                elif "id" in message:
                    future = self._pending.pop(message["id"], None)
                    if future and not future.done():
                        future.set_result(message)
        except asyncio.CancelledError:
            raise  # 正常关闭由 _close 接管管道和 Future，不转成读取错误。
        except Exception as error:
            self._fail_connection(f"stdout 读取／处理失败：{type(error).__name__} {error}")

    async def _read_stderr(self) -> None:
        assert self._process and self._process.stderr
        used = 0
        log_full = False
        try:
            while chunk := await self._process.stderr.read(65536):
                # 按连接累计原始字节，不将长期服务的 stdout 累加到同一额度。
                next_size = used + len(chunk)
                processes.check_output_limit(next_size, limit=STDIO_STDERR_LIMIT)
                used = next_size
                if self._stderr_file is not None:
                    # 检查、写入之间不 await；文件已满时仍继续读管道并计量。
                    remaining = max(0, STDIO_LOG_LIMIT - os.fstat(self._stderr_file.fileno()).st_size)
                    if remaining:
                        self._stderr_file.write(chunk[:remaining])
                    if len(chunk) > remaining and not log_full:
                        log_full = True
                        _logger.warning("MCP %s 日志已达 %s 字节上限，后续日志不再保存", self.config.name, STDIO_LOG_LIMIT)
        except asyncio.CancelledError:
            raise
        except processes.OutputLimitExceeded:
            self._fail_connection(f"stderr 累计输出超过 {STDIO_STDERR_LIMIT} 字节上限")
        except Exception as error:
            self._fail_connection(f"stderr 读取／日志写入失败：{type(error).__name__} {error}")

    async def _answer_server_request(self, message: dict[str, Any]) -> None:
        if message["method"] == "ping":
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"], "result": {}}
        else:
            # 发给外部服务器的协议响应保持冻结字段、错误码和文本。
            reply = {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {"code": -32601, "message": "not supported by this client"},
            }
        await self._write(reply)

    async def _write(self, message: dict[str, Any]) -> None:
        if self._failure:
            raise McpError(f"{self.config.name}: {self._failure}")
        if self._close_task is not None or not self._process or not self._process.stdin or self._process.returncode is not None:
            raise McpError(f"{self.config.name}: 服务器进程未运行")
        # 一条 JSON-RPC 消息对应一行；保留中文 JSON 与换行字节。
        self._process.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
        try:
            await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            if self._failure:
                raise McpError(f"{self.config.name}: {self._failure}") from exc
            raise McpError(f"{self.config.name}: 服务器已关闭输入") from exc

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        # 登记后将写入和响应纳入同一截止时间；写入异常也必须清理 Future。
        async def exchange() -> dict[str, Any]:
            await self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            return await future

        try:
            message = await asyncio.wait_for(exchange(), timeout)
        except (TimeoutError, asyncio.CancelledError) as exc:
            self._pending.pop(request_id, None)
            future.cancel()
            cancellation = exc if isinstance(exc, asyncio.CancelledError) else None
            if method != "initialize":
                # 取消只针对本 requestId；initialize 按协议不能发送取消通知。
                reason = "timeout" if isinstance(exc, TimeoutError) else "cancelled by the user"
                notifying = asyncio.create_task(self._cancel_request(request_id, reason))
                while True:
                    try:
                        await asyncio.shield(notifying)
                        break
                    except asyncio.CancelledError as repeated:
                        if notifying.cancelled():
                            raise
                        if cancellation is None:
                            cancellation = repeated
            if cancellation is not None:
                raise cancellation
            raise McpError(
                f"{self.config.name}: 等待 {method} 的响应超过 {timeout:.0f} 秒"
            ) from exc
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                # 写入失败时，reader 可能已经结束并给 Future 设置了异常。
                future.exception()
        return unwrap(self.config.name, message)

    async def _cancel_request(self, request_id: int, reason: str) -> None:
        # 通知只是尽力发送，不能把原请求取消变成另一个无界等待。
        try:
            await asyncio.wait_for(self.notify(
                "notifications/cancelled", {"requestId": request_id, "reason": reason}
            ), 1.0)
        except (McpError, OSError, TimeoutError, asyncio.CancelledError) as error:
            _logger.warning("MCP %s 取消通知未完成：%s %s", self.config.name, type(error).__name__, error)

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        # 通知没有请求 ID，也不登记 Future；空参数字典按原版省略。
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            message["params"] = params
        await self._write(message)

    @property
    def alive(self) -> bool:
        return self._close_task is None and self._process is not None and self._process.returncode is None

    async def close(self) -> None:
        # 同步标记早于任何 await，阻止已经被关闭的启动继续交付进程。
        if self._startup is not None:
            self._startup.abandon()
        # 失败时保留原进程对象；即使组长已退出，下次 close 仍可重试并报告。
        if self._close_task is not None and self._close_task.done() and (
            self._process is not None
            # 后台可能已经完成迟到清理；重新收尾以刷新上次“尚未收敛”的诊断。
            or (self._startup is not None and self._startup.abandoned)
        ):
            self._close_task = None
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close())
        closing = self._close_task
        cancellation = None
        while True:
            try:
                failure = await asyncio.shield(closing)
                break
            except asyncio.CancelledError as repeated:
                if closing.cancelled():
                    raise
                if cancellation is None:
                    cancellation = repeated
        if cancellation is not None:
            raise cancellation
        if failure:
            raise McpError(f"{self.config.name}: 进程清理未完成：{failure}")

    async def _close(self) -> str:
        failures: list[str] = []
        process = self._process
        draining: asyncio.Task[None] | None = None
        tree_attempted = False

        async def stop_tree() -> None:
            nonlocal tree_attempted
            assert process is not None
            tree_attempted = True
            failure = await self._stop_process_tree(process)
            if failure:
                failures.append(failure)

        try:
            if self._startup is not None and self._startup.needs_cleanup:
                # 连接关闭是最终资源边界，不能只返回“后台继续接管”。
                failure = await processes.shutdown_startups(self)
                if failure:
                    failures.append(failure)
            # 先交还两条管道的读取权，再启动只丢弃正文的排空任务。
            # 出错 reader 从不 await 此清理任务，因此不会形成循环等待。
            readers = [task for task in (self._reader, self._stderr_reader) if task is not None]
            for task in readers:
                if not task.done():
                    task.cancel()
            for task in readers:
                try:
                    await asyncio.wait_for(task, 1.0)
                except asyncio.CancelledError:
                    pass
                except Exception as error:
                    failures.append(f"读取任务回收失败：{type(error).__name__} {error}")
            self._reader = None
            self._stderr_reader = None
            if process is not None:
                draining = asyncio.create_task(processes.drain_output(process))
                if process.returncode is not None and self._cleanup_failure:
                    # 重试不能因组长已退出就跳过仍未确认的进程组。
                    await stop_tree()
            if process and process.returncode is None:
                # 正常关闭保留三秒 EOF 宽限；已失败的传输直接清理进程树。
                try:
                    if process.stdin:
                        process.stdin.close()
                    if self._failure:
                        await stop_tree()
                    else:
                        await asyncio.wait_for(processes.wait_exit(process), 3)
                except TimeoutError:
                    await stop_tree()
                except OSError as error:
                    failures.append(f"等待正常退出失败：{error}")
                    await stop_tree()
        except Exception as error:
            # 收尾中的错误形成诊断，不能跳过后续 reader、Future 和文件回收。
            failures.append(f"进程收尾失败：{type(error).__name__} {error}")
        finally:
            if draining is not None:
                try:
                    # 主进程退出后后代仍可能持有管道，排空最多再等两秒。
                    await asyncio.wait_for(asyncio.shield(draining), 2.0)
                except Exception as error:
                    failures.append(f"输出管道排空失败：{type(error).__name__} {error}")
                    try:
                        if process is not None and not tree_attempted:
                            # 管道仍被持有时，组长退出不代表进程组已经结束。
                            await stop_tree()
                            if not draining.done():
                                await asyncio.wait_for(asyncio.shield(draining), 2.0)
                    except Exception as cleanup_error:
                        failures.append(f"后代输出收尾失败：{type(cleanup_error).__name__} {cleanup_error}")
                    finally:
                        if not draining.done():
                            draining.cancel()
                        await asyncio.gather(draining, return_exceptions=True)
            if process is not None:
                failure = processes.close_output_pipes(process)
                if failure:
                    failures.append(failure)
            # 原传输错误优先，关闭说明不能覆盖超限或读取失败的根因。
            self._fail_pending(self._failure or "连接已关闭")
            if self._stderr_file:
                try:
                    self._stderr_file.close()
                except OSError as error:
                    failures.append(f"日志关闭失败：{error}")
                self._stderr_file = None
            if process is None or (process.returncode is not None and not failures):
                self._process = None
        failure = "；".join(failures)
        self._cleanup_failure = failure
        if failure:
            _logger.warning("MCP %s 进程清理未完成：%s", self.config.name, failure)
        return failure

    async def _cleanup_startup(self, process: asyncio.subprocess.Process) -> str:
        """迟到进程独立收尾，不复用已经结束的连接关闭任务，也不启动协议 reader。"""
        failures: list[str] = []
        draining = asyncio.create_task(processes.drain_output(process))
        try:
            failure = await self._stop_process_tree(process)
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

    async def _stop_process_tree(self, process: asyncio.subprocess.Process) -> str:
        failures: list[str] = []
        if os.name == "nt":
            # 共用树终止工具，保留 MCP 的线程后端；失败诊断继续交给关闭流程。
            failure = await processes.taskkill_tree(process, threaded=True)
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

        # MCP 保留 TERM 等待 3 秒、KILL 再等待 2 秒。
        return await processes.stop_posix_group(
            process, term_timeout=3.0, kill_timeout=2.0,
        )


class HttpConnection:
    def __init__(
        self,
        config: ServerConfig,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.config = config
        # 复用 HTTP 客户端；配置头作为默认头，transport 保留原版注入接口。
        endpoint = httpx.URL(config.url)
        if endpoint.scheme not in {"http", "https"} or not endpoint.host or endpoint.userinfo or endpoint.fragment:
            raise McpError("远程 MCP 须使用显式 HTTP(S) 端点，认证信息应放在配置头中")
        self._client = httpx.AsyncClient(transport=transport, headers=config.headers,
                                        follow_redirects=False, trust_env=False)
        self._session_id = ""
        self._protocol = ""
        self._next_id = 0
        self.alive = False

    async def start(self) -> None:
        # 此处只更新连接状态，实际 HTTP 请求由 request/notify 发出。
        self.alive = True

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        # 使用服务器返回的会话 ID 和初始化结果中的协议版本。
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol:
            headers["MCP-Protocol-Version"] = self._protocol
        return headers

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        self._next_id += 1
        request_id = self._next_id
        body = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        name = self.config.name
        try:
            async with self._client.stream(
                "POST", self.config.url, json=body, headers=self._headers(), timeout=timeout
            ) as response:
                if response.is_redirect:
                    raise McpError(f"{name}: 拒绝远程 MCP 端点重定向")
                if response.status_code >= 400:
                    # 错误正文按原版解码，并只将前 300 个字符放入异常说明。
                    text = (await response.aread()).decode(errors="replace")[:300]
                    raise McpError(f"{name}: HTTP {response.status_code}，调用 {method}: {text}")
                if response.headers.get("mcp-session-id"):
                    self._session_id = response.headers["mcp-session-id"]
                # 依据响应类型，选择 SSE 事件解析或完整 JSON 解析。
                if "text/event-stream" in response.headers.get("content-type", ""):
                    message = await self._read_events(response, request_id)
                else:
                    message = json.loads(await response.aread())
        except httpx.TimeoutException as exc:
            raise McpError(f"{name}: 等待 {method} 的响应超过 {timeout:.0f} 秒") from exc
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            raise McpError(f"{name}: {type(exc).__name__}: {exc}") from exc

        # JSON-RPC 错误由共用函数处理；取消及其他异常保持原传播边界。
        if self.config.operation_queries and (
            not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
            or type(message.get("id")) is not int or message["id"] != request_id
        ):
            raise McpError("幂等 MCP 服务返回了未配对的响应")
        result = unwrap(name, message)
        if method == "initialize" and isinstance(result, dict):
            self._protocol = str(result.get("protocolVersion") or "")
        return result

    async def _read_events(self, response: httpx.Response, request_id: int) -> dict[str, Any]:
        data: list[str] = []
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
                continue
            if line.strip() or not data:
                continue
            # 空白行结束一个事件，多条 data 行用换行拼成 JSON 内容。
            payload, data = "\n".join(data), []
            try:
                message = json.loads(payload)
            except json.JSONDecodeError:
                continue
            # 只接受当前请求 ID 对应的响应，其他事件继续跳过。
            if isinstance(message, dict) and message.get("id") == request_id:
                return message
        # 保留原版边界：末尾没有空白行分隔的残留 data 不再解析。
        raise McpError(f"{self.config.name}: 事件流已结束，但未收到响应")

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            body["params"] = params
        try:
            # 通知只送到已配置端点；重定向和错误状态不能冒充初始化成功。
            response = await self._client.post(self.config.url, json=body, headers=self._headers(), timeout=30)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise McpError(f"{self.config.name}: {type(exc).__name__}: {exc}") from exc

    async def close(self) -> None:
        self.alive = False
        await self._client.aclose()

def unwrap(server: str, message: dict[str, Any]) -> Any:
    # 只要存在 error 字段就视为失败；第三方错误详情保留原文。
    if "error" in message:
        error = message["error"] or {}
        raise McpError(f"{server}: {error.get('message', '错误')} (错误码 {error.get('code')})")
    return message.get("result")


class McpServer:
    """单个服务器配置，首次使用时建立连接并完成初始化。"""

    def __init__(
        self,
        config: ServerConfig,
        log_dir: Path | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self.log_dir = log_dir
        self._http_transport = http_transport
        self._connection: StdioConnection | HttpConnection | None = None
        self._connecting: StdioConnection | HttpConnection | None = None
        self._generation = 0
        self._closing = 0
        # 锁保护连接检查和初始化，避免同时建立多个连接。
        self._lock = asyncio.Lock()
        self.server_info: dict[str, Any] = {}
        self.instructions = ""
        self.error = ""

    @property
    def running(self) -> bool:
        # 使用传输层的存活状态，不额外发送探测请求。
        return self._connection is not None and self._connection.alive

    async def _connect(self) -> StdioConnection | HttpConnection:
        generation = self._generation

        def check_generation() -> None:
            # 检查与发布之间无 await，关闭后的旧尝试不能重新发布为可用连接。
            if self._closing or generation != self._generation:
                raise McpError(f"{self.config.name}: 本次连接正在关闭或已经失效")

        async with self._lock:
            check_generation()
            # 上次尚未完成的启动清理必须先收尾，不能用新连接覆盖引用。
            if self._connecting is not None:
                await self._connecting.close()
                self._connecting = None
                check_generation()
            if self._connection is not None and self._connection.alive:
                return self._connection
            if self._connection is not None:
                await self._connection.close()
                check_generation()

            # 根据配置选择传输；stdio 的 stderr 日志按服务器名称区分。
            connection: StdioConnection | HttpConnection
            if self.config.transport == "http":
                connection = HttpConnection(self.config, self._http_transport)
            else:
                log = self.log_dir / f"mcp-{self.config.name}.log" if self.log_dir else None
                connection = StdioConnection(self.config, log)
            self._connecting = connection
            try:
                await connection.start()
                check_generation()
                result = await connection.request(
                    "initialize",
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": CLIENT_INFO,
                    },
                    START_TIMEOUT,
                )
                check_generation()
                # 初始化响应成功后发送通知，再保存这条已初始化的连接。
                await connection.notify("notifications/initialized")
                check_generation()
            except (McpError, asyncio.CancelledError) as exc:
                # 先保留握手根因；关闭失败另报，不能替换最初错误／取消。
                self.error = str(exc) or type(exc).__name__
                try:
                    await connection.close()
                except McpError as close_error:
                    self._connection = connection
                    _logger.warning("MCP %s 握手后的清理失败：%s", self.config.name, close_error)
                except asyncio.CancelledError:
                    self._connection = connection
                    if isinstance(exc, asyncio.CancelledError):
                        raise exc
                    raise
                else:
                    if self._connecting is connection:
                        self._connecting = None
                raise
            self.server_info = (result or {}).get("serverInfo") or {}
            self.instructions = str((result or {}).get("instructions") or "")
            self.error = ""
            self._connection = connection
            self._connecting = None
            return connection

    async def list_tools(self) -> list[dict[str, Any]]:
        connection = await self._connect()
        tools: list[dict[str, Any]] = []
        cursor = None
        # 每页使用启动超时；最多收集 50 页，达到上限后直接返回已有结果。
        for _ in range(50):
            params = {"cursor": cursor} if cursor else {}
            result = await connection.request("tools/list", params, START_TIMEOUT) or {}
            tools.extend(result.get("tools") or [])
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    async def call_tool(self, tool: str, arguments: dict[str, Any], *, operation=None) -> dict[str, Any]:
        connection = await self._connect()
        # 工具调用使用服务器配置的超时，参数字典保持原对象传递。
        params = {"name": tool, "arguments": arguments}
        if operation is not None:
            params["_meta"] = {"mo-harness/operation": operation}
        result = await connection.request("tools/call", params, self.config.timeout)
        return result or {}

    async def close(self) -> None:
        # 先失效化所有已排队／进行中的连接尝试，再快照包括启动连接的资源。
        self._generation += 1
        self._closing += 1
        connections = []
        for connection in (self._connecting, self._connection):
            if connection is not None and connection not in connections:
                connections.append(connection)
        try:
            results = await asyncio.gather(
                *(connection.close() for connection in connections), return_exceptions=True,
            )
            for connection, result in zip(connections, results):
                if not isinstance(result, BaseException):
                    if self._connecting is connection:
                        self._connecting = None
                    if self._connection is connection:
                        self._connection = None
            for result in results:
                if isinstance(result, BaseException):
                    raise result
        finally:
            self._closing -= 1



class McpManager:
    def __init__(
        self,
        configs: dict[str, ServerConfig],
        log_dir: Path | None = None,
        cache_dir: Path | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # 为每个配置创建管理对象；此时不建立服务器连接。
        self.servers = {
            name: McpServer(config, log_dir, http_transport) for name, config in configs.items()
        }
        self.cache_dir = cache_dir or config_dir() / "cache" / "mcp"
        self.listings: dict[str, list[dict[str, Any]]] = {}
        self.from_cache: set[str] = set()

    def _cache_file(self, name: str) -> Path:
        return self.cache_dir / f"{name}.json"

    def _read_cache(self, name: str) -> list[dict[str, Any]] | None:
        server = self.servers[name]
        try:
            data = json.loads(self._cache_file(name).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        # 指纹不同即不采用缓存；有效缓存也可以保存空工具列表。
        if data.get("fingerprint") != server.config.fingerprint():
            return None
        # 仅当服务器说明为空时，使用缓存中的说明。
        server.instructions = server.instructions or str(data.get("instructions") or "")
        return data.get("tools")

    def _write_cache(self, name: str, tools: list[dict[str, Any]]) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        server = self.servers[name]
        data = {
            "fingerprint": server.config.fingerprint(),
            "instructions": server.instructions,
            "tools": tools,
        }
        # 保留原版 JSON 参数；写入异常继续向外传播。
        self._cache_file(name).write_text(json.dumps(data), encoding="utf-8")

    async def _listing(self, name: str, refresh: bool) -> None:
        # refresh=True 时跳过缓存；空列表仍是一次有效缓存命中。
        cached = None if refresh else self._read_cache(name)
        if cached is not None:
            self.listings[name] = cached
            self.from_cache.add(name)
            return
        server = self.servers[name]
        try:
            tools = await server.list_tools()
        except McpError as exc:
            # 服务器查询失败时记录原因和空列表，保留原版其余状态。
            server.error = str(exc)
            self.listings[name] = []
            return
        self.listings[name] = tools
        self.from_cache.discard(name)
        self._write_cache(name, tools)

    async def discover(self, refresh: bool = False) -> dict[str, Tool]:
        """为已取得的列表创建工具对象，以 ``mcp__server__tool`` 为键。"""
        # 并发等待各服务器完成列表发现，然后统一创建工具适配对象。
        await asyncio.gather(*(self._listing(name, refresh) for name in self.servers))
        tools: dict[str, Tool] = {}
        for name, listing in self.listings.items():
            for entry in listing:
                tool = McpTool(self, name, entry)
                if tool.remote_name not in self.servers[name].config.operation_queries.values():
                    tools[tool.name] = tool
        return tools

    def status(self) -> list[str]:
        # 返回供终端展示的文字行，顺序保持服务器配置顺序。
        rows = []
        for name, server in self.servers.items():
            count = len(self.listings.get(name, []))
            if server.error:
                state = f"失败：{server.error}"
            elif server.running:
                state = "运行中"
            else:
                state = "尚未启动（首次调用时启动）"
            source = "，列表来自缓存" if name in self.from_cache else ""
            rows.append(
                f"  {name:<20} {server.config.transport:<5} {count:>3} 个工具  {state}{source}"
            )
        return rows

    async def close(self) -> None:
        # 一项关闭失败也要等其他服务器收尾，再传播第一项错误／取消。
        results = await asyncio.gather(
            *(server.close() for server in self.servers.values()), return_exceptions=True
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result



def tool_name(server: str, tool: str) -> str:
    # 统一工具名；保留远程服务器名和工具名，不额外改写。
    return f"mcp__{server}__{tool}"


class McpTool(Tool):
    def __init__(self, manager: McpManager, server: str, entry: dict[str, Any]) -> None:
        self.manager = manager
        self.server = server
        self.remote_name = str(entry.get("name") or "")
        self.name = tool_name(server, self.remote_name)  # type: ignore[misc]
        # 第三方描述保留原文，按原版截取前 4000 个字符。
        self.description = str(entry.get("description") or "")[:4000]  # type: ignore[misc]
        schema = entry.get("inputSchema")
        self.input_schema = (  # type: ignore[misc]
            schema if isinstance(schema, dict) else {"type": "object", "properties": {}}
        )
        # 将远程只读提示交给现有权限流程使用。
        annotations = entry.get("annotations") or {}
        self.recovery_query = manager.servers[server].config.operation_queries.get(self.remote_name)
        self.read_only = not self.recovery_query and bool(annotations.get("readOnlyHint"))  # type: ignore[misc]

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if self.recovery_query or self.remote_name in self.manager.servers[self.server].config.operation_queries.values():
            return ToolResult("此工具需要受管理调用身份；查单通过操作者入口发起", True)
        try:
            # 发送远程原始工具名；参数保持原对象传递。
            result = await self.manager.servers[self.server].call_tool(self.remote_name, tool_input)
        except McpError as exc:
            return ToolResult(str(exc), True)
        # 先渲染结果，再限制文本长度；渲染和落盘异常继续向外传播。
        return ToolResult(ctx.cap(render_result(result, ctx.scratch)), bool(result.get("isError")))


def render_result(result: dict[str, Any], scratch: Path) -> str:
    """将 MCP 内容块展开为文本；二进制块保存为文件并返回文件位置。"""
    parts: list[str] = []
    for block in result.get("content") or []:
        kind = block.get("type")
        if kind == "text":
            parts.append(str(block.get("text") or ""))
        elif kind in ("image", "audio"):
            parts.append(_save_binary(block, scratch))
        elif kind == "resource":
            resource = block.get("resource") or {}
            parts.append(str(resource.get("text") or f"[资源 {resource.get('uri', '')}]"))
        elif kind == "resource_link":
            parts.append(f"[资源链接 {block.get('uri', '')}]")
    # 没有追加内容块时，才使用结构化结果；保留非空判断与 JSON 参数。
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False, indent=2))
    return "\n".join(parts) if parts else "(空结果)"


def _save_binary(block: dict[str, Any], scratch: Path) -> str:
    mime = str(block.get("mimeType") or "application/octet-stream")
    try:
        # 沿用原版默认 base64 解码方式，ValueError 转成说明文字。
        raw = base64.b64decode(block.get("data") or "")
    except ValueError:
        return f"[{block.get('type')} {mime}: 无法解码的数据]"
    scratch.mkdir(parents=True, exist_ok=True)
    # 从 MIME 生成后缀，UUID 片段避免同名；保持原版截取规则。
    suffix = mime.rsplit("/", 1)[-1].split("+")[0][:8] or "bin"
    path = scratch / f"mcp-{uuid.uuid4().hex[:8]}.{suffix}"
    path.write_bytes(raw)
    return f"[{block.get('type')} {mime}，{len(raw):,} 字节，已保存至 {path}]"
