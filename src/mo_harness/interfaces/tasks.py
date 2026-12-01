"""显式后台任务命令；提交和观察进程退出不表示取消任务。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from contextlib import ExitStack
from pathlib import Path

from mo_harness.config import ConfigError
from mo_harness.tasks.control import checkpoint_action, control_task, selected_checkpoints, confirm_restore
from mo_harness.storage.execution_store import ExecutionStoreError
from mo_harness.storage.jsonl_io import JsonlWriteError
from mo_harness.storage.database import Database, DatabaseError
from mo_harness.storage.diagnostics import observe_process
from mo_harness.storage.event_projection import ProjectionError
from mo_harness.storage.event_store import EventStoreError
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.storage.work_state import read_work_state
from mo_harness.tasks.models import ContractError, JsonObject, TaskState
from mo_harness.tasks.service import TaskService


def _task_view(task: TaskState) -> dict:
    return {
        "task_id": task.task_id,
        "session_id": task.session_id,
        "status": task.status.value,
        "version": task.version,
        "goal": task.goal,
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MO-Harness 后台任务")
    parser.add_argument("--db", type=Path, required=True, help="本机任务库")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="显式初始化或备份升级任务库")

    new_session = commands.add_parser("new-session", help="登记后台会话")
    new_session.add_argument("--cwd", type=Path, default=Path.cwd())
    new_session.add_argument("--model", help="模型 ID；默认读取当前配置")

    submit = commands.add_parser("submit", help="明确提交后台任务")
    submit.add_argument("--session", required=True)
    submit.add_argument("--request-key", required=True)
    submit.add_argument("-p", "--prompt", required=True, help="任务正文；- 从 stdin 读取")
    submit.add_argument("--max-depth", type=int, help="最大子任务深度，根为 0，默认 2")
    submit.add_argument("--allow-child-artifacts", action="store_true",
                        help="允许 writer 在各自的任务目录交付 result.json")
    submit.add_argument("--acceptance", type=Path, help="读取指定 UTF-8 JSON 文件中的验收条件")
    submit.add_argument(
        "--review-source", action="append", default=[], metavar="SOURCE",
        help="允许 Fork 复核引用的原文，可重复：dialogue 或 Read:文件路径（按最终参数精确匹配）",
    )

    plan = commands.add_parser("save-plan", help="保存排队任务的计划与步骤")
    plan.add_argument("task_id")
    plan.add_argument("--session", required=True)
    plan.add_argument("--version", type=int, required=True)
    plan.add_argument("--file", type=Path, required=True, help="UTF-8 JSON，含 plan 与 steps")
    inspect = commands.add_parser("inspect-mcp", help="只查询已登记幂等 MCP 调用的外部结果")
    inspect.add_argument("task_id")
    inspect.add_argument("--session", required=True)
    inspect.add_argument("--invocation", required=True)
    for name in ("status", "events", "sync-log", "report"):
        help_text = "补投本任务及子任务已提交的 JSONL 日志" if name == "sync-log" else "查询持久任务事实"
        command = commands.add_parser(name, help=help_text)
        command.add_argument("task_id")
        command.add_argument("--session", required=True)
        if name == "events":
            command.add_argument("--after-seq", type=int, default=0)
    for name in ("preview-files", "rewind-files", "reconcile-file"):
        command = commands.add_parser(name)
        command.add_argument("task_id")
        command.add_argument("--session", required=True)
        if name == "reconcile-file":
            command.add_argument("--invocation", required=True)
            command.add_argument("--started-seq", type=int, required=True)
            command.add_argument("--observed", choices=("written", "restored"), required=True)
            command.add_argument("--note", required=True, help="人工核对现场的依据")
        else:
            command.add_argument("--invocation", action="append", required=True, help="调用 ID，可重复传入")
    for name in ("pause", "resume", "close-review", "preview-file", "rewind-file"):
        command = commands.add_parser(name)
        command.add_argument("task_id")
        command.add_argument("--session", required=True)
        if name.endswith("file"):
            command.add_argument("--invocation", required=True, help="受控写入的调用 ID")
        else:
            command.add_argument("--request-key", required=True)
            command.add_argument("--version", type=int, required=True)
            if name == "close-review":
                command.add_argument("--note", required=True, help="人工确认停止及副作用核对依据")
    return parser.parse_args(argv)

def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    diagnostics = ExitStack()
    try:
        database = Database(args.db)
        if args.command not in {"init", "status", "events", "report", "preview-file", "preview-files"}:
            # CLI 写入也进入同一个本地事务观察窗口。纯查询保留只读边界。
            diagnostics.enter_context(observe_process(database.path, "cli", periodic=False))
        if args.command == "init":
            # 只有显式 init 才创建或升级数据库；查询不触发迁移。
            backup = database.initialize(backup_dir=database.path.parent / "backups")
            output = {"database": str(database.path), "backup": str(backup) if backup else None}
        else:
            service = TaskService(database)
            if args.command == "new-session":
                # 延迟导入运行时；只查询任务时无需装配 Session 或 Provider。
                from mo_harness.runtime.background_config import capture_runtime

                session = service.create_session(capture_runtime(args.cwd, args.model))
                output = {
                    "session_id": session.session_id,
                    "cwd": session.cwd,
                    "transcript_path": session.transcript_path,
                    "config_version": session.config_version,
                }
            elif args.command == "submit":
                prompt = sys.stdin.read() if args.prompt == "-" else args.prompt
                submitted = service.submit(
                    args.session, prompt, request_key=args.request_key,
                    review_sources=tuple(args.review_source),
                    max_depth=args.max_depth,
                    allow_child_artifacts=args.allow_child_artifacts,
                    acceptance_spec=JsonObject(args.acceptance.read_text(encoding="utf-8")).as_dict() if args.acceptance else None,
                )
                output = {"created": submitted.created, "task": _task_view(submitted.task)}
            elif args.command in {"pause", "resume", "close-review"}:
                output = control_task(database, args.session, args.task_id, args.command.replace("-", "_"),
                                      args.request_key, args.version, getattr(args, "note", ""), source="background_cli")
            elif args.command in {"preview-file", "rewind-file"}:
                output = checkpoint_action(database, args.session, args.task_id, args.invocation,
                                           restore=args.command == "rewind-file")
            elif args.command in {"preview-files", "rewind-files"}:
                output = selected_checkpoints(database, args.session, args.task_id, args.invocation,
                                              restore=args.command == "rewind-files")
            elif args.command == "reconcile-file":
                output = confirm_restore(database, args.session, args.task_id, args.invocation,
                                         started_seq=args.started_seq, observed=args.observed,
                                         note=args.note, source="background_cli")
            elif args.command == "inspect-mcp":
                from mo_harness.runtime.mcp_operations import inspect_operation
                output = asyncio.run(inspect_operation(database, args.session, args.task_id, args.invocation))
            elif args.command == "save-plan":
                updated = service.save_user_plan(args.session, args.task_id, args.version,
                                                  JsonObject(args.file.read_text(encoding="utf-8")).as_dict())
                output = _task_view(updated)
            elif args.command == "report":
                output = service.read_report(args.session, args.task_id)
            elif args.command == "status":
                with service.task_view(args.session, args.task_id) as (connection, task):
                    output = {**_task_view(task), "work_state": read_work_state(connection, task.task_id)}
            elif args.command == "sync-log":
                confirmed = service.sync_log(args.session, args.task_id)
                output = {"task_id": args.task_id, "confirmed": confirmed}
            else:
                events = service.read_events(
                    args.session, args.task_id, after_seq=args.after_seq,
                )
                output = {
                    "task_id": args.task_id,
                    "events": [
                        {
                            "event_id": event.event_id,
                            "seq": event.seq,
                            "attempt_id": event.attempt_id,
                            "event_type": event.event_type,
                            "occurred_at": event.occurred_at.isoformat(),
                            "payload": event.payload.as_dict(),
                        }
                        for event in events
                    ],
                    "next_after_seq": events[-1].seq if events else args.after_seq,
                }
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except (
        ConfigError, ContractError, DatabaseError, TaskStoreError,
        EventStoreError, ExecutionStoreError, JsonlWriteError, ProjectionError, OSError, sqlite3.Error,
    ) as error:
        print(f"mo-harness tasks: {error}", file=sys.stderr)
        return error.code if isinstance(error, ConfigError) else 1
    except KeyboardInterrupt:
        return 130
    finally:
        diagnostics.close()


if __name__ == "__main__":
    raise SystemExit(main())
