"""浏览器面板前端：一个页面、一个 WebSocket，与终端使用相同的 ``Session``。

与终端 REPL 一样，不持有代理逻辑：将总线事件转发到页面，
并调用 ``Session`` 方法处理页面发回的内容。

连接权限：服务器仅绑定 127.0.0.1；每个请求必须在 ``Host`` 头中指定此主机
（阻止 DNS 重绑定），带 ``Origin`` 头的 WebSocket 必须来自此页面，
且 WebSocket 需要每次启动时生成并在终端打印一次的令牌。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import copy
import dataclasses
import hmac
import hashlib
import json
import importlib.util
import itertools
import os
import secrets
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator, Callable
from email.utils import formatdate
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from mo_harness.config import (
    ConfigError, MissingKey, ModelSpec, api_key_for, delete_model_connection,
    load_secrets, save_model_connection,
)
from mo_harness.providers.client import OpenAICompatProvider
from mo_harness.core import events as ev
from mo_harness.extensions.mcp_client import McpManager
from mo_harness.interfaces.preview import (
    OutsideProject,
    list_dir,
    preview_change,
    read_file,
)
from mo_harness.interfaces.repl.terminal import run_async_command, run_command
from mo_harness.interfaces.web import bailian_catalog
from mo_harness.interfaces.web.frontend import frontend_directory
from mo_harness.interfaces.web.vendor import (
    design_dir,
    design_ready,
    monaco_dir,
    monaco_ready,
)
from mo_harness.runtime.loop import Session
from mo_harness.security import processes

STATIC = frontend_directory()
POLICY_VIOLATION = 1008
CDN = "https://cdn.jsdelivr.net"  # 代码查看器、3D 库和字体从此加载；参见 index.html
QUIET_EVENTS = (ev.HookContext,)  # 体积大且仅在转录中有用
MAX_PROMPT_IMAGES = 4
MAX_PROMPT_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_HEADERS = {
    "data:image/png;base64": b"\x89PNG\r\n\x1a\n",
    "data:image/jpeg;base64": b"\xff\xd8\xff",
    "data:image/webp;base64": b"RIFF",
}


def _prompt_images(value: Any) -> tuple[str, ...]:
    # 只接收工作台生成的图片数据。不读取路径或远程 URL，也不从声明的 MIME 推断文件格式。
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_PROMPT_IMAGES:
        raise ValueError("每条消息可添加 1 至 4 张图片")
    total_bytes = 0
    for url in value:
        if not isinstance(url, str):
            raise ValueError("图片数据无效，请重新添加")
        header, _, encoded = url.partition(",")
        signature = IMAGE_HEADERS.get(header)
        if signature is None or not encoded:
            raise ValueError("请选择 PNG、JPEG 或 WebP 图片")
        # 先用编码长度限制解码内存，再按实际解码大小累计本条消息的总量。
        if len(encoded) > 4 * ((MAX_PROMPT_IMAGE_BYTES - total_bytes + 2) // 3):
            raise ValueError("每条消息的图片合计不能超过 5 MiB")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("图片数据无效，请重新添加") from None
        if not data.startswith(signature) or (signature == b"RIFF" and data[8:12] != b"WEBP"):
            raise ValueError("图片内容与文件格式不符，请重新添加")
        total_bytes += len(data)
        if total_bytes > MAX_PROMPT_IMAGE_BYTES:
            raise ValueError("每条消息的图片合计不能超过 5 MiB")
    return tuple(value)


def _reject_prompt(
    reply: asyncio.Queue[dict[str, Any]], message: dict[str, Any], text: str,
) -> None:
    # 回执只进入发起连接的队列，前端据此保留这条消息的图片草稿。
    tab = message.get("tab")
    request_id = message.get("request_id")
    reply.put_nowait({
        "type": "Notice", "level": "warn", "code": "prompt_rejected", "text": text,
        "tab": tab if isinstance(tab, str) else None,
        "request_id": request_id if isinstance(request_id, str) and len(request_id) <= 64 else None,
    })

def _asset_revision(paths: list[Path]) -> tuple[str, float]:
    """以文件名、纳秒修改时间和大小标识一组本地资源，轮询时只读元数据。"""
    digest = hashlib.sha256()
    latest = 0.0
    for path in paths:
        stat = path.stat()
        digest.update(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size}\n".encode())
        latest = max(latest, stat.st_mtime)
    return digest.hexdigest()[:16], latest


def mcp_servers(manager: McpManager | None) -> list[dict[str, Any]]:
    """每个已配置 MCP 服务器一行，用于面板的侧栏和场景。"""
    if manager is None:
        return []

    rows = []
    for name, server in manager.servers.items():
        # 错误状态优先；否则依据已有连接状态区分运行与空闲。
        # 这里读取现有状态，不主动连接或刷新工具列表。
        state = "failed" if server.error else "running" if server.running else "idle"
        rows.append(
            {
                "name": name,
                "transport": server.config.transport,
                "tools": len(manager.listings.get(name, [])),
                "state": state,
                "error": server.error,
            }
        )
    return rows

class HostGuard:
    """拒绝 Host 头不是本服务器地址的任何请求。"""

    def __init__(self, app: ASGIApp, allowed_hosts: set[str]) -> None:
        # 保存后续 ASGI 应用及允许的完整 Host 值。
        self.app = app
        self.allowed_hosts = allowed_hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # 只检查 HTTP 和 WebSocket；生命周期等其他类型直接转交。
        if scope["type"] in ("http", "websocket"):
            host = dict(scope["headers"]).get(b"host", b"").decode("latin-1")

            # 保留原版的精确匹配，不新增大小写、端口或缺失值回退。
            if host not in self.allowed_hosts:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": POLICY_VIOLATION})
                else:
                    await PlainTextResponse("未知主机", 421)(scope, receive, send)
                return

        # 通过检查后，将原始请求和收发接口交给后续应用。
        await self.app(scope, receive, send)


class CapturedOutput:
    """替代终端打印器，使斜杠命令可以回答到页面中。"""

    def __init__(self) -> None:
        self.rows: list[str] = []

    def line(self, text: str = "") -> None:
        # 复用终端命令的 line 接口，先收集文字，稍后由 Web 返回页面。
        self.rows.append(text)


class Tab:
    """面板中的一个会话：拥有自己的转录、模型、模式、任务和审批。"""

    def __init__(self, panel: Panel, tab_id: str, session: Session, label: str) -> None:
        self.panel = panel
        self.id = tab_id
        self.session = session
        self.label = label

        # 审批 ID 对应“展示请求 + 等待用户答案的 Future”。
        self.pending: dict[str, tuple[dict[str, Any], asyncio.Future[str]]] = {}
        # 随 Tab 生命周期保存子会话过程，支持切换、刷新；不写入父模型上下文。
        self.subagents: dict[str, dict[str, Any]] = {}
        # 用单调时钟记录整轮（含思考、工具及审批等待），不写入模型消息或转录。
        self._reply_clock: float | None = None
        self._turn_before: dict[int, Any] = {}
        self._message_timings: dict[int, tuple[Any, dict[str, Any]]] = {}
        self._child_clocks: dict[str, float] = {}

        # turn 保存当前轮次任务；ended 标记是否已收到轮次结束事件。
        # 事件到达时，任务自身可能还没有完成最后的返回和清理。
        self.turn: asyncio.Task[Any] | None = None
        self.ended = False

        # 接收 Session 事件，并由当前 Tab 承担浏览器审批。
        # Session 需要审批时会调用本类的 ask 方法。
        session.bus.subscribe(self.on_event)
        session.approver = self

# ----------------------------------------------------------- 核心 -> 页面

    def on_event(self, event: ev.Event) -> None:
        # HookContext 不转发给页面；这里不修改 Session 或转录中的数据。
        if isinstance(event, QUIET_EVENTS):
            return
        # 终端仍接收原有 Notice/HookBlocked；Web 在子会话内展示一次即可。
        if ev.active_subagent.get() and isinstance(event, (ev.Notice, ev.HookBlocked)):
            return

        # 事件类名成为协议 type，数据类字段转换成可发送的数据字典。
        payload = {"type": type(event).__name__, **dataclasses.asdict(event)}

        if isinstance(event, ev.TurnStarted):
            self._reply_clock = time.monotonic()
            self._turn_before = {id(m): m for m in self.session.messages}
            payload["reply_timing"] = self.reply_timing()
        elif isinstance(event, ev.TurnEnded) and self._reply_clock is not None:
            timing = self.reply_timing(event.reason)
            payload["reply_timing"] = timing
            for message in self.session.messages:
                if message.role == "assistant" and not message.is_meta and id(message) not in self._turn_before:
                    self._message_timings[id(message)] = (message, timing)
            self._reply_clock = None
            self._turn_before.clear()

        if isinstance(event, ev.SubagentStarted):
            self._child_clocks[event.run_id] = time.monotonic()
            payload["reply_timing"] = {"elapsed_ms": 0, "running": True}
            self.subagents[event.run_id] = {**payload, "status": "working", "events": []}
        elif isinstance(event, ev.SubagentEvent):
            nested = {"type": type(event.event).__name__, **dataclasses.asdict(event.event)}
            payload["event"] = nested
            run = self.subagents.get(event.run_id)
            if run is not None:
                rows = run["events"]
                # 合并相邻流式增量，重连快照不为每个 token 增加一个对象。
                if rows and nested["type"] in ("TextDelta", "ReasoningDelta") and rows[-1]["type"] == nested["type"]:
                    rows[-1] = {**rows[-1], "text": rows[-1]["text"] + nested["text"]}
                else:
                    rows.append(nested)
        elif isinstance(event, ev.SubagentFinished):
            run = self.subagents.get(event.run_id)
            if run is not None:
                started = self._child_clocks.pop(event.run_id, None)
                if started is not None:
                    payload["reply_timing"] = self.clock_snapshot(started, event.reason)
                    run["reply_timing"] = payload["reply_timing"]
                run.update(status=event.reason, tool_calls=event.tool_calls)

        if isinstance(event, ev.UsageUpdated):
            # 采用计量器的当前状态，补齐页面需要的累计用量等字段。
            payload.update(self.usage())

        self.broadcast(payload)

        if isinstance(event, ev.TurnStarted | ev.TurnEnded):
            # 保留顺序：先转发事件，再更新结束标记并广播标签列表。
            self.ended = isinstance(event, ev.TurnEnded)
            self.panel.broadcast(self.panel.tabs_payload())

    def broadcast(self, payload: dict[str, Any]) -> None:
        # 统一附加所属标签 ID；Panel 负责投递到各浏览器连接的队列。
        self.panel.broadcast({**payload, "tab": self.id})

    @staticmethod
    def clock_snapshot(started: float, reason: str = "") -> dict[str, Any]:
        return {"elapsed_ms": max(0, round((time.monotonic() - started) * 1000)),
                "running": not bool(reason), "reason": reason}

    def reply_timing(self, reason: str = "") -> dict[str, Any] | None:
        return self.clock_snapshot(self._reply_clock, reason) if self._reply_clock is not None else None

    def message_timing(self, message: Any) -> dict[str, Any] | None:
        if message.role != "assistant" or message.is_meta:
            return None
        if self._reply_clock is not None and id(message) not in self._turn_before:
            return self.reply_timing()
        record = self._message_timings.get(id(message))
        return record[1] if record is not None and record[0] is message else None

    def child_snapshot(self) -> list[dict[str, Any]]:
        runs = copy.deepcopy(list(self.subagents.values()))
        for run in runs:
            if (started := self._child_clocks.get(run["run_id"])) is not None:
                run["reply_timing"] = self.clock_snapshot(started)
        return runs

    def usage(self) -> dict[str, Any]:
        # 将会话计量器整理成页面协议，不在界面层重新计算或记录用量。
        meter = self.session.meter
        return {
            "prompt_tokens": meter.prompt_tokens,
            "completion_tokens": meter.completion_tokens,
            "cached_tokens": meter.cached_tokens,
            "context_window": meter.context_window,
            "soft_budget": meter.soft_budget,
            "context_used": meter.used,
            "context_fraction": meter.fraction,
            "total_prompt": meter.total_prompt,
            "total_completion": meter.total_completion,
            "requests": meter.requests,
        }

    def state(self) -> dict[str, Any]:
        # 页面初次连接或请求刷新时，使用这份状态快照重建显示。
        session = self.session
        # clear/compact/resume 后只保留仍在历史中的对象，避免把旧耗时贴到新回复。
        live_ids = {id(m) for m in session.messages}
        self._message_timings = {key: value for key, value in self._message_timings.items() if key in live_ids}
        return {
            "type": "State",
            "tab": self.id,
            "label": self.label,
            "model": session.model.id,
            **self.panel.model_catalog(),
            "mode": session.permissions.mode,
            "cwd": str(session.cwd),
            "session_id": session.transcript.session_id,
            "sandbox": session.tool_ctx.sandbox.enabled,
            # 前端可以热重载。只有新版 Python 进程声明此能力，才允许发送图片。
            "image_prompt": True,
            "busy": self.busy,
            "reply_timing": self.reply_timing(),
            "todos": list(session.tool_ctx.todos),
            "plan": session.plan,
            "touched": list(session.touched),
            "usage": self.usage(),

            # 页面历史排除元消息，保留原消息的角色与内容块结构。
            "history": [
                {"role": m.role, "blocks": m.blocks(), "reply_timing": self.message_timing(m)}
                for m in session.messages
                if not m.is_meta
            ],

            # 只发送审批请求数据，Future 留在服务器内等待答案。
            "approvals": [request for request, _ in self.pending.values()],
            "subagents": self.child_snapshot(),

            # 当前 Session 没有 MCP 管理器时，使用面板共享的管理器。
            "mcp": mcp_servers(session.mcp or self.panel.mcp),
        }

    # ----------------------------------------------------------- 审批

    async def ask(self, tool_name: str, tool_input: dict[str, Any], reason: str) -> bool:
        """``Approver`` 协议：在每个打开的页面中显示对话框并等待。"""
        # 为本次审批生成 ID，页面通过该 ID 回传答案。
        request_id = uuid.uuid4().hex[:12]
        request = {
            "type": "ApprovalRequest",
            "tab": self.id,
            "id": request_id,
            "tool": tool_name,
            "input": tool_input,
            "reason": reason,
        }
        # 仍由同一个 Future 和权限集合处理答案，仅增加请求的展示归属。
        if run_id := ev.active_subagent.get():
            request["agent_run_id"] = run_id

        # 文件修改附带差异预览；其他工具保留原始输入供页面展示。
        change = preview_change(tool_name, tool_input, self.session.tool_ctx)
        if change is not None:
            request["diff"] = {**dataclasses.asdict(change), "unified": change.unified()}

        # Future 留在服务器内，等待 handle 收到页面答案后填入结果。
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.pending[request_id] = (request, future)

        # 先登记待审批状态，再广播请求和标签列表。
        self.broadcast(request)
        self.panel.broadcast(self.panel.tabs_payload())

        try:
            answer = await future
        finally:
            # 等待正常结束、取消或抛出异常时，都移除本次审批。
            # 这一 finally 只覆盖上面的 await，不扩大到之前的广播步骤。
            self.pending.pop(request_id, None)
            self.broadcast({"type": "ApprovalResolved", "id": request_id})
            self.panel.broadcast(self.panel.tabs_payload())

        if answer == "always":
            # 按工具名记录本会话允许，供后续权限判断使用。
            self.session.permissions.session_allow.add(tool_name)

        return answer in ("yes", "always")

 # ----------------------------------------------------------- 页面 -> 核心

    @property
    def busy(self) -> bool:
        # 任务存在、尚未完成，并且尚未收到 TurnEnded，才显示为忙碌。
        return self.turn is not None and not self.turn.done() and not self.ended

    async def handle(self, message: dict[str, Any], reply: asyncio.Queue[dict[str, Any]]) -> None:
        # message 来自页面；reply 是当前请求所属连接的回复队列。
        kind = message.get("type")

        if kind == "prompt":
            text = str(message.get("text") or "").strip()

            if "images" in message:
                # 图片消息始终进入会话轮次。即使正文以 / 开头，也不会运行本地命令。
                if self.busy:
                    _reject_prompt(reply, message, "任务正在执行，请先停止当前任务")
                    return
                if not self.session.model.accepts_images:
                    _reject_prompt(reply, message, "当前模型未启用图片输入，请切换视觉模型或在模型设置中启用")
                    return
                try:
                    images = _prompt_images(message["images"])
                except ValueError as error:
                    _reject_prompt(reply, message, str(error))
                    return
                self.start_turn(text, reply, images=images)
                request_id = message.get("request_id")
                if isinstance(request_id, str) and len(request_id) <= 64:
                    reply.put_nowait({"type": "PromptAccepted", "tab": self.id, "request_id": request_id})
                return

            # 斜杠命令可能直接输出结果，也可能返回模型提示词。
            if text.startswith("/"):
                text = await self.command(text, reply)
            if text:
                self.start_turn(text, reply)

        elif kind == "cancel":
            # 只发出取消请求，具体清理由 Session 的取消流程完成。
            self.session.cancel()

        elif kind == "approval":
            entry = self.pending.get(str(message.get("id")))
            answer = str(message.get("answer"))

            # 忽略不存在、已经完成或答案不合法的审批回复。
            if entry and not entry[1].done() and answer in ("yes", "always", "no"):
                entry[1].set_result(answer)

        elif kind == "state":
            # 状态查询只回复发起查询的连接。
            reply.put_nowait(self.state())

        elif kind in ("tree", "open"):
            relative = str(message.get("path") or "")
            try:
                if kind == "tree":
                    entries = list_dir(self.session.cwd, relative)
                    reply.put_nowait(
                        {"type": "Tree", "tab": self.id, "path": relative, "entries": entries}
                    )
                else:
                    reply.put_nowait(
                        {
                            "type": "FileContent",
                            "tab": self.id,
                            **read_file(self.session.cwd, relative),
                        }
                    )
            except OutsideProject:
                # 保留原版：两种请求越界时都返回 FileContent 错误消息。
                # 其他异常不在此处扩大捕获。
                reply.put_nowait(
                    {
                        "type": "FileContent",
                        "tab": self.id,
                        "path": relative,
                        "error": "路径位于项目目录之外",
                    }
                )

    def start_turn(
        self, text: str, reply: asyncio.Queue[dict[str, Any]], *, images: tuple[str, ...] = (),
    ) -> None:
        if self.busy:
            reply.put_nowait(
                {
                    "type": "Notice",
                    "tab": self.id,
                    "level": "warn",
                    "text": "任务正在执行，请先停止当前任务",
                }
            )
            return

        # 创建轮次任务后立即返回，使页面消息循环能继续接收审批和取消。
        turn = self.session.send(text, images=images) if images else self.session.send(text)
        self.turn = asyncio.create_task(turn)

    async def command(self, text: str, reply: asyncio.Queue[dict[str, Any]]) -> str:
        """运行斜杠命令。返回其代表的提示词，或空字符串。"""
        words = text.split()

        def answer(body: str) -> None:
            # 命令输出只返回当前连接，并携带原命令和所属标签。
            reply.put_nowait(
                {"type": "CommandOutput", "tab": self.id, "command": text, "text": body}
            )

        if words[0] in ("/quit", "/exit"):
            # Web 中只提示关闭方式；此分支本身不关闭标签或服务。
            answer("关闭当前会话标签；在终端按 Ctrl-C 可退出 AgentForge")
            return ""

        if words[0] == "/open" and len(words) > 1:
            # Web 文件查看使用 FileContent 协议，交给页面的文件区域展示。
            await self.handle({"type": "open", "path": text.split(None, 1)[1]}, reply)
            return ""

        out = CapturedOutput()

        if self.busy and words[0] == "/compact":
            out.line("任务正在执行；请在本轮结束后使用 /compact")
        elif await run_async_command(self.session, text, out):
            self.broadcast(self.state())

        # 保留原版判断：是否在这里返回取决于是否收集到了输出。
        if out.rows:
            answer("\n".join(out.rows))
            return ""

        # 复用终端命令处理；CapturedOutput 提供所需的 line 接口。
        models = self.panel.models
        if words[0] in ("/model", "/models") and self.panel.bailian_models is not None:
            models = models | self.panel.bailian_models
        outcome = run_command(self.session, models, text, out)  # type: ignore[arg-type]

        if out.rows:
            answer("\n".join(out.rows))

        if words[0] == "/clear":
            # 清空后广播状态，让所有页面同步当前标签的显示。
            self.broadcast(self.state())

        # 字符串交回 handle 启动模型轮次；布尔结果转为空字符串。
        return outcome if isinstance(outcome, str) else ""

    async def shutdown(self) -> None:
        # 先请求取消当前轮次，再解除尚未完成的审批等待。
        self.session.cancel()

        # 使用列表快照，避免等待者清理 pending 时影响遍历。
        for _, future in list(self.pending.values()):
            if not future.done():
                future.set_result("no")

        if self.turn is not None:
            # 等待轮次退出；按原版在关闭阶段抑制取消和普通异常。
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.turn


# 会话工厂：接收工作目录和模型配置，同步返回一个新的 Session。
SessionFactory = Callable[[Path, ModelSpec], Session]


class Panel:
    """一次启动的所有打开页面和所有标签页。

    发往页面的每条消息都携带其所属的 ``tab``；页面发来的无 tab 消息
    归入第一个标签页。标签页共享首个会话的 MCP 服务器进程；
    关闭标签页不会停止它们。
    """

    def __init__(
        self,
        session: Session,
        models: dict[str, ModelSpec],
        token: str,
        factory: SessionFactory | None = None,
        max_tabs: int = 6,
    ) -> None:
        self.models = models
        # 免费候选随工作台实例刷新；已保存的模型设置和执行中的模型对象各自继续有效。
        self.bailian_models: dict[str, ModelSpec] | None = None
        self._catalog_task: asyncio.Task[None] | None = None
        self._catalog_status: dict[str, Any] | None = None
        self._catalog_replies: dict[asyncio.Queue[dict[str, Any]], Any] = {}
        self.token = token
        self.max_tabs = max_tabs

        # 面板单独保存共享 MCP 管理器，供整体关闭时使用。
        self.mcp = session.mcp

        # 未注入工厂时，以构造 Panel 时传入的 session 作为固定模板。
        self.factory = factory or (lambda cwd, model: _sibling_session(session, cwd, model))  # noqa: F821

        # 每个浏览器连接对应一个发送队列；标签表保存服务端会话。
        self.clients: set[asyncio.Queue[dict[str, Any]]] = set()
        self.tabs: dict[str, Tab] = {}
        self._pending_sessions: set[Session] = set()
        self._closing = False
        self._shutdown_tasks: dict[bool, asyncio.Task[None]] = {}
        self._numbers = itertools.count(1)

        # 这里只创建首个 Tab 并接入事件与审批，不启动 Session。
        self.add_tab(session)

    @property
    def first(self) -> Tab:
        # 按字典插入顺序取得当前仍存在的第一个标签。
        return next(iter(self.tabs.values()))

    @property
    def session(self) -> Session:
        return self.first.session

    def add_tab(self, session: Session, label: str = "") -> Tab:
        if self._closing:
            raise RuntimeError("面板正在关闭")
        # 编号持续递增，关闭标签后不回收旧编号。
        number = next(self._numbers)
        tab = Tab(self, f"t{number}", session, label or f"会话 {number}")
        self.tabs[tab.id] = tab
        return tab

    def tabs_payload(self) -> dict[str, Any]:
        # 标签列表只包含摘要；完整会话内容由 Tab.state 提供。
        return {
            "type": "Tabs",
            "max": self.max_tabs,
            "tabs": [
                {
                    "id": tab.id,
                    "label": tab.label,
                    "model": tab.session.model.id,
                    "busy": tab.busy,
                    "waiting": bool(tab.pending),
                }
                for tab in self.tabs.values()
            ],
        }

    def broadcast(self, payload: dict[str, Any]) -> None:
        # 同一消息投递到各连接队列；实际 WebSocket 发送由后续代码完成。
        for queue in self.clients:
            queue.put_nowait(payload)

    def chat_model_specs(self) -> dict[str, ModelSpec]:
        # None 供普通配置列表使用；开启百炼同步后只显示本次确认的免费候选。
        return self.models if self.bailian_models is None else self.bailian_models

    def model_catalog(self) -> dict[str, list[str]]:
        return {"models": list(self.models), "chat_models": list(self.chat_model_specs())}

    def start_model_catalog_refresh(self) -> None:
        # 启动和按钮共用后台任务，等待浏览器授权时 WebSocket 仍可处理审批和取消。
        if self._catalog_task is None or self._catalog_task.done():
            self._catalog_task = asyncio.create_task(self._refresh_model_catalog())

    async def _refresh_model_catalog(self) -> None:
        status: dict[str, Any] = {"type": "ModelCatalogRefresh", "ok": False}
        try:
            codes = await bailian_catalog.list_free_models(self, {model.key_env for model in self.models.values()})
            updated = {}
            for code in codes:
                configured = self.models.get(code)
                # 保留已配置北京连接的高级参数，跳过被手动指向其他地址或密钥的同名项。
                if configured is not None and not bailian_catalog.is_bailian_model(configured):
                    continue
                updated[code] = configured or ModelSpec(code, bailian_catalog.BAILIAN_BASE_URL, bailian_catalog.BAILIAN_KEY_ENV)
                if len(updated) == 10:
                    break
            self.bailian_models = updated
            self.broadcast({"type": "ModelCatalog", **self.model_catalog()})
            status.update(ok=True, count=len(updated))
        except ConfigError as error:
            status["error"] = str(error)
        self._catalog_status = status
        self.broadcast(status)
        for queue, request_id in self._catalog_replies.items():
            queue.put_nowait({**status, "request_id": request_id})
        self._catalog_replies.clear()

    def start_turn(self, text: str, reply: asyncio.Queue[dict[str, Any]]) -> None:
        # 保留原版入口：未指定标签的调用交给当前第一个标签。
        if self._closing:
            return
        self.first.start_turn(text, reply)

    async def handle(self, message: dict[str, Any], reply: asyncio.Queue[dict[str, Any]]) -> None:
        if self._closing:
            return
        kind = message.get("type")

        if kind == "model_settings":
            self.model_settings(message, reply)

        elif kind == "model_catalog_refresh":
            self._catalog_replies[reply] = message.get("request_id")
            self.start_model_catalog_refresh()

        elif kind == "tab_new":
            await self.new_tab(message, reply)

        elif kind == "tab_close":
            await self.close_tab(str(message.get("tab")), reply)

        elif kind == "tab_rename":
            tab = self.tabs.get(str(message.get("tab")))
            label = str(message.get("label") or "").strip()[:40]
            if tab and label:
                tab.label = label
                self.broadcast(self.tabs_payload())

        elif kind == "tabs":
            # 查询标签列表只回复发起请求的连接。
            reply.put_nowait(self.tabs_payload())

        else:
            # 缺少标签或标签不存在时，按原版回退到当前第一个标签。
            tab = self.tabs.get(str(message.get("tab")))
            if tab is None and kind == "prompt" and "images" in message:
                # 图片只能交给明确指定的目标会话，避免关闭标签后转发给其他会话和模型。
                _reject_prompt(reply, message, "图片所属会话已关闭，请重新选择会话")
                return
            await (tab or self.first).handle(message, reply)

    def model_settings(self, message: dict[str, Any], reply: asyncio.Queue[dict[str, Any]]) -> None:
        # 此入口复用既有 WebSocket 的 Host／Origin／启动令牌校验；回执不包含明文密钥。
        response = {"type": "ModelSettings", "request_id": message.get("request_id"), "ok": False}
        try:
            tab = self.tabs.get(str(message.get("tab")))
            if tab is None:
                raise ConfigError("当前会话已关闭，请重新打开模型设置")
            action = message.get("action")
            if action not in ("get", "save", "add", "delete"):
                raise ConfigError("未知模型设置操作")
            saving = action in ("save", "add")
            apply = saving and message.get("apply_to_tab", True) is True
            source_id = message.get("source_model")
            # 新增从空配置开始，编辑和删除都需核对所选条目的版本。
            model = None
            if action != "add":
                model = self.models.get(source_id)
                if model is None or model.id != source_id:
                    raise ConfigError("当前模型已变化，请重新打开设置核对")
                version = hashlib.sha256(json.dumps(dataclasses.asdict(model), sort_keys=True).encode()).hexdigest()
                if action != "get" and message.get("version") != version:
                    raise ConfigError("模型设置已变化，请重新打开设置核对")
            sessions = [current.session for current in self.tabs.values()] + list(self._pending_sessions)
            if saving:
                if apply and tab.turn is not None and not tab.turn.done():
                    raise ConfigError("当前任务正在执行，请等待结束后再保存模型设置")
                values = [message.get(name, "") for name in ("model_id", "base_url", "api_key")]
                if not all(isinstance(value, str) for value in values):
                    raise ConfigError("模型设置字段格式无效")
                if (model is None or values[0].strip() != model.id) and values[0].strip() in self.models:
                    raise ConfigError("该模型名已存在，请从模型列表选择后再编辑")
                model = save_model_connection(model, *values,
                                              make_default=message.get("make_default", True) is True,
                                              image_input=message.get("image_input"))
                # 保存完成才切换运行中的连接；不修改其他会话的模型对象或触发模型请求。
                self.models[model.id] = model
                secrets = load_secrets()
                for session in sessions:
                    session.models[model.id] = model
                    if isinstance(session.provider, OpenAICompatProvider):
                        session.provider._secrets = secrets
            elif action == "delete":
                # 正在创建的会话也可能已选中此模型，必须一并保护。
                if len(self.models) <= 1:
                    raise ConfigError("至少需要保留一个模型")
                if any(session.model.id == source_id for session in sessions):
                    raise ConfigError("有会话正在使用该模型，请先切换模型再删除")
                delete_model_connection(source_id)
                self.models.pop(source_id)
                for session in sessions:
                    session.models.pop(source_id, None)
                model = tab.session.model  # 删除后回到当前会话所用模型的编辑项。
            if action != "get":
                # 同步已被用户编辑的同名免费候选，避免选中后继续走旧连接配置。
                if self.bailian_models is not None:
                    affected = source_id if action == "delete" else model.id
                    if affected in self.bailian_models:
                        updated = self.models.get(affected)
                        if updated is not None and bailian_catalog.is_bailian_model(updated):
                            self.bailian_models[affected] = updated
                        else:
                            self.bailian_models.pop(affected)
                self.broadcast({"type": "ModelCatalog", **self.model_catalog()})
            if apply:
                tab.session.set_model(model)
                self.broadcast(tab.state())
                self.broadcast(self.tabs_payload())
            try:
                api_key_for(model)
                has_key = True
            except MissingKey:
                has_key = False
            response.update(ok=True, model_id=model.id, base_url=model.base_url,
                            has_api_key=has_key, image_input={None: "auto", True: "enabled",
                                                             False: "disabled"}[model.supports_images],
                            **self.model_catalog(),
                            active_model=tab.session.model.id, applied=apply,
                            version=hashlib.sha256(json.dumps(dataclasses.asdict(model), sort_keys=True).encode()).hexdigest(),
                            saved=saving)
        except ConfigError as error:
            response["error"] = str(error)
        except (OSError, ValueError, TypeError):
            response["error"] = "模型设置操作未确认，请重新打开设置核对"
        reply.put_nowait(response)

    async def new_tab(self, message: dict[str, Any], reply: asyncio.Queue[dict[str, Any]]) -> None:
        if self._closing:
            return
        def refuse(text: str) -> None:
            reply.put_nowait({"type": "Notice", "level": "warn", "code": "tab_new_rejected", "text": text})

        # 在创建入口依据当前标签数量检查上限。
        if len(self.tabs) >= self.max_tabs:
            refuse(f"已打开 {self.max_tabs} 个会话，达到上限（max_tabs）")
            return

        requested = str(message.get("model") or "")
        if self.bailian_models is None:
            # 尚无同步结果时沿用既有设置与默认行为。
            model = self.models.get(requested, self.first.session.model)
        else:
            # 同步后只能用当前候选新建。过期草稿要重新选，避免静默发给其他模型。
            if not self.bailian_models:
                refuse("暂无有免费额度的模型，请刷新后再新建会话")
                reply.put_nowait({"type": "ModelCatalog", **self.model_catalog()})
                return
            if requested and requested not in self.bailian_models:
                refuse("所选模型已不在免费列表中，请重新选择")
                reply.put_nowait({"type": "ModelCatalog", **self.model_catalog()})
                return
            fallback = next(iter(self.bailian_models.values()))
            model = self.bailian_models.get(requested or self.first.session.model.id, fallback)

        # 未指定目录时继承第一个标签的项目入口，保留路径别名上的限制。
        folder = str(message.get("cwd") or "").strip()
        cwd = Path(folder).expanduser() if folder else self.first.session.requested_cwd
        if not cwd.is_dir():
            refuse(f"目录不存在：{cwd}")
            return

        # 保留原版顺序：构造并启动 Session 后，再建立 Tab 的事件订阅。
        # 这里只补全绝对路径；由 Session 同时保存入口名称和解析后的执行目录。
        session = self.factory(cwd.absolute(), model)
        # 启动尚未完成的会话也归面板所有；关闭快照不能只包含已有标签。
        self._pending_sessions.add(session)
        try:
            await session.start()
            tab = self.add_tab(session)
        except BaseException:
            async with processes.cleanup_on_exit(lambda: self._close_unattached(session)):
                raise
        else:
            self._pending_sessions.discard(session)

        # 同目录只发出提醒，不新增文件锁或禁止并行操作的规则。
        if any(t.session.cwd == tab.session.cwd for t in self.tabs.values() if t is not tab):
            tab.broadcast(
                {
                    "type": "Notice",
                    "level": "warn",
                    "text": "另一个会话正在使用此目录，修改文件时可能冲突",
                }
            )

        # 所有窗口同步会话列表；只有发起创建的连接收到激活确认。
        # 前端据此将待发的首条问题交给正确的新会话，避免另一窗口创建时误发。
        self.broadcast(tab.state())
        payload = self.tabs_payload()
        self.broadcast(payload)
        reply.put_nowait({**payload, "active": tab.id})

    async def close_tab(self, tab_id: str, reply: asyncio.Queue[dict[str, Any]]) -> None:
        tab = self.tabs.get(tab_id)
        if tab is None:
            return

        if len(self.tabs) == 1:
            reply.put_nowait({"type": "Notice", "level": "warn", "text": "请保留至少一个会话"})
            return

        # 移出标签表前交给待关闭集合；关闭中断／失败也不能丢失资源归属。
        self._pending_sessions.add(tab.session)
        del self.tabs[tab_id]
        async with processes.cleanup_on_exit(lambda: self._close_unattached(tab.session)):
            await tab.shutdown()

        self.broadcast({"type": "TabClosed", "tab": tab_id})
        self.broadcast(self.tabs_payload())

    async def _close_unattached(self, session: Session) -> None:
        # 失败／移除的标签不能关闭共享 MCP；仅确认成功后移除待关闭记录。
        session.mcp = None
        await session.close()
        self._pending_sessions.discard(session)

    def snapshot(self) -> list[dict[str, Any]]:
        """刚连接的页面所需的内容：每个标签页的状态，然后是标签页列表。"""
        snapshot = [tab.state() for tab in self.tabs.values()] + [self.tabs_payload()]
        if self._catalog_status is not None:
            snapshot.append(self._catalog_status)
        return snapshot

    async def shutdown(self, close_sessions: bool) -> None:
        # 先关闭入口；生命周期和服务兜底共享同一次关闭，避免重复触发事件。
        self._closing = True
        previous = self._shutdown_tasks.get(close_sessions)
        if previous is not None and previous.done() and (
            previous.cancelled() or previous.exception() is not None
        ):
            del self._shutdown_tasks[close_sessions]  # 失败后只重试尚未确认的资源。
        if close_sessions not in self._shutdown_tasks:
            self._shutdown_tasks[close_sessions] = asyncio.create_task(self._shutdown(close_sessions))
        await processes.wait_cleanup(self._shutdown_tasks[close_sessions])

    async def _shutdown(self, close_sessions: bool) -> None:
        steps = [self._stop_model_catalog_refresh]
        sessions = set()
        for tab in list(self.tabs.values()):
            steps.append(tab.shutdown)
            if close_sessions:
                sessions.add(tab.session)
                async def close_session(session: Session = tab.session) -> None:
                    session.mcp = None
                    await session.close()
                steps.append(close_session)
        if close_sessions:
            for session in tuple(self._pending_sessions - sessions):
                async def close_starting(session: Session = session) -> None:
                    await self._close_unattached(session)
                steps.append(close_starting)
        if close_sessions and self.mcp is not None:
            steps.append(self.mcp.close)
        # 一项失败仍尝试后续会话和共享 MCP，最后传播首个错误／取消。
        await processes.run_cleanup(*steps)

    async def _stop_model_catalog_refresh(self) -> None:
        if self._catalog_task is not None and not self._catalog_task.done():
            self._catalog_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._catalog_task
        await processes.shutdown_startups(self)


def _sibling_session(template: Session, cwd: Path, model: ModelSpec) -> Session:
    """一个与 ``template`` 运行方式相同的新会话：相同的提供商、设置、Hook 和 MCP 池。"""
    same_folder = cwd == template.cwd

    # 创建新的 Session；不复制模板的消息、转录或当前任务。
    return Session(
        cwd=cwd,
        model=model,
        provider=template.provider,
        settings=template.settings,
        hook_settings=template._hook_settings_arg,
        sessions_dir=template._sessions_dir,
        mcp=template.mcp,

        # 同目录复用已加载的定义；不同目录传 None，让 Session 重新发现。
        skills=template.skills if same_folder else None,
        commands=template.commands if same_folder else None,
        agents=template.agents if same_folder else None,
        models=template.models,
    )


def create_app(
    session: Session,
    models: dict[str, ModelSpec],
    token: str,
    port: int,
    manage_session: bool = True,
    factory: SessionFactory | None = None,
    task_db: Path | None = None,
    refresh_bailian_on_start: bool = False,
) -> FastAPI:
    # 把初始 Session 装入 Panel；后续标签管理和页面消息都交给 Panel。
    panel = Panel(session, models, token, factory, session.settings.max_tabs)
    if refresh_bailian_on_start and any(bailian_catalog.is_bailian_model(model) for model in models.values()):
        # 第一次查询完成前保持空列表，不能把本地配置冒充有额度的模型。
        panel.bailian_models = {}
    origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    from mo_harness.interfaces.web.evaluation_api import evaluation_router
    from mo_harness.interfaces.web.runtime_monitor import RuntimeMonitor
    from mo_harness.interfaces.web.task_api import background_router
    from mo_harness.storage.database import Database

    # 与后台业务路由共用同一个库。监控只能读取调度事实、探测写锁和保存旁路样本。
    background_db = task_db if task_db is not None else session.requested_cwd / ".local" / "tasks.db"
    background_database = Database(background_db.expanduser().resolve())
    monitor = RuntimeMonitor(background_database)

    def transport_snapshot() -> dict[str, int]:
        # Web 发送积压和 SQLite outbox 是两条独立的观测链。
        depths = [queue.qsize() for queue in panel.clients]
        return {"connections": len(depths), "queued_messages": sum(depths),
                "max_pending_per_connection": max(depths, default=0)}

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # 启动失败、服务异常和取消都进入关闭；外部管理的会话仍不代为关闭。
        async with processes.cleanup_on_exit(lambda: panel.shutdown(close_sessions=manage_session)):
            if manage_session:
                await session.start()
            if panel.bailian_models is not None:
                panel.start_model_catalog_refresh()
            async with monitor.run(transport_snapshot):
                yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.panel = panel

    app.include_router(
        background_router(
            background_database,
            cwd=session.requested_cwd,
            model_id=session.model.id,
            token=token,
            origins=origins,
            monitor=monitor,
        )
    )
    app.include_router(evaluation_router(
        cwd=session.requested_cwd, token=token, origins=origins, model_specs=panel.chat_model_specs,
    ))

    # 两组静态资源都已准备好时，CSP 不再允许 CDN。
    # 此处只检查资源，不执行下载；页面优先使用 /vendor。
    vendored = monaco_ready() and design_ready()
    cdn = "" if vendored else f" {CDN}"
    csp = (
        f"default-src 'self'; script-src 'self' 'unsafe-inline'{cdn}; "
        f"style-src 'self' 'unsafe-inline'{cdn}; font-src 'self'{cdn} data:; "
        "img-src 'self' data:; "
        f"worker-src blob:; connect-src 'self'{cdn} "
        f"ws://127.0.0.1:{port} ws://localhost:{port}; frame-ancestors 'none'"
    )

    # 两组资源分别判断是否挂载，保留原版的独立就绪条件。
    if monaco_ready():
        app.mount("/vendor/monaco", StaticFiles(directory=monaco_dir()), name="monaco")
    if design_ready():
        app.mount("/vendor/design", StaticFiles(directory=design_dir()), name="design")

    # 版本放在路径中，ES 模块的相对 import 也会取同一版。仅挂载前端资源子目录。
    assets = STATIC / "assets"
    app.mount("/assets/{revision}", StaticFiles(directory=assets), name="workbench-assets")

    @app.get("/logo.svg", include_in_schema=False)
    async def logo() -> Response:
        return FileResponse(STATIC / "logo.svg", media_type="image/svg+xml")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        return FileResponse(STATIC / "app-icon.ico", media_type="image/x-icon")

    @app.api_route("/", methods=["GET", "HEAD"])
    def index(request: Request) -> Response:
        # HTML 或 JS 变化需要重建页面；CSS 单独计版，执行中的会话也能更新样式。
        shell = STATIC / "index.html"
        code, code_time = _asset_revision([shell, *sorted((assets / "js").rglob("*.js"))])
        style, style_time = _asset_revision(sorted((assets / "styles").glob("*.css")))
        # 独立前端使用相对路径，工作台托管时给入口及其相对导入加上版本。
        page = shell.read_bytes().replace(b'src="assets/js/', f'src="/assets/{code}/js/'.encode())
        page = page.replace(b'href="assets/styles/', f'href="/assets/{style}/styles/'.encode())
        headers = {
            "Cache-Control": "no-store",
            "Content-Security-Policy": csp,
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "ETag": f'"{code}-{style}"',
            "Last-Modified": formatdate(max(code_time, style_time), usegmt=True),
            "X-Workbench-Code": code,
            "X-Workbench-Style": style,
            "Content-Length": str(len(page)),
        }
        return Response(page if request.method == "GET" else b"", media_type="text/html", headers=headers)

    @app.get("/background", include_in_schema=False)
    async def background_page() -> Response:
        # 只公开这一页；操作请求仍由后台 API 校验令牌及来源。
        return FileResponse(
            STATIC / "background.html",
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": csp,
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.websocket("/ws")
    async def socket(websocket: WebSocket) -> None:
        origin = websocket.headers.get("origin")
        offered = websocket.query_params.get("token", "")

        # Origin 存在时必须属于本地页面；无论是否存在 Origin，都校验令牌。
        # 使用 compare_digest 比较字节内容，保持原版校验方式。
        if (origin is not None and origin not in origins) or not hmac.compare_digest(
            offered.encode(), token.encode()
        ):
            await websocket.close(POLICY_VIOLATION)
            return

        await websocket.accept()

        # 每条浏览器连接拥有自己的发送队列。
        # 先排入当前全部标签状态，再登记为后续广播的接收者。
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        for payload in panel.snapshot():
            queue.put_nowait(payload)
        panel.clients.add(queue)

        async def pump() -> None:
            # 单独的发送任务持续消费队列，将消息转换为 JSON 发给页面。
            while True:
                await websocket.send_json(await queue.get())

        sender = asyncio.create_task(pump())
        try:
            # 当前协程负责接收页面请求。
            # 只分发 JSON 对象，其他 JSON 类型按原版直接忽略。
            while True:
                message = await websocket.receive_json()
                if isinstance(message, dict):
                    await panel.handle(message, queue)
        except (WebSocketDisconnect, ValueError):
            # 连接断开或接收/处理过程中出现 ValueError 时结束接收循环。
            pass
        finally:
            # 清理本连接的广播队列和发送任务，不在此关闭标签或会话。
            panel.clients.discard(queue)
            panel._catalog_replies.pop(queue, None)
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await sender

    # Host 校验位于中间件层，独立于 WebSocket 的 Origin 和令牌校验。
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    app.add_middleware(HostGuard, allowed_hosts=hosts)
    return app


def new_token() -> str:
    # 用 24 字节随机数据生成适合放入 URL 的访问令牌。
    return secrets.token_urlsafe(24)


def app_window_command(url: str) -> list[str] | None:
    """选择桌面外壳或浏览器窗口；页面仍连接同一个本地 Web 服务。"""
    if os.name == "nt":
        # 用户授权的桌面展示入口；未安装可选依赖时保留原浏览器回退。
        if importlib.util.find_spec("webview") is not None:
            return [sys.executable, "-m", "mo_harness.interfaces.web.desktop", url]
        # Windows 按原版顺序查找 Edge 和 Chrome 的安装位置。
        for variable, relative in (
            ("ProgramFiles(x86)", "Microsoft/Edge/Application/msedge.exe"),
            ("ProgramFiles", "Microsoft/Edge/Application/msedge.exe"),
            ("ProgramFiles", "Google/Chrome/Application/chrome.exe"),
            ("LOCALAPPDATA", "Google/Chrome/Application/chrome.exe"),
        ):
            directory = os.environ.get(variable)
            candidate = Path(directory) / relative if directory else None
            if candidate and candidate.is_file():
                return [str(candidate), f"--app={url}"]

    # 再从 PATH 查找支持 --app 参数的浏览器。
    for name in ("chromium", "chromium-browser", "google-chrome", "brave-browser"):
        if shutil.which(name):
            return [name, f"--app={url}"]

    # 存在 Flatpak 时查询已安装应用，并按原版顺序选择浏览器。
    if shutil.which("flatpak"):
        listed = subprocess.run(
            ["flatpak", "list", "--app", "--columns=application"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.split()
        for app_id in ("com.google.Chrome", "org.chromium.Chromium", "com.brave.Browser"):
            if app_id in listed:
                return ["flatpak", "run", app_id, f"--app={url}"]

    # 找不到上述浏览器时，尝试系统默认打开方式；
    # 该回退不保证独立应用窗口。
    if shutil.which("xdg-open"):
        return ["xdg-open", url]
    return None


async def serve(
    session: Session, models: dict[str, ModelSpec], port: int, open_window: bool = False, task_db: Path | None = None
) -> None:
    # 仅进入 Web 服务入口时才导入 uvicorn，保留原版的延迟导入。
    import uvicorn

    token = new_token()
    app = create_app(session, models, token, port, task_db=task_db, refresh_bailian_on_start=True)

    # create_app 负责装配应用，uvicorn 才负责监听本地端口。
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", ws="websockets")

    # 页面从 URL 片段读取令牌，建立 WebSocket 时再把它放入查询参数。
    url = f"http://127.0.0.1:{port}/#token={token}"
    print(f"AgentForge Harness 本地界面：{url}")
    print("此地址包含本次启动的访问凭证。按 Ctrl-C 结束服务。")
    server = uvicorn.Server(config)

    if open_window:
        # 只有调用方要求打开窗口时，才查找并启动浏览器。
        command = app_window_command(url)

        async def show() -> None:
            # 等待服务报告已经启动，再打开页面。
            while not server.started:
                await asyncio.sleep(0.05)

            if command is None:
                if os.name == "nt":
                    # Windows 找不到指定浏览器时，交给系统默认程序。
                    os.startfile(url)
                    return
                print("未找到可自动打开的浏览器，请手动访问上方地址")
                return

            if command[:3] == [sys.executable, "-m", "mo_harness.interfaces.web.desktop"]:
                # 原生窗口进程与这次工作台一一对应。关窗或启动失败都要让服务正常收尾。
                try:
                    window = await asyncio.create_subprocess_exec(
                        *command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    try:
                        code = await window.wait()
                        if code:
                            raise RuntimeError(f"桌面窗口异常退出（{code}）")
                    finally:
                        # 服务先退出时也回收这次启动的桌面窗口。
                        if window.returncode is None:
                            error = await processes.taskkill_tree(window)
                            if error and window.returncode is None:
                                raise RuntimeError(error)
                            await window.wait()
                finally:
                    server.should_exit = True
                return

            # 外部浏览器可能把页面交给已有进程，因此其启动器退出不能作为关窗信号。
            subprocess.Popen(  # noqa: S603
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

        opener = asyncio.create_task(show())
        async def stop_opener() -> None:
            opener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await opener
        async with processes.cleanup_on_exit(stop_opener, lambda: app.state.panel.shutdown(close_sessions=True)):
            await server.serve()
        return

    # 服务取消可能绕过 ASGI 正常退出；显式兜底仍等待同一面板关闭任务。
    async with processes.cleanup_on_exit(lambda: app.state.panel.shutdown(close_sessions=True)):
        await server.serve()
