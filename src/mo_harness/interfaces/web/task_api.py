"""后台任务 HTTP 消费入口；独立执行仍由既有 Supervisor/Worker 持有。"""

from __future__ import annotations


import hashlib
import hmac
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from mo_harness.config import ConfigError
from mo_harness.runtime.background_config import capture_runtime
from mo_harness.storage.database import Database, DatabaseError
from mo_harness.storage.event_store import EventStoreError, load_event_page
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.storage.worker_store import (
    answer_human_approval,
    list_human_approvals,
    load_pending_approvals,
    request_cancel,
)
from mo_harness.tasks.models import ContractError, TaskEvent, TaskState
from mo_harness.tasks.service import TaskService
from mo_harness.tasks.supervisor import start
from mo_harness.tasks.control import checkpoint_action, control_task
from mo_harness.storage.execution_store import ExecutionStoreError
from mo_harness.storage.jsonl_io import JsonlWriteError


class Payload(BaseModel):
    # 拒绝字符串布尔值、隐式数字转换及额外字段，避免静默误解控制请求。
    model_config = ConfigDict(strict=True, extra="forbid")


class Submission(Payload):
    goal: str = Field(min_length=1)
    request_key: str = Field(min_length=1)
    # 可选的用户声明路径，提交接口只传递条件。
    json_artifact_path: str | None = None
    allow_child_artifacts: bool = False
    acceptance_spec: dict | None = None


class Limits(Payload):
    # 启动必须明确给出限额；沿用现有单任务 Supervisor 的参数含义。
    max_requests: int = Field(gt=0)
    token_limit: int = Field(gt=0)
    timeout: int = Field(gt=0)


class Cancellation(Payload):
    request_key: str = Field(min_length=1)


class Control(Cancellation):
    version: int = Field(ge=1)
    note: str = Field(default="", max_length=2000)


class ApprovalAnswer(Payload):
    allowed: bool


def task_view(task: TaskState) -> dict:
    # 返回已提交的任务状态；paused 仍是单轮结束，不转换为业务成功。
    return {
        "task_id": task.task_id,
        "session_id": task.session_id,
        "status": task.status.value,
        "version": task.version,
        "goal": task.goal,
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
    }


def event_page(rows: tuple[TaskEvent, ...], after_seq: int) -> dict:
    # 空页沿用传入游标；按数据库顺序逐条交付，不跳过尚未展示的事件。
    return {
        "events": [
            {
                "event_id": event.event_id,
                "task_id": event.task_id,
                "seq": event.seq,
                "attempt_id": event.attempt_id,
                "event_type": event.event_type,
                "occurred_at": event.occurred_at.isoformat(),
                "payload": event.payload.as_dict(),
            }
            for event in rows
        ],
        "next_after_seq": rows[-1].seq if rows else after_seq,
    }


@contextmanager
def api_errors():
    # 只翻译本入口涉及的错误；存储事务仍由原实现回滚和提交。
    try:
        yield
    except (ConfigError, ContractError) as error:
        raise HTTPException(400, str(error)) from error
    except (TaskStoreError, ExecutionStoreError, JsonlWriteError, TimeoutError) as error:
        raise HTTPException(409, str(error)) from error
    except (DatabaseError, EventStoreError, sqlite3.Error, OSError) as error:
        # 不把底层文件路径或数据库异常正文返回客户端。
        # 响应失败不能证明操作未发生，客户端须先查询原任务事实。
        raise HTTPException(
            503, "后台存储或启动失败，请先查询原任务事实再决定是否重试",
        ) from error


def background_router(
    database: Database,
    *,
    cwd: Path,
    model_id: str,
    token: str,
    origins: set[str],
) -> APIRouter:
    # 只读探测现有库；创建和升级仅在用户明确点击启用后发生，路径不接受 HTTP 覆盖。
    enabled = False
    if database.path.exists():
        try:
            with database.read():
                enabled = True
        except (DatabaseError, sqlite3.Error, OSError):
            pass  # 原库保持不动，启用入口继续按既有身份与备份规则处理。
    service = TaskService(database)

    def authorize(request: Request, response: Response) -> None:
        # 外层继续使用原 HostGuard；HTTP 也必须校验 Origin 和本次令牌。
        # 无 Origin 的本机脚本仍需 Bearer 凭证，不从查询参数接收令牌。
        origin = request.headers.get("origin")
        offered = request.headers.get("authorization", "")
        if (
            origin is not None and origin not in origins
        ) or not hmac.compare_digest(
            offered.encode(), f"Bearer {token}".encode(),
        ):
            raise HTTPException(403, "后台任务访问凭证或来源无效")
        response.headers["Cache-Control"] = "no-store"
        # 未启用时只允许读取上下文或明确启用，不能创建会话、提交或启动执行。
        if not enabled and request.url.path not in {
            "/api/background/context", "/api/background/enable",
        }:
            raise HTTPException(503, "后台运行尚未启用，请先在页面点击“启用后台运行”")

    router = APIRouter(
        prefix="/api/background",
        dependencies=[Depends(authorize)],
    )
    task_path = "/sessions/{session_id}/tasks/{task_id}"

    @router.post("/sessions", status_code=201)
    def new_session():
        with api_errors():
            # 登记新的后台身份，不接管 Web Tab 的 Session 或转录。
            # 按既有后台 CLI 规则读取磁盘配置，不继承标签页临时权限覆盖。
            profile = capture_runtime(cwd, model_id)
            session = service.create_session(profile)
            return {
                "session_id": session.session_id,
                "cwd": session.cwd,
                "model_id": model_id,
                "config_version": session.config_version,
            }

    @router.get("/context")
    def context():
        # 只读页面配置，不创建会话；摘要仅用于区分浏览器本地引用。
        return {
            "enabled": enabled,
            "database_key": hashlib.sha256(str(database.path).encode()).hexdigest(),
            "cwd": str(cwd.resolve()),
            "model_id": model_id,
        }

    @router.post("/enable")
    def enable(body: Payload):
        nonlocal enabled
        with api_errors():
            if not enabled:
                # 显式初始化复用原事务、身份核对及升级备份；重复点击不重复创建任务。
                database.initialize(backup_dir=database.path.parent / "backups")
                enabled = True
            return context()

    @router.post("/sessions/{session_id}/tasks")
    def submit(session_id: str, body: Submission, response: Response):
        with api_errors():
            submitted = service.submit(
                session_id,
                body.goal,
                request_key=body.request_key,
                json_artifact_path=body.json_artifact_path,
                allow_child_artifacts=body.allow_child_artifacts,
                acceptance_spec=body.acceptance_spec,
            )
            # 重试沿用原请求键；相同键不同正文由原存储返回冲突。
            response.status_code = 201 if submitted.created else 200
            return {
                "created": submitted.created,
                "task": task_view(submitted.task),
            }

    @router.get("/tasks")
    def task_list(offset: int = Query(default=0, ge=0)):
        # 仅列出工作台当前目录和模型下登记的根任务。调用者通过分页读取较早记录。
        with api_errors(), database.read() as connection:
            rows = connection.execute(
                "SELECT t.task_id,t.session_id,t.goal,t.status,t.version "
                "FROM tasks t JOIN background_sessions b USING(session_id) "
                "WHERE t.parent_task_id IS NULL AND json_extract(b.runtime_json,'$.cwd')=? "
                "AND json_extract(b.runtime_json,'$.model_id')=? ORDER BY t.created_at DESC,t.task_id "
                "LIMIT 51 OFFSET ?", (str(cwd.resolve()), model_id, offset),
            ).fetchall()
            return {"tasks": [dict(row) for row in rows[:50]], "more": len(rows) > 50}

    @router.get(task_path + "/artifacts")
    def artifacts(session_id: str, task_id: str):
        with api_errors(), service.task_view(session_id, task_id) as (connection, _):
            rows = connection.execute(
                "SELECT f.invocation_id,f.state,f.written_hash AS sha256,f.size_bytes "
                "FROM file_checkpoints f JOIN tool_invocations i USING(invocation_id) "
                "WHERE i.task_id=? ORDER BY f.seq DESC", (task_id,),
            ).fetchall()
            return {"artifacts": [dict(row) for row in rows]}

    @router.post(task_path + "/rewinds/{invocation_id}/preview")
    def preview(session_id: str, task_id: str, invocation_id: str, body: Payload):
        with api_errors():
            return checkpoint_action(database, session_id, task_id, invocation_id)

    @router.post(task_path + "/rewinds/{invocation_id}")
    def rewind(session_id: str, task_id: str, invocation_id: str, body: Payload):
        with api_errors():
            return checkpoint_action(database, session_id, task_id, invocation_id, restore=True)

    @router.get(task_path)
    def status(session_id: str, task_id: str):
        with api_errors():
            return task_view(service.get_task(session_id, task_id))

    @router.get(task_path + "/snapshot")
    def snapshot(session_id: str, task_id: str, after_seq: int = Query(default=0, ge=0)):
        with api_errors():
            # 终态和最终事件在同一次轮询中可见；事务只覆盖这一页的数据库读取。
            with service.task_view(session_id, task_id) as (connection, task):
                rows = load_event_page(connection, task_id, after_seq=after_seq)
                pending = load_pending_approvals(connection, task_id)
                children = connection.execute(
                    "SELECT task_id,parent_task_id,status FROM tasks WHERE root_task_id=? "
                    "AND parent_task_id IS NOT NULL ORDER BY created_at,task_id", (task_id,),
                ).fetchall()
                last = connection.execute(
                    "SELECT event_type FROM task_events WHERE task_id=? AND event_type IN "
                    "('background_paused_before_claim','background_paused_at_boundary','background_turn_finished') "
                    "ORDER BY seq DESC LIMIT 1", (task_id,),
                ).fetchone()
            return {"task": task_view(task), "approvals": pending, "children": [dict(c) for c in children],
                    "resumable": bool(task.status.value == "paused" and last and last[0] != "background_turn_finished"),
                    **event_page(rows, after_seq)}

    @router.post(task_path + "/start", status_code=202)
    def launch(session_id: str, task_id: str, body: Limits):
        with api_errors():
            # start 内部核对 queued 和会话归属，再启动独立 Supervisor。
            # HTTP 只返回启动请求回执，不等待模型、不声明领取或执行成功。
            return start(database, SimpleNamespace(
                session=session_id,
                task_id=task_id,
                max_requests=body.max_requests,
                token_limit=body.token_limit,
                timeout=body.timeout,
            ))

    @router.get(task_path + "/events")
    def events(
        session_id: str,
        task_id: str,
        after_seq: int = Query(default=0, ge=0),
    ):
        with api_errors():
            # 沿用任务内持久游标和原有每页上限；断线后从最后 seq 补读。
            rows = service.read_events(
                session_id, task_id, after_seq=after_seq,
            )
            return {"task_id": task_id, **event_page(rows, after_seq)}

    @router.post(task_path + "/cancel", status_code=202)
    def cancel(session_id: str, task_id: str, body: Cancellation):
        with api_errors():
            # 返回的是持久取消意图；是否完成收尾仍查询任务及事件。
            return request_cancel(
                database, session_id, task_id, body.request_key,
                source="background_web",
            )

    @router.post(task_path + "/control/{action}")
    def control(session_id: str, task_id: str, action: str, body: Control):
        with api_errors():
            return control_task(database, session_id, task_id, action, body.request_key,
                                body.version, body.note, source="background_web")

    @router.get(task_path + "/approvals")
    def approvals(session_id: str, task_id: str):
        with api_errors():
            return {
                "task_id": task_id,
                "approvals": list_human_approvals(
                    database, session_id, task_id,
                ),
            }

    @router.post(task_path + "/approvals/{approval_id}")
    def answer(
        session_id: str,
        task_id: str,
        approval_id: str,
        body: ApprovalAnswer,
    ):
        with api_errors():
            # 只保存绑定原审批 ID 的明确回答；执行器仍复核当前权限。
            return answer_human_approval(
                database, session_id, task_id, approval_id, body.allowed,
                source="background_web",
            )

    return router
