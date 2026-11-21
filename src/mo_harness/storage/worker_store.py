"""单任务 Worker 的领取、固定执行权、消耗及取消事实。"""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

from mo_harness.runtime.file_checkpoints import verify_json_artifact
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import append_event
from mo_harness.storage.managed_child_store import mark_review_children_unknown
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.tasks.models import JsonObject, TaskStatus
from mo_harness.tasks.service import TaskService
from mo_harness.tasks.state_machine import task_transition_requirements

LEASE_SECONDS = 60.0

class ExecutionLost(TaskStoreError):
    """固定执行身份或租约已失效；不能通过重读版本继续写入。"""


def _event(connection, task_id, kind, payload, attempt_id=None):
    append_event(
        connection, event_id=uuid.uuid4().hex, task_id=task_id,
        attempt_id=attempt_id, occurred_at=datetime.now(UTC),
        event_type=kind, payload=JsonObject(json.dumps(payload, ensure_ascii=False)),
    )


def _move(connection, task_id, version, source, target, kind, payload, attempt_id=None):
    # 状态表检查迁移形状；本模块各调用处另核验执行或取消事实。
    task_transition_requirements(TaskStatus(source), TaskStatus(target))
    changed = connection.execute(
        "UPDATE tasks SET status = ?, version = version + 1, updated_at = ? "
        "WHERE task_id = ? AND version = ? AND status = ?",
        (target, datetime.now(UTC).isoformat(), task_id, version, source),
    )
    if changed.rowcount != 1:
        raise ExecutionLost("任务版本或状态已变化")
    _event(connection, task_id, kind, payload, attempt_id)
    return version + 1


def request_cancel(database, session_id, task_id, request_key, *, source="background_cli",):
    """持久保存取消意图；排队任务可立即取消，运行任务由 Worker 收敛。"""
    if not isinstance(request_key, str) or not request_key.strip():
        raise TaskStoreError("取消必须指定非空请求键")
    TaskService(database).get_task(session_id, task_id)
    with database.transaction() as connection:
        existing = connection.execute(
            "SELECT * FROM background_cancellations WHERE task_id = ?", (task_id,),
        ).fetchone()
        if existing is not None:
            return dict(existing)
        task = connection.execute(
            "SELECT * FROM tasks WHERE task_id = ?", (task_id,),
        ).fetchone()
        if task["status"] not in {"queued", "running"}:
            raise TaskStoreError("当前入口只取消排队或正在执行的任务")
        stamp = datetime.now(UTC).isoformat()
        actor = getpass.getuser()
        connection.execute(
            "INSERT INTO background_cancellations VALUES (?, ?, ?, ?)",
            (task_id, request_key, actor, stamp),
        )
        _event(connection, task_id, "background_cancel_requested", {
            "request_key": request_key, "requested_by": actor, "source": source,  # 由受信任调用入口固定，不读取客户端自报身份。
        })
        if task["status"] == "queued":
            # 未领取、没有尝试记录的排队任务没有在途执行。
            if connection.execute(
                "SELECT 1 FROM run_attempts WHERE task_id = ?", (task_id,),
            ).fetchone():
                raise TaskStoreError("排队任务已有执行记录，须先核对")
            _move(connection, task_id, task["version"], "queued", "cancelled",
                  "background_cancel_completed", {"before_execution": True})
        return {
            "task_id": task_id, "request_key": request_key,
            "requested_by": actor, "requested_at": stamp,
        }
    

def list_human_approvals(database, session_id, task_id):
    """读取本任务尚无回答的人工审批快照；列出不代表仍可批准。"""
    TaskService(database).get_task(session_id, task_id)
    with database.read() as connection:
        rows = connection.execute(
            "SELECT a.*, i.tool_name FROM approval_requests a "
            "JOIN tool_invocations i USING(invocation_id) "
            "WHERE i.task_id = ? AND a.stage = 'human_approval' "
            "AND a.completed_at IS NULL ORDER BY a.created_at, a.approval_id",
            (task_id,),
        ).fetchall()
    questions = []
    for row in rows:
        snapshot = JsonObject(row["final_input_json"])
        if snapshot.sha256 != row["input_hash"]:
            raise TaskStoreError("审批快照与输入哈希不一致")
        questions.append({
            "approval_id": row["approval_id"],
            "invocation_id": row["invocation_id"],
            "tool_name": row["tool_name"],
            "tool_input": snapshot.as_dict(),
            "input_hash": row["input_hash"],
            "permission_mode": row["permission_mode"],
            "created_at": row["created_at"],
        })
    return questions

def answer_human_approval( database, session_id, task_id, approval_id, allowed, *, source="background_cli",):
    """保存明确回答；不授权工具，不改变任务或调用状态。"""
    if type(allowed) is not bool:
        raise TaskStoreError("人工审批必须明确回答允许或拒绝")
    TaskService(database).get_task(session_id, task_id)
    result = JsonObject(json.dumps({"allowed": allowed}))
    with database.transaction() as connection:
        row = connection.execute(
            "SELECT a.*, i.task_id, i.attempt_id, i.status AS call_status, "
            "i.version AS call_version, i.input_hash AS call_hash, "
            "i.final_input_json AS call_input, t.status AS task_status, "
            "t.version AS actual_task_version, r.token, r.task_version AS owner_version, "
            "r.finished_at, r.lease_until, r.deadline, r.uncertain, "
            "EXISTS(SELECT 1 FROM background_cancellations c "
            "WHERE c.task_id = t.task_id) AS cancel_requested "
            "FROM approval_requests a JOIN tool_invocations i USING(invocation_id) "
            "JOIN tasks t ON t.task_id = i.task_id "
            "LEFT JOIN background_runs r "
            "ON r.task_id = i.task_id AND r.attempt_id = i.attempt_id "
            "WHERE a.approval_id = ? AND i.task_id = ? AND t.session_id = ?",
            (approval_id, task_id, session_id),
        ).fetchone()
        if row is None or row["stage"] != "human_approval":
            raise TaskStoreError("工具人工审批不存在或不属于当前任务")
        snapshot = JsonObject(row["final_input_json"])
        if snapshot.sha256 != row["input_hash"]:
            raise TaskStoreError("审批快照与输入哈希不一致")
        if row["result_json"] is not None:
            # 同一审批的相同回答可以重试；相反回答不能覆盖已经保存的事实。
            if JsonObject(row["result_json"]) != result:
                raise TaskStoreError("该审批已经收到不同回答")
            return {"approval_id": approval_id, "allowed": allowed,
                    "completed_at": row["completed_at"], "created": False}
        now = time.time()
        if (
            row["task_status"] != "running" or row["call_status"] != "proposed"
            or row["call_version"] != row["invocation_version"]
            or row["call_hash"] != row["input_hash"]
            or row["call_input"] is None
            or JsonObject(row["call_input"]) != snapshot
            or row["token"] is None or row["finished_at"] is not None
            or row["owner_version"] != row["actual_task_version"]
            or row["lease_until"] <= now or row["deadline"] <= now
            or row["uncertain"] or row["cancel_requested"]
        ):
            raise TaskStoreError("审批已失效、执行已停止或正在取消，不能回答")
        stamp = datetime.now(UTC).isoformat(timespec="microseconds")
        changed = connection.execute(
            "UPDATE approval_requests SET result_json = ?, completed_at = ? "
            "WHERE approval_id = ? AND result_json IS NULL",
            (result.text, stamp, approval_id),
        )
        if changed.rowcount != 1:
            raise TaskStoreError("审批已由其他回答确认")
        # 与既有完成记录使用同一事实和事件；Worker 后续相同补存为幂等操作。
        _event(connection, task_id, "tool_approval_completed", {
            "approval_id": approval_id,
            "invocation_id": row["invocation_id"],
            "invocation_version": row["invocation_version"],
            "input_hash": row["input_hash"], "stage": "human_approval",
            "answered_by": getpass.getuser(), "source": source,
        }, row["attempt_id"])
    return {"approval_id": approval_id, "allowed": allowed,
            "completed_at": stamp, "created": True}


class WorkerOwner:
    def __init__(self, database, task_id, attempt_id, worker_id, token, version):
        self.database = database
        self.task_id, self.attempt_id = task_id, attempt_id
        self.worker_id, self.token, self.version = worker_id, token, version
        self.local_lease_end = time.monotonic() + LEASE_SECONDS

    @classmethod
    def claim(
        cls,
        database,
        session_id,
        task_id,
        max_requests,
        token_limit,
        seconds,
        *,
        worker_id=None,
    ):
        # 参数是本次显式执行命令的限额，首次领取后持久固定，不清零重领。
        if any(
            type(v) is not int or v <= 0 for v in (max_requests, token_limit, seconds)
        ):
            raise TaskStoreError("执行限额必须为正整数")
        # Supervisor 提供本次启动身份；直接运行 Worker 时仍自行生成。
        # 该身份不替代条件领取、租约、递增 token 或任务版本检查。
        if worker_id is not None and (
            not isinstance(worker_id, str) or not worker_id.strip()
        ):
            raise TaskStoreError("Worker 启动身份必须是非空字符串")
        TaskService(database).get_task(session_id, task_id)
        attempt_id = uuid.uuid4().hex
        worker_id = uuid.uuid4().hex if worker_id is None else worker_id
        now = time.time()
        with database.transaction() as connection:
            task = connection.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            session = connection.execute(
                "SELECT status FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if task["parent_task_id"] is not None:
                raise TaskStoreError("首条 Worker 只执行明确提交的根任务")
            if task["status"] != "queued" or session["status"] != "active":
                raise TaskStoreError("只允许领取 active 会话的 queued 任务")
            if connection.execute(
                "SELECT 1 FROM background_runs WHERE finished_at IS NULL",
            ).fetchone():
                raise TaskStoreError("已有执行或待核对旧实例；不能仅因租约过期另起执行")
            if (
                connection.execute(
                    "SELECT 1 FROM run_attempts WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                or connection.execute(
                    "SELECT 1 FROM background_cancellations WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
            ):
                raise TaskStoreError("任务已有尝试或取消记录，不能当作首次执行")
            connection.execute(
                "INSERT INTO run_attempts VALUES (?, ?, ?)",
                (attempt_id, task_id, datetime.now(UTC).isoformat()),
            )
            version = _move(
                connection,
                task_id,
                task["version"],
                "queued",
                "running",
                "background_worker_claimed",
                {"worker_id": worker_id, "pid": os.getpid()},
                attempt_id,
            )
            cursor = connection.execute(
                "INSERT INTO background_runs "
                "(task_id, attempt_id, worker_id, pid, task_version, lease_until, deadline, "
                "max_requests, token_limit) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task_id,
                    attempt_id,
                    worker_id,
                    os.getpid(),
                    version,
                    now + LEASE_SECONDS,
                    now + seconds,
                    max_requests,
                    token_limit,
                ),
            )
            token = cursor.lastrowid
            _event(
                connection,
                task_id,
                "background_execution_granted",
                {
                    "token": token,
                    "max_requests": max_requests,
                    "token_limit": token_limit,
                    "timeout_seconds": seconds,
                },
                attempt_id,
            )
        return cls(database, task_id, attempt_id, worker_id, token, version)

    def check(self, connection):
        row = connection.execute(
            "SELECT r.*, t.version AS actual_version, t.status AS task_status "
            "FROM background_runs AS r JOIN tasks AS t ON t.task_id = r.task_id "
            "WHERE r.token = ? AND r.task_id = ? AND r.attempt_id = ? AND r.worker_id = ?",
            (self.token, self.task_id, self.attempt_id, self.worker_id),
        ).fetchone()
        if (
            row is None
            or row["finished_at"] is not None
            or row["task_status"] != "running"
            or row["actual_version"] != self.version
            or row["task_version"] != self.version
            or row["lease_until"] <= time.time()
            or self.local_lease_end <= time.monotonic()
        ):
            raise ExecutionLost("Worker 执行权、任务版本或租约已失效")
        return row

    def require(self):
        with self.database.read() as connection:
            self.check(connection)

    def action_check(self):
        # 新活动检查取消、期限和未知事实；已完成结果的保存只检查执行权。
        with self.database.read() as connection:
            row = self.check(connection)
            cancelled = connection.execute(
                "SELECT 1 FROM background_cancellations WHERE task_id = ?",
                (self.task_id,),
            ).fetchone()
            if row["uncertain"]:
                raise ExecutionLost("已有未确认的 Hook 或请求事实，须停止核对")
            if cancelled or row["deadline"] <= time.time():
                raise asyncio.CancelledError("后台任务已请求停止或达到总时限")

    def heartbeat(self):
        with self.database.transaction() as connection:
            self.check(connection)
            connection.execute(
                "UPDATE background_runs SET lease_until = ? WHERE token = ?",
                (time.time() + LEASE_SECONDS, self.token),
            )
            self.check(connection)
        self.local_lease_end = time.monotonic() + LEASE_SECONDS

    def observe_stop(self):
        with self.database.transaction() as connection:
            row = self.check(connection)
            if (
                connection.execute(
                    "SELECT 1 FROM background_cancellations WHERE task_id = ?",
                    (self.task_id,),
                ).fetchone()
                and row["cancel_observed_at"] is None
            ):
                connection.execute(
                    "UPDATE background_runs SET cancel_observed_at = ? WHERE token = ?",
                    (datetime.now(UTC).isoformat(), self.token),
                )
                _event(
                    connection,
                    self.task_id,
                    "background_cancel_observed",
                    {},
                    self.attempt_id,
                )
            self.check(connection)

    def attention(self, name, reason):
        with self.database.transaction() as connection:
            self.check(connection)
            _event(
                connection,
                self.task_id,
                "background_attention_required",
                {"tool_name": name, "reason": reason},
                self.attempt_id,
            )
            self.check(connection)

    def reserve_request(self, tokens):
        self.action_check()
        if type(tokens) is not int or tokens <= 0:
            raise TaskStoreError("模型上下文上限必须为正整数")
        with self.database.transaction() as connection:
            row = self.check(connection)
            if (
                row["requests_used"] >= row["max_requests"]
                or row["tokens_charged"] + tokens > row["token_limit"]
            ):
                raise TaskStoreError("后台模型请求或 Token 额度不足")
            connection.execute(
                "UPDATE background_runs SET requests_used = requests_used + 1, "
                "tokens_charged = tokens_charged + ? WHERE token = ?",
                (tokens, self.token),
            )
            number = row["requests_used"] + 1
            _event(
                connection,
                self.task_id,
                "background_request_reserved",
                {"request_number": number, "reserved_tokens": tokens},
                self.attempt_id,
            )
            self.check(connection)
        return number

    def settle_request(self, number, reserved, used):
        # 缺失用量或请求中断不退还预留；已消耗请求数永不回退。
        with self.database.transaction() as connection:
            self.check(connection)
            if used > reserved:
                connection.execute(
                    "UPDATE background_runs SET uncertain = 1 WHERE token = ?",
                    (self.token,),
                )
            else:
                connection.execute(
                    "UPDATE background_runs SET tokens_charged = tokens_charged - ? WHERE token = ?",
                    (reserved - used, self.token),
                )
            _event(
                connection,
                self.task_id,
                "background_request_usage",
                {"request_number": number, "tokens": used},
                self.attempt_id,
            )
            self.check(connection)

    def hook_started(self, event):
        with self.database.transaction() as connection:
            self.check(connection)
            connection.execute(
                "UPDATE background_runs SET pending_hooks = pending_hooks + 1 WHERE token = ?",
                (self.token,),
            )
            _event(
                connection,
                self.task_id,
                "background_hook_started",
                {"event": event},
                self.attempt_id,
            )
            self.check(connection)

    def hook_finished(self, event, code):
        with self.database.transaction() as connection:
            self.check(connection)
            if code is None:
                connection.execute(
                    "UPDATE background_runs SET uncertain = 1 WHERE token = ?",
                    (self.token,),
                )
            else:
                connection.execute(
                    "UPDATE background_runs SET pending_hooks = pending_hooks - 1 WHERE token = ?",
                    (self.token,),
                )
            _event(
                connection,
                self.task_id,
                "background_hook_returned",
                {"event": event, "exit_code": code},
                self.attempt_id,
            )
            self.check(connection)

    def _has_unsettled_work(self, connection, row):
        # 前置验收和最终收尾共用工具、文件、后置处理及 Hook 的收敛判定。
        pending = connection.execute(
            "SELECT 1 FROM tool_invocations WHERE task_id = ? "
            "AND status NOT IN ('succeeded', 'failed', 'denied', 'cancelled') LIMIT 1",
            (self.task_id,),
        ).fetchone()
        files = connection.execute(
            "SELECT 1 FROM file_checkpoints f JOIN tool_invocations i USING(invocation_id) "
            "WHERE i.task_id = ? AND f.state IN ('prepared', 'restoring') LIMIT 1",
            (self.task_id,),
        ).fetchone()
        post = connection.execute(
            "SELECT 1 FROM tool_invocations i LEFT JOIN posttool_runs p USING(invocation_id) "
            "WHERE i.task_id = ? AND i.status IN ('succeeded', 'failed') "
            "AND p.completed_at IS NULL LIMIT 1",
            (self.task_id,),
        ).fetchone()
        return bool(pending or files or post or row["pending_hooks"] or row["uncertain"])

    def preview_json_completion(self, relative_path, permissions):
        # 这里只读取检查，不跨 Hook await 持有数据库事务。
        self.action_check()
        with self.database.read() as connection:
            row = self.check(connection)
            if self._has_unsettled_work(connection, row):
                return {"passed": False, "reason": "仍有未收敛的工具、文件或 Hook"}
            return verify_json_artifact(
                connection, self.task_id, self.attempt_id, relative_path, permissions,
            )

    def finish(
        self, result, cleanup_ok, *, json_artifact_path=None, permissions=None,
        completion_hook=None,
    ):
        """最终收尾时复查产物并合并完成 Hook 结论。"""
        with self.database.transaction() as connection:
            row = self.check(connection)
            cancelled = connection.execute(
                "SELECT 1 FROM background_cancellations WHERE task_id = ?",
                (self.task_id,),
            ).fetchone()
            uncertain = self._has_unsettled_work(connection, row) or not cleanup_ok
            self.check(connection)
            version = self.version
            if uncertain:
                # 只把本次父尝试仍在运行的子任务转入待核对。
                mark_review_children_unknown(connection, self.task_id, self.attempt_id)
                target = "needs_review"
                review = {"result": result, "cleanup_ok": bool(cleanup_ok)}
                # 在可取得结论时一并记录。未完成的进程事实仍以原 Hook 事件为准。
                if completion_hook is not None:
                    review["completion_hook"] = completion_hook
                version = _move(
                    connection,
                    self.task_id,
                    version,
                    "running",
                    "recovering",
                    "background_recovery_required",
                    {},
                    self.attempt_id,
                )
                _move(
                    connection,
                    self.task_id,
                    version,
                    "recovering",
                    "needs_review",
                    "background_needs_review",
                    review,
                    self.attempt_id,
                )
                # finished_at 保持 NULL，后续 Worker 不能越过未收敛旧执行。
                connection.execute(
                    "UPDATE background_runs SET uncertain = 1, result_json = ? WHERE token = ?",
                    (
                        JsonObject(json.dumps(result, ensure_ascii=False)).text,
                        self.token,
                    ),
                )
            else:
                target = (
                    "cancelled"
                    if cancelled
                    else "paused"
                    if result["reason"] == "done"
                    else "failed"
                )
                version = _move(
                    connection,
                    self.task_id,
                    version,
                    "running",
                    target,
                    "background_turn_finished"
                    if target == "paused"
                    else "background_execution_stopped",
                    result,
                    self.attempt_id,
                )
                stamp = datetime.now(UTC).isoformat()
                connection.execute(
                    "UPDATE background_runs SET result_json = ?, finished_at = ?, "
                    "cancel_observed_at = COALESCE(cancel_observed_at, ?), lease_until = 0 WHERE token = ?",
                    (
                        JsonObject(json.dumps(result, ensure_ascii=False)).text,
                        stamp,
                        stamp if cancelled else None,
                        self.token,
                    ),
                )
                # 仅安全结束的正常轮次可以验收。事件、状态和收尾记录一并提交。
                if target == "paused" and json_artifact_path is not None:
                    evidence = verify_json_artifact(
                        connection, self.task_id, self.attempt_id,
                        json_artifact_path, permissions,
                    )
                    # SessionEnd 可能改变文件。重新核验后才能与 Hook 结论一起落盘。
                    hook = completion_hook or {
                        "status": "not_run", "reason": "任务完成 Hook 尚无结论",
                    }
                    evidence["artifact_passed"] = evidence["passed"]
                    evidence["completion_hook"] = hook
                    if evidence["passed"] and hook["status"] not in {"passed", "not_configured"}:
                        evidence["passed"] = False
                        evidence["reason"] = hook["reason"]
                    if evidence["passed"]:
                        _move(
                            connection, self.task_id, version, "paused", "succeeded",
                            "task_succeeded", evidence, self.attempt_id,
                        )
                        target = "succeeded"
                    else:
                        _event(
                            connection, self.task_id, "background_acceptance_failed",
                            evidence, self.attempt_id,
                        )

            # 终态修改了任务版本，提交前仍按原租约时间及本地时钟拒绝迟到提交。
            if (
                row["lease_until"] <= time.time()
                or self.local_lease_end <= time.monotonic()
            ):
                raise ExecutionLost("结果提交前租约已失效")

        return target


class OwnedDatabase(Database):
    """由固定领取身份绑定的存储视图，覆盖执行器及文件快照的实际事务。"""

    def __init__(self, owner):
        source = owner.database
        super().__init__(
            source.path, timeout=source.timeout,
            backup_timeout=source.backup_timeout,
        )
        self.owner = owner

    @contextmanager
    def read(self):
        with self.owner.database.read() as connection:
            self.owner.check(connection)
            yield connection
            self.owner.check(connection)

    @contextmanager
    def transaction(self):
        with self.owner.database.transaction() as connection:
            # BEGIN IMMEDIATE 后核验，事实／事件／outbox 写完后再核验。
            self.owner.check(connection)
            yield connection
            self.owner.check(connection)
