"""来自本机控制台的显式暂停、恢复、人工结案和文件操作。"""
from __future__ import annotations

import getpass
import json
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from mo_harness.runtime.background_config import capture_runtime
from mo_harness.runtime.file_checkpoints import (
    preview_file_checkpoint, rewind_file_checkpoint, rewind_file_selection, reconcile_file_restore,
)
from mo_harness.config import config_dir, load_settings
from mo_harness.security.permissions import Permissions, load_extra_deny
from mo_harness.storage.execution_store import ExecutionStore
from mo_harness.storage.jsonl_io import _locked
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.storage.worker_store import _event, _move
from mo_harness.tasks.service import TaskService


def _exclusive(stack, database):
    # 与 Supervisor、直接 Worker 共用同一锁顺序，持锁期间不能启动另一执行者。
    for suffix in ("supervisor", "worker", "worker.1"):
        path = database.path.with_name(database.path.name + "." + suffix)
        stack.enter_context(_locked(path, 0.2))


def control_task(database, session_id, task_id, action, key, version, note="", *, source):
    if action not in {"pause", "resume", "close_review"} or not key.strip() or version < 1:
        raise TaskStoreError("控制命令缺少有效动作、请求键或任务版本")
    if action == "close_review" and not note.strip():
        raise TaskStoreError("请记录已人工核对的依据及停止执行的原因")
    task = TaskService(database).get_task(session_id, task_id)
    if task.parent_task_id:
        raise TaskStoreError("后台控制只接受根任务")
    with ExitStack() as stack:
        if action == "close_review":
            _exclusive(stack, database)
        with database.transaction() as connection:
            # 相同请求返回当时的回执，过期浏览器操作不能应用到新版本。
            prior = connection.execute(
                "SELECT payload_json FROM task_events WHERE task_id=? AND event_type='background_control' "
                "AND json_extract(payload_json,'$.request_key')=? ORDER BY seq DESC LIMIT 1",
                (task_id, key),
            ).fetchone()
            receipt = {"action": action, "request_key": key, "version": version, "note": note,
                       "task_id": task_id, "actor": getpass.getuser(), "source": source}
            if prior:
                saved = json.loads(prior[0])
                if any(saved[k] != receipt[k] for k in ("action", "version", "note")):
                    raise TaskStoreError("同一控制请求键已绑定不同操作")
                return saved
            row = connection.execute("SELECT status,version FROM tasks WHERE task_id=? AND session_id=?",
                                     (task_id, session_id)).fetchone()
            if row is None or row["version"] != version:
                raise TaskStoreError("任务版本已变化，请刷新状态")
            status = row["status"]
            if action == "pause" and status == "queued":
                _move(connection, task_id, version, status, "paused", "background_paused_before_claim", {})
                status = "paused"
            elif action == "pause" and status in {"running", "waiting_children"}:
                # 保留原版本和租约，Worker 在根任务下一个无在途工具的请求边界观察暂停。
                pass
            elif action == "resume" and status == "paused":
                latest = connection.execute(
                    "SELECT event_type FROM task_events WHERE task_id=? AND event_type IN "
                    "('background_paused_before_claim','background_paused_at_boundary','background_turn_finished') "
                    "ORDER BY seq DESC LIMIT 1", (task_id,),
                ).fetchone()
                if latest is None or latest[0] == "background_turn_finished":
                    raise TaskStoreError("当前轮次已经结束，无待恢复的手动暂停点")
                _move(connection, task_id, version, status, "queued", "background_resume_queued", {})
                status = "queued"
            elif action == "close_review" and status == "needs_review":
                # 人工选择终止，全树保留未知调用及原结果，绝不据此重试工具。
                rows = connection.execute("SELECT task_id,status,version FROM tasks WHERE root_task_id=?",
                                          (task_id,)).fetchall()
                if any(r["status"] in {"running", "recovering", "waiting_children","waiting_approval"} for r in rows):
                    raise TaskStoreError("任务树仍有未收敛执行，请先由 Supervisor 核对")
                now = datetime.now(UTC).isoformat()
                for r in rows:
                    dest = {"needs_review":"failed", "queued":"cancelled","paused":"cancelled"}.get(r["status"])
                    if dest:
                        _move(connection, r["task_id"], r["version"], r["status"], dest,
                              "background_review_closed", receipt)
                connection.execute("UPDATE background_runs SET finished_at=?, lease_until=0 "
                                   "WHERE finished_at IS NULL AND task_id IN "
                                   "(SELECT task_id FROM tasks WHERE root_task_id=?)", (now, task_id))
                status = "failed"
            else:
                raise TaskStoreError(f"当前状态 {status} 不接受 {action}")
            receipt["status"] = status
            _event(connection, task_id, "background_control", receipt)
    return receipt


@contextmanager
def _checkpoint_access(database, session_id, task_id, change):
    service = TaskService(database)
    with ExitStack() as stack:
        if change:
            _exclusive(stack, database)
        task = service.get_task(session_id, task_id)
        if change and task.status.value not in {"paused", "failed", "succeeded", "cancelled"}:
            raise TaskStoreError("只能回退已停止执行且归属清楚的任务")
        profile = service.get_profile(session_id)
        values = profile.as_dict()
        project = Path(values["requested_cwd"])
        if capture_runtime(project, values["model_id"]) != profile:
            raise TaskStoreError("任务配置已变化，请先核对工作区及权限")
        settings = load_settings(config_dir() / "settings.toml")
        permissions = Permissions(settings.permission_mode, project, load_extra_deny(config_dir() / "deny.toml"))
        yield ExecutionStore(database), dict(session_id=session_id, task_id=task_id, permissions=permissions)


def checkpoint_action(database, session_id, task_id, invocation_id, *, restore=False):
    with _checkpoint_access(database, session_id, task_id, restore) as (execution, args):
        operation = rewind_file_checkpoint if restore else preview_file_checkpoint
        return operation(execution, invocation_id, **args)


def selected_checkpoints(database, session_id, task_id, invocation_ids, *, restore=False):
    with _checkpoint_access(database, session_id, task_id, restore) as (execution, args):
        return rewind_file_selection(execution, invocation_ids, **args, restore=restore)


def confirm_restore(database, session_id, task_id, invocation_id, *, started_seq, observed, note, source):
    with _checkpoint_access(database, session_id, task_id, True) as (execution, args):
        return reconcile_file_restore(execution, invocation_id, **args, started_seq=started_seq,
                                      observed=observed, note=note, actor=getpass.getuser(), source=source)
