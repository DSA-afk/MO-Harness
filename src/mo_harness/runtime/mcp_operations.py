"""受信任 HTTP MCP 的逻辑操作键与显式查单；外部观察不覆盖原执行事实。"""

from __future__ import annotations

import asyncio
import getpass
import json
import uuid
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

from mo_harness.extensions.mcp_client import McpError, McpServer, load_server_configs, default_mcp_files, render_result, tool_name
from mo_harness.storage.event_store import append_event
from mo_harness.storage.execution_store import ExecutionStore
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.tasks.models import JsonObject
from mo_harness.tools.base import ToolResult


def _object(value):
    return JsonObject(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _identity(invocation, server, remote, query):
    if (invocation.tool_name != tool_name(server, remote) or invocation.final_input is None
            or invocation.input_hash != invocation.final_input.sha256):
        raise McpError("原调用缺少可核对的最终输入")
    # 同一逻辑操作在同一服务／工具及最终输入下只有一个键；另一笔有意提交获得新逻辑 ID。
    key = _object({"version": 1, "task_id": invocation.task_id, "logical_operation_id": invocation.logical_operation_id,
                   "server": server, "tool": remote, "input_hash": invocation.input_hash}).sha256
    return {"invocation_id": invocation.invocation_id, "server": server, "tool": remote,
            "query": query, "operation_key": key, "input_hash": invocation.input_hash}


def _event(db, invocation, kind, payload):
    with db.transaction() as connection:
        append_event(connection, event_id=uuid.uuid4().hex, task_id=invocation.task_id,
                     attempt_id=invocation.attempt_id, occurred_at=datetime.now(UTC),
                     event_type=kind, payload=_object(payload))


def _receipt(result, identity):
    # 服务必须原样返回绑定字段及明确状态；不把“查询 HTTP 200”当作原业务已经成功。
    receipt = result.get("structuredContent") if isinstance(result, dict) else None
    if (not isinstance(receipt, dict)
            or any(receipt.get(k) != identity[k] for k in ("operation_key", "input_hash", "tool"))
            or receipt.get("status") not in ("succeeded", "failed", "pending", "not_found")):
        raise McpError("查单凭证与原工具、操作键或输入哈希不符")
    status = receipt["status"]
    data = {"status": status}
    if status in {"succeeded", "failed"}:
        if "result" not in receipt:
            raise McpError("服务已声明终态但没有返回可核对的业务结果")
        data["result_sha256"] = _object({"result": receipt["result"]}).sha256
    return data


async def run_managed_mcp(execution, invocation, tool, ctx):
    server = tool.manager.servers[tool.server]
    identity = None
    if tool.recovery_query:
        identity = _identity(invocation, tool.server, tool.remote_name, tool.recovery_query)
        # 事务先于外部请求提交。进程在任一侧丢失应答时，查单者仍能重建及核对同一身份。
        _event(execution.database, invocation, "mcp_operation_prepared", identity)
    try:
        result = await server.call_tool(tool.remote_name, invocation.final_input.as_dict(), operation=identity)
        if identity:
            confirmed = _receipt(result, identity)
            if (confirmed["status"] not in {"succeeded", "failed"}
                    or bool(result.get("isError")) != (confirmed["status"] == "failed")):
                raise McpError("写入响应尚不能确认最终业务结果")
        return ToolResult(ctx.cap(render_result(result, ctx.scratch)), bool(result.get("isError")))
    except (McpError, ValueError, TypeError, OSError, KeyError) as error:
        # 到服务器途中或返回途中失败时都不能证明外部未执行。普通未声明工具同样禁止自动重试。
        raise McpError("外部 MCP 结果未确认，保留本次调用待核对") from error


async def inspect_operation(database, session_id, task_id, invocation_id):
    from mo_harness.config import config_dir, load_settings
    from mo_harness.runtime.background_config import capture_runtime
    from mo_harness.runtime.loop import default_hook_settings
    from mo_harness.security.hooks import load_registrations
    from mo_harness.security.permissions import Permissions, load_extra_deny
    from mo_harness.tasks.control import _exclusive
    from mo_harness.tasks.service import TaskService

    service = TaskService(database)
    with ExitStack() as stack:
        _exclusive(stack, database)
        task = service.get_task(session_id, task_id)
        call = ExecutionStore(database).get_invocation(invocation_id)
        if (task.status.value != "needs_review" or call is None or call.task_id != task_id
                or call.status.value not in {"running", "unknown"} or call.result_ref is not None
                or call.recovery_capability.value != "external_idempotent"):
            raise TaskStoreError("查单仅接受本会话已停止且待核对任务的未确认幂等调用")
        with database.read() as connection:
            row = connection.execute(
                "SELECT payload_json FROM task_events WHERE task_id=? AND attempt_id=? AND event_type='mcp_operation_prepared' "
                "AND json_extract(payload_json,'$.invocation_id')=?", (task_id, call.attempt_id, invocation_id),
            ).fetchone()
        if row is None:
            raise TaskStoreError("原调用缺少已提交的外部操作凭证")
        original = json.loads(row[0])
        profile = service.get_profile(session_id)
        values = profile.as_dict()
        project = Path(values["requested_cwd"])
        if capture_runtime(project, values["model_id"]) != profile:
            raise TaskStoreError("原会话的配置或工作区已变化，不能按当前端点查单")
        settings = load_settings(config_dir() / "settings.toml")
        configs = load_server_configs([Path(p).expanduser() for p in settings.mcp_files] or default_mcp_files(project))
        config = configs.get(original["server"])
        if (not settings.mcp_enabled or config is None or config.transport != "http"
                or config.operation_queries.get(original["tool"]) != original["query"]):
            raise TaskStoreError("原服务和工具未匹配受信任的按键查单声明")
        identity = _identity(call, config.name, original["tool"], original["query"])
        if original != identity:
            raise TaskStoreError("原调用与已记录的服务身份或操作键不匹配")
        query_name = tool_name(config.name, original["query"])
        permissions = Permissions(settings.permission_mode, project, load_extra_deny(config_dir() / "deny.toml"),
                                  tuple(settings.mcp_allow))
        query_args = {k: identity[k] for k in ("tool", "operation_key", "input_hash")}
        if (permissions.denied(call.tool_name, call.final_input.as_dict())
                or permissions.decide(query_name, query_args, True).verdict != "allow"):
            raise TaskStoreError("当前权限不允许核对这笔服务操作")
        paths = [Path(p).expanduser() for p in settings.hook_settings] or default_hook_settings(project)
        if any(r.event in {"PreToolUse", "PermissionRequest", "PostToolUse"} and r.matches(query_name)
               for r in load_registrations(paths)):
            raise TaskStoreError("此查单工具配置了执行 Hook；只读查单不能绕过或执行这些外部操作")
        audit = {**identity, "actor": getpass.getuser(), "source": "background_cli", "query_id": uuid.uuid4().hex}
        _event(database, call, "mcp_lookup_requested", audit)
    # 只向原配置端点的声明查询工具发送指定键。等待网络时不占用任务库事务及运行锁。
    remote = McpServer(config)
    try:
        reply = await asyncio.wait_for(remote.call_tool(original["query"], query_args), config.timeout)
        if not isinstance(reply, dict) or reply.get("isError"):
            raise McpError("外部查询没有返回已确认的观察结果")
        observed = _receipt(reply, identity)
    except (McpError, TimeoutError, ValueError, TypeError, KeyError) as error:
        _event(database, call, "mcp_lookup_failed", audit)
        raise TaskStoreError("外部查询未得到有效凭证，原任务仍须核对") from error
    finally:
        await remote.close()
    # 此事件仅记录该时刻的外部观察。即使另一个操作者已经结案，也不改原调用、原结果或任务状态。
    _event(database, call, "mcp_lookup_observed", {**audit, **observed})
    return {"task_id": task_id, "invocation_id": invocation_id, "query_id": audit["query_id"], **observed}
