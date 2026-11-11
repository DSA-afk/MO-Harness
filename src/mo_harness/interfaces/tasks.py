"""显式后台任务命令；提交和观察进程退出不表示取消任务。"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from mo_harness.config import ConfigError
from mo_harness.storage.database import Database, DatabaseError
from mo_harness.storage.event_store import EventStoreError
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.tasks.models import ContractError, TaskState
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

    for name in ("status", "events"):
        command = commands.add_parser(name, help="查询持久任务事实")
        command.add_argument("task_id")
        command.add_argument("--session", required=True)
        if name == "events":
            command.add_argument("--after-seq", type=int, default=0)
    return parser.parse_args(argv)

def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        database = Database(args.db)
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
                )
                output = {"created": submitted.created, "task": _task_view(submitted.task)}
            elif args.command == "status":
                output = _task_view(service.get_task(args.session, args.task_id))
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
        EventStoreError, OSError, sqlite3.Error,
    ) as error:
        print(f"mo-harness tasks: {error}", file=sys.stderr)
        return error.code if isinstance(error, ConfigError) else 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())