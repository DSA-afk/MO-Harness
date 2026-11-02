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
import contextlib
import hashlib
import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from mo_harness.config import config_dir, workspace_root
from mo_harness.tools.base import Tool, ToolContext, ToolResult

# 协议版本、客户端标识与超时保持冻结原版的值。
PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "agentforge-harness", "version": "0.1.0"}
DEFAULT_TIMEOUT = 120.0
START_TIMEOUT = 60.0
STDIO_LINE_LIMIT = 64 * 1024 * 1024  # 单条 JSON-RPC 消息可能携带 base64 图像。

# Session 后续会将框架使用的模型密钥名称加入此集合。
HARNESS_SECRET_ENV: set[str] = {"TYPESAFE_API_KEY"}

def server_env(configured: dict[str, str]) -> dict[str, str]:
    # 从继承环境中排除框架密钥；服务器显式配置最后合并，可提供同名变量。
    inherited = {k: v for k, v in os.environ.items() if k not in HARNESS_SECRET_ENV}
    return {**inherited, **configured}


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
                configs[name] = ServerConfig(
                    name,
                    "http",
                    url=str(entry["url"]),
                    headers={str(k): str(v) for k, v in (entry.get("headers") or {}).items()},
                    timeout=timeout,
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
        # 请求 ID 对应一个等待结果的 Future，由后台读取任务填入响应。
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = 0
        self._stderr_file: Any = None

    async def start(self) -> None:
        stderr: Any = asyncio.subprocess.DEVNULL
        if self.stderr_log is not None:
            # stderr 单独追加到日志，stdout 留给逐行 JSON-RPC 消息。
            self.stderr_log.parent.mkdir(parents=True, exist_ok=True)
            self._stderr_file = self.stderr_log.open("ab")
            stderr = self._stderr_file
        try:
            self._process = await asyncio.create_subprocess_exec(
                self.config.command,
                *self.config.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=stderr,
                env=server_env(self.config.env),
                cwd=self.config.cwd,
                limit=STDIO_LINE_LIMIT,
                start_new_session=True,  # 保留原版独立进程会话参数。
            )
        except OSError as exc:
            raise McpError(f"无法启动 {self.config.command}: {exc}") from exc
        # 持续读取由独立协程负责，发送请求的方法等待各自的 Future。
        self._reader = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        assert self._process and self._process.stdout
        while True:
            try:
                line = await self._process.stdout.readline()
            except (ValueError, OSError):
                break
            if not line:
                break
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue  # 跳过服务器在 stdout 输出的非 JSON 横幅。
            if not isinstance(message, dict):
                continue
            if "method" in message and "id" in message:
                # 服务器也可以主动发请求；先交给本客户端的处理方法。
                await self._answer_server_request(message)
            elif "id" in message:
                future = self._pending.pop(message["id"], None)
                if future and not future.done():
                    future.set_result(message)
        # 循环结束后，让仍等待响应的请求收到进程结束错误。
        for future in self._pending.values():
            if not future.done():
                future.set_exception(McpError(f"{self.config.name}: 服务器进程已结束"))
        self._pending.clear()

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
        if not self._process or not self._process.stdin or self._process.returncode is not None:
            raise McpError(f"{self.config.name}: 服务器进程未运行")
        # 一条 JSON-RPC 消息对应一行；保留中文 JSON 与换行字节。
        self._process.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
        try:
            await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise McpError(f"{self.config.name}: 服务器已关闭输入") from exc

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        # 先登记 Future 再发送；发送仍位于下面的等待异常处理范围之外。
        await self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        try:
            message = await asyncio.wait_for(future, timeout)
        except (TimeoutError, asyncio.CancelledError) as exc:
            self._pending.pop(request_id, None)
            # reason 随外发取消通知保持原值；本地错误说明使用中文。
            reason = "timeout" if isinstance(exc, TimeoutError) else "cancelled by the user"
            with contextlib.suppress(McpError):
                await self.notify(
                    "notifications/cancelled", {"requestId": request_id, "reason": reason}
                )
            if isinstance(exc, TimeoutError):
                raise McpError(
                    f"{self.config.name}: 等待 {method} 的响应超过 {timeout:.0f} 秒"
                ) from exc
            raise  # 用户取消保持 CancelledError 向上传播。
        return unwrap(self.config.name, message)

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        # 通知没有请求 ID，也不登记 Future；空参数字典按原版省略。
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            message["params"] = params
        await self._write(message)

    @property
    def alive(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def close(self) -> None:
        process = self._process
        if process and process.returncode is None:
            if process.stdin:
                process.stdin.close()
            # 先等待自行退出；两轮等待各 3 秒，依次升级为 terminate 和 kill。
            try:
                await asyncio.wait_for(process.wait(), 3)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()
        if self._reader:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
        if self._stderr_file:
            self._stderr_file.close()
        self._process = None


class HttpConnection:
    def __init__(
        self,
        config: ServerConfig,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.config = config
        # 复用 HTTP 客户端；配置头作为默认头，transport 保留原版注入接口。
        self._client = httpx.AsyncClient(transport=transport, headers=config.headers)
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
            # 通知固定等待 30 秒；沿用原版不检查响应状态码的行为。
            await self._client.post(self.config.url, json=body, headers=self._headers(), timeout=30)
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
        async with self._lock:
            if self._connection is not None and self._connection.alive:
                return self._connection
            if self._connection is not None:
                await self._connection.close()

            # 根据配置选择传输；stdio 的 stderr 日志按服务器名称区分。
            connection: StdioConnection | HttpConnection
            if self.config.transport == "http":
                connection = HttpConnection(self.config, self._http_transport)
            else:
                log = self.log_dir / f"mcp-{self.config.name}.log" if self.log_dir else None
                connection = StdioConnection(self.config, log)
            try:
                await connection.start()
                result = await connection.request(
                    "initialize",
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": CLIENT_INFO,
                    },
                    START_TIMEOUT,
                )
                # 初始化响应成功后发送通知，再保存这条已初始化的连接。
                await connection.notify("notifications/initialized")
            except (McpError, asyncio.CancelledError) as exc:
                # 握手失败或取消时关闭本次连接，记录原因并继续抛出。
                await connection.close()
                self.error = str(exc) or type(exc).__name__
                raise
            self.server_info = (result or {}).get("serverInfo") or {}
            self.instructions = str((result or {}).get("instructions") or "")
            self.error = ""
            self._connection = connection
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

    async def call_tool(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        connection = await self._connect()
        # 工具调用使用服务器配置的超时，参数字典保持原对象传递。
        result = await connection.request(
            "tools/call", {"name": tool, "arguments": arguments}, self.config.timeout
        )
        return result or {}

    async def close(self) -> None:
        if self._connection is not None:
            await self._connection.close()
            self._connection = None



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
        await asyncio.gather(*(server.close() for server in self.servers.values()))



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
        self.read_only = bool(annotations.get("readOnlyHint"))  # type: ignore[misc]

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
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