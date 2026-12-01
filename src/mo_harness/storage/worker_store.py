"""单任务 Worker 的领取、固定执行权、消耗及取消事实。"""

from __future__ import annotations

import asyncio
import getpass
import json
import logging
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

from mo_harness.runtime.file_checkpoints import verify_json_artifact
from mo_harness.storage.workflow_store import pairing, pair_scope
from mo_harness.storage.database import Database, DatabaseError
from mo_harness.storage.event_store import EventStoreError, append_event
from mo_harness.storage.managed_child_store import delegation_scope, mark_review_children_unknown
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.tasks.models import JsonObject, TaskStatus
from mo_harness.tasks.acceptance import verify_acceptance
from mo_harness.tasks.service import TaskService
from mo_harness.tasks.state_machine import validate_task_transition
from mo_harness.tools.base import ToolResult

LEASE_SECONDS = 60.0

class ExecutionLost(TaskStoreError):
    """固定执行身份或租约已失效；不能通过重读版本继续写入。"""


class ReviewRequestBlocked(ExecutionLost):
    """同批父任务已转待核对，本次子请求在预算预留前被拒绝。"""


def _event(connection, task_id, kind, payload, attempt_id=None):
    append_event(
        connection, event_id=uuid.uuid4().hex, task_id=task_id,
        attempt_id=attempt_id, occurred_at=datetime.now(UTC),
        event_type=kind, payload=JsonObject(json.dumps(payload, ensure_ascii=False)),
    )


def check_start_limits(budget, max_requests, token_limit, seconds):
    # 新任务的声明是上限。旧 CLI 提交可以在首次启动时给出具体限额。
    declared = budget.get("execution_limits")
    if declared and (max_requests > declared["max_requests"] or token_limit > declared["token_limit"]
                     or seconds > declared["timeout"]):
        raise TaskStoreError("启动限额不能超过任务提交时登记的上限")


def _move(connection, task_id, version, source, target, kind, payload, attempt_id=None):
    # 状态表检查迁移形状；本模块各调用处另核验执行或取消事实。
    validate_task_transition(TaskStatus(source), TaskStatus(target))
    changed = connection.execute(
        "UPDATE tasks SET status = ?, version = version + 1, updated_at = ? "
        "WHERE task_id = ? AND version = ? AND status = ?",
        (target, datetime.now(UTC).isoformat(), task_id, version, source),
    )
    if changed.rowcount != 1:
        raise ExecutionLost("任务版本或状态已变化")
    if source == "running" and target in {"recovering", "cancelled", "failed", "paused"}:
        # 执行者离开时，旧版本的未回答请求随之失效。保留原快照的 unanswered 事实。
        run = connection.execute("SELECT deadline FROM background_runs WHERE task_id = ? AND attempt_id = ?",
                                 (task_id, attempt_id)).fetchone()
        reason = "expired" if run and run["deadline"] <= time.time() else "owner_closed"
        _invalidate_approvals(connection, task_id, reason)
    _event(connection, task_id, kind, payload, attempt_id)
    return version + 1


def review_links(connection, parent_id):
    """按模型调用位置返回本次干净交接的所有委派，也识别旧版单调用断点。"""
    return connection.execute(
        """
        SELECT p.task_id AS parent_id, p.session_id AS parent_session,
               p.status AS parent_status, p.version AS parent_version,
               r.token AS parent_token, r.attempt_id AS parent_attempt, r.result_json,
               i.invocation_id, i.status AS call_status, i.result_ref, i.version AS call_version,
               c.task_id AS child_id, c.session_id AS child_session, c.status AS child_status,
               c.version AS child_version, e.payload_json, m.call_index,
               cr.token AS child_token, cr.finished_at AS child_finished
        FROM tasks p JOIN background_runs r ON r.task_id = p.task_id
        JOIN tool_invocations i ON i.task_id = p.task_id AND i.attempt_id = r.attempt_id
         AND i.invocation_id IN (SELECT value FROM json_each(COALESCE(
               json_extract(r.result_json, '$.invocation_ids'), json_array(json_extract(r.result_json, '$.invocation_id')))))
         AND i.tool_name = 'Task'
        JOIN tool_message_links m ON m.invocation_id = i.invocation_id
        JOIN tasks c ON c.parent_task_id = p.task_id AND c.task_id = 'review-' || i.invocation_id
        JOIN task_events e ON e.task_id = c.task_id AND e.seq = 1 AND e.event_type = 'managed_child_queued'
        LEFT JOIN background_runs cr ON cr.token = (SELECT max(token) FROM background_runs WHERE task_id = c.task_id)
        WHERE p.task_id = ? AND r.finished_at IS NOT NULL
         AND r.uncertain = 0 AND json_extract(r.result_json, '$.reason') = 'waiting_children'
         AND r.token = (SELECT max(token) FROM background_runs WHERE task_id = p.task_id)
        ORDER BY m.call_index
        """, (parent_id,),
    ).fetchall()


def dispatch_links(connection, root_id):
    # 从指定根的已提交等待点进入唯一协调者；它收尾后自然回到根的等待点。
    links = review_links(connection, root_id)
    if len(links) == 1:
        link = links[0]
        if (link["child_status"] in {"waiting_children", "queued"} and link["child_token"] is not None
                and link["call_status"] == "running" and link["parent_status"] == "waiting_children"):
            nested = review_links(connection, link["child_id"])
            if not nested:
                raise TaskStoreError("中间层缺少已提交的等待点")
            return nested
    return links


def review_phase(link):
    if link is None:
        return None
    if (link["parent_status"] == "waiting_children" and link["child_status"] == "queued"
            and link["child_token"] is None and link["call_status"] == "running"):
        return "child"
    if (link["parent_status"] == "queued" and link["child_finished"] is not None
            and link["child_status"] in {"succeeded", "failed"}
            and link["call_status"] == link["child_status"] and link["result_ref"]):
        return "resume"
    return None


def review_slot(links, invocation_id):
    # 和数据库槽位使用相同映射。只剩一条获准委派时仍用原来的 0 号锁。
    if len(links) == 2:
        for link in links:
            if link["invocation_id"] == invocation_id:
                return link["call_index"]
    return 0


def _cancel_requested(connection, task_id):
    # 用户通过根任务取消，子执行在预留模型额度及等待响应时都应观察到。
    return connection.execute(
        "SELECT 1 FROM tasks t JOIN background_cancellations c ON c.task_id = t.root_task_id "
        "WHERE t.task_id = ?", (task_id,),
    ).fetchone()


def review_parent_unknown(connection, child_id, token):
    child = connection.execute(
        "SELECT parent_task_id FROM tasks WHERE task_id = ?", (child_id,),
    ).fetchone()
    if child is None or child["parent_task_id"] is None:
        return
    root_id = child["parent_task_id"]
    links = review_links(connection, root_id)
    link = next((item for item in links if item["child_token"] == token), None)
    if link is not None and link["parent_status"] == "needs_review":
        return  # Worker 已核对同一子槽，Supervisor 退出复核不重复迁移。
    if link is None or link["child_token"] != token or link["parent_status"] != "waiting_children":
        raise ExecutionLost("待核对子执行与父等待关系不符")
    payload = {"invocation_id": link["invocation_id"], "child_task_id": child_id}
    version = _move(connection, root_id, link["parent_version"], "waiting_children", "recovering",
                    "background_child_recovery_required", payload, link["parent_attempt"])
    _move(connection, root_id, version, "recovering", "needs_review",
          "background_child_needs_review", payload, link["parent_attempt"])
    for sibling in links:
        if sibling["child_status"] == "queued":
            _move(connection, sibling["child_id"], sibling["child_version"], "queued", "paused",
                  "managed_child_not_started", payload)
    # 叶子结果未知时，已让槽的协调者及其等待者也需要核对。
    review_parent_unknown(connection, root_id, link["parent_token"])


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
        links = review_links(connection, task_id) if task["status"] in {"queued", "waiting_children", "needs_review"} else []
        # 兄弟先异常退出会把父标为待核对；用户仍须能停止另一条正在运行的请求。
        active_sibling = task["status"] == "needs_review" and any(r["child_status"] == "running" for r in links)
        if task["status"] not in {"queued", "running", "paused", "waiting_children"} and not active_sibling:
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
        _invalidate_approvals(connection, task_id, "cancelled", descendants=True)
        settled_here = False
        if links:
            settled_here = _cancel_review_wait(connection, links)
        elif task["status"] in {"queued", "paused"}:
            # 首次排队或手动暂停的已完成运行段可安全取消；未知槽仍须人工核对。
            active = connection.execute(
                "SELECT 1 FROM background_runs r JOIN tasks t USING(task_id) "
                "WHERE t.root_task_id=? AND r.finished_at IS NULL LIMIT 1", (task_id,),
            ).fetchone()
            resumed = connection.execute(
                "SELECT 1 FROM task_events WHERE task_id=? AND event_type='background_resume_queued' LIMIT 1",
                (task_id,),
            ).fetchone()
            if active or (task["status"] == "queued" and not resumed and connection.execute(
                "SELECT 1 FROM run_attempts WHERE task_id = ?", (task_id,),
            ).fetchone()):
                raise TaskStoreError("排队任务尚有待核对的执行")
            _move(connection, task_id, task["version"], task["status"], "cancelled",
                  "background_cancel_completed", {"before_execution": not bool(connection.execute(
                      "SELECT 1 FROM run_attempts WHERE task_id=? LIMIT 1", (task_id,),
                  ).fetchone())})
            settled_here = True
    # 即时取消没有后续 Worker 收尾，提交取消事实后由此入口补投日志。
    if settled_here:
        TaskService(database).sync_finished_log(session_id, task_id)
    return {"task_id": task_id, "request_key": request_key, "requested_by": actor, "requested_at": stamp}


def _cancel_review_wait(connection, links):
    # 自叶向根关闭没有在途活动的等待点。正在运行的 Worker 自己确认取消及请求状态。
    parent = links[0]
    if parent["parent_status"] not in {"queued", "waiting_children"}:
        return False
    for link in links:
        if link["child_status"] not in {"waiting_children", "queued"}:
            continue
        fresh = link["child_token"] is None
        if fresh:
            _move(connection, link["child_id"], link["child_version"], "queued", "cancelled",
                  "managed_child_cancelled_before_claim", {"invocation_id": link["invocation_id"]})
        else:
            nested = review_links(connection, link["child_id"])
            if not nested or not _cancel_review_wait(connection, nested):
                continue
        # 原调用没有真实结果时记录取消；已完成叶子的 result_ref 由自己的等待点保存。
        changed = connection.execute(
            "UPDATE tool_invocations SET status = 'cancelled', version = version + 1 "
            "WHERE invocation_id = ? AND status = 'running' AND version = ?",
            (link["invocation_id"], link["call_version"]),
        )
        if changed.rowcount != 1:
            raise ExecutionLost("被取消的原工具调用已变化")
        _event(connection, link["parent_id"],
               "tool_cancelled_before_child_claim" if fresh else "tool_cancelled_while_child_waiting",
               {"invocation_id": link["invocation_id"]}, link["parent_attempt"])
    current = review_links(connection, parent["parent_id"])
    if not all(item["child_status"] in {"succeeded", "failed", "cancelled"} for item in current):
        return False
    _finish_cancelled_reviews(connection, parent["parent_id"], parent["parent_version"],
                              parent["parent_status"], current)
    return True


def _finish_cancelled_reviews(connection, task_id, version, status, links):
    # 为每条已确认结果保留取消前未启动 PostToolUse 的可恢复依据。
    confirmed = [{"invocation_id": item["invocation_id"], "result_ref": item["result_ref"]}
                 for item in links if item["result_ref"]]
    payload = dict(confirmed[0]) if len(confirmed) == 1 else {"results": confirmed}
    if not confirmed:
        payload["before_child_claim"] = True
    _move(connection, task_id, version, status, "cancelled", "background_cancel_completed",
          payload, links[0]["parent_attempt"])
    

def _invalidate_approvals(connection, task_id, reason, *, descendants=False):
    rows = connection.execute(
        "SELECT a.approval_id, a.invocation_id, a.input_hash, a.stage, i.task_id, i.attempt_id "
        "FROM approval_requests a JOIN tool_invocations i USING(invocation_id) JOIN tasks t USING(task_id) "
        "WHERE (i.task_id = ? OR (? AND t.root_task_id = ?)) AND a.completed_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = i.task_id "
        "AND e.event_type = 'tool_approval_invalidated' AND json_extract(e.payload_json, '$.approval_id') = a.approval_id)",
        (task_id, descendants, task_id),
    ).fetchall()
    for row in rows:
        _event(connection, row["task_id"], "tool_approval_invalidated", {
            "approval_id": row["approval_id"], "invocation_id": row["invocation_id"], "input_hash": row["input_hash"],
            "stage": row["stage"], "disposition": reason,
        }, row["attempt_id"])


def list_human_approvals(database, session_id, task_id):
    """读取本任务尚无回答的人工审批快照；列出不代表仍可批准。"""
    with TaskService(database).task_view(session_id, task_id) as (connection, _):
        return load_pending_approvals(connection, task_id)


def load_pending_approvals(connection, task_id):
    # 使用调用方已核验任务归属的读视图；每一份待回答的输入仍核对原始哈希。
    rows = connection.execute(
        "SELECT a.*, i.tool_name FROM approval_requests a "
        "JOIN tool_invocations i USING(invocation_id) "
        "JOIN tasks t USING(task_id) WHERE (i.task_id = ? OR t.root_task_id = ?) AND a.stage = 'human_approval' "
        "AND a.completed_at IS NULL AND NOT EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = i.task_id "
        "AND e.event_type = 'tool_approval_invalidated' AND json_extract(e.payload_json, '$.approval_id') = a.approval_id) "
        "ORDER BY a.created_at, a.approval_id",
        (task_id, task_id),
    )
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
            "WHERE c.task_id = t.root_task_id) AS cancel_requested "
            "FROM approval_requests a JOIN tool_invocations i USING(invocation_id) "
            "JOIN tasks t ON t.task_id = i.task_id "
            "JOIN tasks scope ON scope.task_id = ? AND scope.session_id = ? "
            "AND (t.task_id = scope.task_id OR t.root_task_id = scope.task_id) "
            "LEFT JOIN background_runs r "
            "ON r.task_id = i.task_id AND r.attempt_id = i.attempt_id "
            "WHERE a.approval_id = ?",
            (task_id, session_id, approval_id),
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
        _event(connection, row["task_id"], "tool_approval_completed", {
            "approval_id": approval_id,
            "invocation_id": row["invocation_id"],
            "invocation_version": row["invocation_version"],
            "input_hash": row["input_hash"], "stage": "human_approval",
            "answered_by": getpass.getuser(), "source": source, "allowed": allowed,
        }, row["attempt_id"])
    return {"approval_id": approval_id, "allowed": allowed,
            "completed_at": stamp, "created": True}


class WorkerOwner:
    def __init__(self, database, task_id, attempt_id, worker_id, token, version):
        self.database = database
        self.task_id, self.attempt_id = task_id, attempt_id
        self.worker_id, self.token, self.version = worker_id, token, version
        self.local_lease_end = time.monotonic() + LEASE_SECONDS
        self.review = None
        self.resume_checkpoint = None
        self.continuation = None
        self.pause_state = None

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
        phase=None,
        invocation_id=None,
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
        root_id = task_id
        with database.transaction() as connection:
            now = time.time()
            deadline = now + seconds
            used = charged = 0
            link = None
            slot = 0
            group_pair = pairing(connection, task_id) if phase is None else None
            if group_pair:
                slot = group_pair["slot"]
            budget_token = None
            continuation = None
            identity = {"worker_id": worker_id, "pid": os.getpid()}
            kind = "background_worker_claimed"
            if phase is not None:
                links = dispatch_links(connection, root_id)
                link = next((item for item in links if item["invocation_id"] == invocation_id), None)
                if (phase not in {"child", "resume"} or review_phase(link) != phase
                        or (phase == "resume" and not all(review_phase(item) == "resume" for item in links))):
                    raise TaskStoreError("委派已变化或不属于指定根任务")
                child = phase == "child"
                task_id, session_id = link["parent_id"], link["parent_session"]
                paired = len(links) == 2
                prior_token = link["parent_token"] if child or paired else link["child_token"]
                prior = connection.execute(
                    "SELECT * FROM background_runs WHERE token = ? AND finished_at IS NOT NULL "
                    "AND uncertain = 0 AND pending_hooks = 0", (prior_token,),
                ).fetchone()
                if prior is None:
                    raise TaskStoreError("上一段执行尚未安全收尾")
                # 领取新 token，继承真实累计额度和同一绝对截止时间。
                deadline = prior["deadline"]
                max_requests, token_limit = prior["max_requests"], prior["token_limit"]
                used, charged = prior["requests_used"], prior["tokens_charged"]
                identity.update(json.loads(link["payload_json"]))
                identity.update(previous_token=prior_token, parent_attempt_id=link["parent_attempt"])
                if child:
                    task_id, session_id = link["child_id"], link["child_session"]
                    identity["child_attempt_id"] = attempt_id
                    if paired:
                        # 两个子槽记录各自用量，已让槽父行维护这一批共享的累计用量。
                        slot = review_slot(links, invocation_id)
                        budget_token = prior_token
                        used = charged = 0
                kind = "managed_child_started" if child else "background_review_resumed"
            task = connection.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            session = connection.execute(
                "SELECT status FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if task["parent_task_id"] is not None and phase is None:
                raise TaskStoreError("首条 Worker 只执行明确提交的根任务")
            if task["status"] != "queued" or session["status"] != "active":
                raise TaskStoreError("只允许领取 active 会话的 queued 任务")
            if connection.execute(
                "SELECT 1 FROM background_runs WHERE finished_at IS NULL "
                "AND (uncertain=1 OR slot=? OR ((? IS NULL OR budget_token IS NOT ?) "
                "AND (? IS NULL OR task_id<>? OR budget_token IS NOT NULL)))",
                (slot, budget_token, budget_token,
                 group_pair["peer_id"] if group_pair else None, group_pair["peer_id"] if group_pair else None),
            ).fetchone():
                raise TaskStoreError("已有执行或待核对旧实例；不能仅因租约过期另起执行")
            if phase is None:
                previous = connection.execute(
                    "SELECT * FROM background_runs WHERE task_id=? ORDER BY token DESC LIMIT 1", (task_id,),
                ).fetchone()
                if previous is None:
                    check_start_limits(json.loads(task["budget_json"]), max_requests, token_limit, seconds)
                if previous is not None and previous["finished_at"] and not previous["uncertain"]:
                    saved = json.loads(previous["result_json"] or "{}")
                    if saved.get("reason") == "manual_pause":
                        continuation = saved["turn"]
                        # 同一任务接续继承绝对截止时间与累计额度，不能通过反复暂停增加额度。
                        deadline, max_requests, token_limit = previous["deadline"], previous["max_requests"], previous["token_limit"]
                        used, charged = previous["requests_used"], previous["tokens_charged"]
                        kind = "background_continued"
                        identity["parent_attempt_id"] = previous["attempt_id"]
            if (
                (phase != "resume" and continuation is None and connection.execute(
                    "SELECT 1 FROM run_attempts WHERE task_id = ?",
                    (task_id,),
                ).fetchone())
                or _cancel_requested(connection, task_id)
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
                kind,
                identity,
                attempt_id,
            )
            if phase == "child":
                _event(connection, link["parent_id"], "managed_agent_started", identity, link["parent_attempt"])
            cursor = connection.execute(
                "INSERT INTO background_runs "
                "(task_id, attempt_id, worker_id, pid, task_version, lease_until, deadline, "
                "max_requests, token_limit, requests_used, tokens_charged, slot, budget_token) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task_id,
                    attempt_id,
                    worker_id,
                    os.getpid(),
                    version,
                    now + LEASE_SECONDS,
                    deadline,
                    max_requests,
                    token_limit,
                    used,
                    charged,
                    slot,
                    budget_token,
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
                    "timeout_seconds": max(0, deadline - now),
                    "deadline": deadline,
                },
                attempt_id,
            )
            # 恢复中间层时，内侧断点用于接回复核，外侧原调用用于向根交付。
            outer = link if phase == "child" else None
            if phase == "resume" and task["parent_task_id"] is not None:
                outer = next((item for item in review_links(connection, task["parent_task_id"])
                              if item["child_id"] == task_id and item["child_token"] == token
                              and item["call_status"] == "running"), None)
                if outer is None:
                    raise TaskStoreError("中间层缺少仍在等待的上级委派")
            depth, max_depth, agent = delegation_scope(connection, task_id)
            root_budget = connection.execute("SELECT budget_json FROM tasks WHERE task_id = ?", (root_id,)).fetchone()[0]
            scope = pair_scope(connection, task_id) if group_pair else None
        owner = cls(database, task_id, attempt_id, worker_id, token, version)
        owner.continuation = continuation
        owner.workflow_scope = scope
        owner.review = dict(outer) if outer is not None else None
        owner.depth, owner.max_depth, owner.agent = depth, max_depth, agent
        owner.allow_child_artifacts = json.loads(root_budget).get("allow_child_artifacts") is True
        if phase == "resume":
            owner.resume_checkpoint = json.loads(link["result_json"])
        return owner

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
            cancelled = _cancel_requested(connection, self.task_id)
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

    def record_model_observation(self, payload):
        # 起始、首增量、首正文和终态供运行中报告读取；拦截仍单独记录。
        # 只保存结构化指标，正文和工具参数不进入观测事件。
        if payload.get("phase") not in {
            "started", "first_delta", "first_content", "finished", "blocked",
        }:
            return
        fields = (
            "phase", "request_id", "attempt_id", "attempt", "model", "kind",
            "status", "error_code", "error_boundary", "error_type", "cause_type",
            "http_status", "stream_stage", "first_delta_seconds",
            "first_content_seconds", "duration_seconds", "request_elapsed_seconds",
            "prompt_tokens", "completion_tokens", "cached_tokens", "finish_reasons",
            "observation_errors", "preparation_seconds", "estimated_prompt_tokens",
            "retry_count", "chunks_received", "circuit",
        )
        data = {key: payload[key] for key in fields if key in payload}
        with self.database.transaction() as connection:
            self.check(connection)
            _event(
                connection, self.task_id, "background_model_request",
                data, self.attempt_id,
            )
            self.check(connection)

    def record_resource_sample(self, payload):
        # 只保存当前执行者的观测；取消后允许收尾采样，但不延长租约或授权新活动。
        with self.database.transaction() as connection:
            self.check(connection)
            _event(
                connection, self.task_id, "background_resource_sample",
                {**payload, "worker_id": self.worker_id, "worker_pid": os.getpid()},
                self.attempt_id,
            )
            self.check(connection)

    def record_stage_observation(self, stage, observation_id, *, finished=False, duration=None):
        # 诊断失败不改变执行；单独使用短锁等待，且仍检查本次执行权。
        try:
            with Database(self.database.path, timeout=0.02).transaction() as connection:
                self.check(connection)
                data = {"stage": stage, "observation_id": observation_id}
                if finished:
                    data["duration_seconds"] = duration
                kind = "background_stage_finished" if finished else "background_stage_started"
                _event(connection, self.task_id, kind, data, self.attempt_id)
                self.check(connection)
        except (DatabaseError, EventStoreError, ExecutionLost, OSError, sqlite3.Error) as error:
            logging.getLogger(__name__).warning("后台阶段观测未保存：%s", type(error).__name__)

    def observe_stop(self):
        with self.database.transaction() as connection:
            row = self.check(connection)
            if (
                _cancel_requested(connection, self.task_id)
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
            if _cancel_requested(connection, self.task_id) or row["deadline"] <= time.time():
                raise asyncio.CancelledError("模型请求预留前已取消或超时")
            ledger = row
            if row["budget_token"] is not None:
                # BEGIN IMMEDIATE 串行判定并扣减；任一子请求都不能花掉兄弟的预留。
                ledger = connection.execute(
                    "SELECT r.*, t.status AS parent_status FROM background_runs r JOIN tasks t USING(task_id) "
                    "WHERE r.token = ?", (row["budget_token"],),
                ).fetchone()
                if ledger["parent_status"] == "needs_review":
                    raise ReviewRequestBlocked("父任务已转待核对，本次子模型请求未发出。")
                if ledger["parent_status"] != "waiting_children" or connection.execute(
                    "SELECT 1 FROM background_runs WHERE budget_token = ? AND uncertain = 1",
                    (row["budget_token"],),
                ).fetchone():
                    raise ExecutionLost("父任务或同批子请求已有未知事实")
            if (
                ledger["requests_used"] >= ledger["max_requests"]
                or ledger["tokens_charged"] + tokens > ledger["token_limit"]
            ):
                raise TaskStoreError("后台模型请求或 Token 额度不足")
            connection.execute(
                "UPDATE background_runs SET requests_used = requests_used + 1, "
                "tokens_charged = tokens_charged + ? WHERE token IN (?, ?)",
                (tokens, self.token, row["budget_token"]),
            )
            number = ledger["requests_used"] + 1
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
            row = self.check(connection)
            if used > reserved:
                connection.execute(
                    "UPDATE background_runs SET uncertain = 1 WHERE token = ?",
                    (self.token,),
                )
            else:
                connection.execute(
                    "UPDATE background_runs SET tokens_charged = tokens_charged - ? WHERE token IN (?, ?)",
                    (reserved - used, self.token, row["budget_token"]),
                )
            _event(
                connection,
                self.task_id,
                "background_request_usage",
                {"request_number": number, "tokens": used},
                self.attempt_id,
            )
            self.check(connection)

    def pause_requested(self):
        if self.depth:
            return False
        with self.database.read() as connection:
            self.check(connection)
            command = connection.execute(
                "SELECT json_extract(payload_json,'$.action') FROM task_events WHERE task_id=? "
                "AND event_type='background_control' ORDER BY seq DESC LIMIT 1", (self.task_id,),
            ).fetchone()
            return bool(command and command[0] == "pause")

    def hook_started(self, event, *, observation_id=None):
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
                {"event": event, **({"observation_id": observation_id} if observation_id else {})},
                self.attempt_id,
            )
            self.check(connection)

    def hook_finished(self, event, code, *, command_sha256=None, observation_id=None):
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
                {"event": event, "exit_code": code, **({"command_sha256": command_sha256} if command_sha256 else {}),
                 **({"observation_id": observation_id} if observation_id else {})},
                self.attempt_id,
            )
            self.check(connection)

    def _has_unsettled_work(self, connection, row, *, waiting_calls=()):
        # 前置验收和最终收尾共用工具、文件、后置处理及 Hook 的收敛判定。
        pending = connection.execute(
            "SELECT 1 FROM tool_invocations WHERE task_id = ? "
            "AND status NOT IN ('succeeded', 'failed', 'denied', 'cancelled') "
            "AND invocation_id NOT IN (SELECT value FROM json_each(?)) LIMIT 1",
            (self.task_id, json.dumps(list(waiting_calls))),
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

    def yield_review(self, waiting, cleanup_ok):
        """进程资源收敛且每个委派均已持久登记后，一次让出父槽。"""
        if not cleanup_ok:
            return False
        with self.database.transaction() as connection:
            row = self.check(connection)
            state = waiting.turn_state
            ids = list(waiting.calls.values())
            use_ids = state["tool_use_ids"]
            queued = connection.execute(
                "SELECT c.task_id, i.invocation_id, m.tool_use_id, m.call_index "
                "FROM tool_invocations i JOIN tasks p USING(task_id) "
                "JOIN tasks c ON c.parent_task_id = p.task_id AND c.task_id = 'review-' || i.invocation_id "
                "JOIN tool_message_links m USING(invocation_id) "
                "JOIN task_events e ON e.task_id = c.task_id AND e.seq = 1 "
                "AND e.event_type = 'managed_child_queued' "
                "WHERE i.invocation_id IN (SELECT value FROM json_each(?)) AND i.task_id = ? AND i.attempt_id = ? "
                "AND i.tool_name = 'Task' AND i.status = 'running' AND i.result_ref IS NULL "
                "AND i.version = json_extract(e.payload_json, '$.running_version') "
                "AND i.input_hash = json_extract(e.payload_json, '$.input_hash') "
                "AND c.status = 'queued' AND m.session_id = p.session_id "
                "AND m.assistant_uuid = ? "
                "AND NOT EXISTS (SELECT 1 FROM run_attempts a WHERE a.task_id = c.task_id) ORDER BY m.call_index",
                (json.dumps(ids), self.task_id, self.attempt_id, state["assistant_uuid"]),
            ).fetchall()
            if (not 1 <= len(use_ids) <= 2 or not ids or [r["invocation_id"] for r in queued] != ids
                    or any(r["call_index"] >= len(use_ids) or use_ids[r["call_index"]] != r["tool_use_id"]
                           or waiting.calls.get(r["tool_use_id"]) != r["invocation_id"] for r in queued)
                    or _cancel_requested(connection, self.task_id)
                    or row["deadline"] <= time.time()
                    or self._has_unsettled_work(connection, row, waiting_calls=ids)):
                return False
            checkpoint = {"reason": "waiting_children", "invocation_id": waiting.invocation_id,
                          "invocation_ids": ids, "turn": state}
            _move(connection, self.task_id, self.version, "running", "waiting_children",
                  "background_waiting_children",
                  {"invocation_id": waiting.invocation_id, "child_task_id": queued[0]["task_id"],
                   "child_task_ids": [r["task_id"] for r in queued],
                   "worker_id": self.worker_id, "token": self.token}, self.attempt_id)
            connection.execute(
                "UPDATE background_runs SET finished_at = ?, lease_until = 0, result_json = ? "
                "WHERE token = ?",
                (datetime.now(UTC).isoformat(), json.dumps(checkpoint, ensure_ascii=False), self.token),
            )
            self._check_commit_lease(row)
        return True

    def finish_review_child(self, original, result, *, permissions=None, completion_hook=None):
        from mo_harness.storage.execution_store import ExecutionStore

        # 原父工具结果、子终态、子关槽和父唤醒共享一次事务。
        with self.database.transaction() as connection:
            row = self.check(connection)
            links = review_links(connection, original.task_id)
            link = next((r for r in links if r["invocation_id"] == original.invocation_id), None)
            if (link is None or link["parent_status"] not in {"waiting_children", "needs_review"}
                    or link["child_token"] != self.token or link["child_status"] != "running"
                    or link["invocation_id"] != original.invocation_id
                    or self._has_unsettled_work(connection, row)):
                raise ExecutionLost("子结果与当前等待关系或执行权不匹配")
            cancelled = bool(_cancel_requested(connection, self.task_id))
            if self.agent in {"coordinator", "writer"}:
                # 只汇总这个子任务自己的请求；串行槽的计数含已让槽祖先，不能直接用它报用量。
                uses = connection.execute(
                    "SELECT count(*) FILTER (WHERE event_type = 'background_request_reserved') AS requests, "
                    "count(*) FILTER (WHERE event_type = 'background_request_usage') AS settled, "
                    "sum(json_extract(payload_json, '$.tokens')) AS tokens FROM task_events WHERE task_id = ? "
                    "AND event_type IN ('background_request_reserved', 'background_request_usage')", (self.task_id,),
                ).fetchone()
                data = json.loads(result.content)
                data["usage"] = {"requests": uses["requests"], "total_tokens": (
                    uses["tokens"] if uses["settled"] == uses["requests"] else None
                )}
                if self.agent == "writer":
                    # 清理完成后重新验收。引用只能由已确认的受控写入生成，模型不能提供路径或哈希。
                    evidence = verify_json_artifact(connection, self.task_id, self.attempt_id, "result.json", permissions)
                    hook = completion_hook or {"status": "not_run", "reason": "任务完成 Hook 尚无结论"}
                    evidence["completion_hook"] = hook
                    if evidence["passed"]:
                        root_path = connection.execute(
                            "SELECT s.cwd FROM tasks t JOIN sessions s USING(session_id) WHERE t.task_id = ?",
                            (original.task_id,),
                        ).fetchone()[0]
                        relative = (permissions.project / "result.json").relative_to(root_path).as_posix()
                        data["artifact_refs"] = [{"path": relative, "ref": evidence["artifact_ref"],
                                                  "sha256": evidence["sha256"]}]
                    if data["status"] == "succeeded" and (
                        cancelled or not evidence["passed"] or hook["status"] not in {"passed", "not_configured"}
                    ):
                        data.update(status="failed", summary=(
                            "根任务已请求取消" if cancelled else evidence.get("reason") or hook.get("reason")
                            or "产物验收失败"
                        ))
                    _event(connection, self.task_id, "child_artifact_checked", evidence, self.attempt_id)
                result = ToolResult(json.dumps(data, ensure_ascii=False), data["status"] != "succeeded")
            completed = ExecutionStore(self.database)._record_tool_result_in(connection, original, result)
            payload = {"invocation_id": original.invocation_id, "result_ref": completed.result_ref,
                       "child_task_id": self.task_id, "child_attempt_id": self.attempt_id}
            stamp = datetime.now(UTC).isoformat()
            connection.execute(
                "UPDATE background_runs SET finished_at = ?, lease_until = 0, result_json = ?, "
                "cancel_observed_at = COALESCE(cancel_observed_at, ?) WHERE token = ?",
                (stamp, json.dumps(payload), stamp if cancelled else None, self.token),
            )
            # 已确认的结果立即提交。只有最后一条在同一事务跨过汇合点时才唤醒父轮。
            links = review_links(connection, original.task_id)
            target = link["parent_status"]
            if target == "waiting_children" and all(
                r["child_status"] in {"succeeded", "failed", "cancelled"} for r in links
            ):
                if cancelled:
                    root = connection.execute("SELECT root_task_id FROM tasks WHERE task_id = ?",
                                              (self.task_id,)).fetchone()[0]
                    _cancel_review_wait(connection, review_links(connection, root))
                    target = connection.execute("SELECT status FROM tasks WHERE task_id = ?",
                                                (original.task_id,)).fetchone()[0]
                else:
                    target = "queued"
                    _move(connection, original.task_id, link["parent_version"], "waiting_children", target,
                          "background_child_ready", payload, original.attempt_id)
            self._check_commit_lease(row)
        return target

    def _check_commit_lease(self, row):
        # 关槽已改变任务版本，提交前再按原租约和本地时钟检查。
        if row["lease_until"] <= time.time() or self.local_lease_end <= time.monotonic():
            raise ExecutionLost("结果提交前租约已失效")

    def preview_json_completion(self, relative_path, permissions, *, acceptance_spec=None):
        # 这里只读取检查，不跨 Hook await 持有数据库事务。
        self.action_check()
        with self.database.read() as connection:
            row = self.check(connection)
            if self._has_unsettled_work(connection, row):
                return {"passed": False, "reason": "仍有未收敛的工具、文件或 Hook"}
            return verify_acceptance(
                connection, self.task_id, self.attempt_id, relative_path, acceptance_spec, permissions, preview=True,
            )

    def finish(
        self, result, cleanup_ok, *, json_artifact_path=None, permissions=None,
        completion_hook=None, acceptance_spec=None,
    ):
        """最终收尾时复查产物并合并完成 Hook 结论。"""
        with self.database.transaction() as connection:
            row = self.check(connection)
            cancelled = _cancel_requested(connection, self.task_id)
            uncertain = self._has_unsettled_work(connection, row) or not cleanup_ok
            self.check(connection)
            version = self.version
            rejected_fork = result["reason"] == "fork_snapshot_rejected"
            if uncertain or rejected_fork:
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
                review_parent_unknown(connection, self.task_id, self.token)
                # 子任务继承父请求计数；只查本次子尝试的预留事实。父子仍待人工核对，
                # 仅在清理成功、没有待收敛工作且本次没有发起请求时关闭执行槽。
                release_slot = (
                    rejected_fork and not uncertain and self.review is not None
                    and self.review["child_id"] == self.task_id
                    and connection.execute(
                        "SELECT 1 FROM task_events WHERE task_id = ? AND attempt_id = ? "
                        "AND event_type = 'background_request_reserved' LIMIT 1",
                        (self.task_id, self.attempt_id),
                    ).fetchone() is None
                )
                connection.execute(
                    "UPDATE background_runs SET uncertain = ?, result_json = ?, "
                    "finished_at = ?, lease_until = ? WHERE token = ?",
                    (
                        int(not release_slot), JsonObject(json.dumps(result, ensure_ascii=False)).text,
                        datetime.now(UTC).isoformat() if release_slot else None,
                        0 if release_slot else row["lease_until"],
                        self.token,
                    ),
                )
            else:
                target = (
                    "cancelled"
                    if cancelled
                    else "paused"
                    if result["reason"] in {"done", "manual_pause"}
                    else "failed"
                )
                version = _move(
                    connection,
                    self.task_id,
                    version,
                    "running",
                    target,
                    "background_paused_at_boundary" if target == "paused" and self.pause_state is not None else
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
                        JsonObject(json.dumps({**result, **({"turn": self.pause_state} if self.pause_state else {})}, ensure_ascii=False)).text,
                        stamp,
                        stamp if cancelled else None,
                        self.token,
                    ),
                )
                # 仅安全结束的正常轮次可以验收。事件、状态和收尾记录一并提交。
                if target == "paused" and result["reason"] == "done" and (json_artifact_path is not None or acceptance_spec is not None):
                    evidence = verify_acceptance(
                        connection, self.task_id, self.attempt_id,
                        json_artifact_path, acceptance_spec, permissions,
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
            self._check_commit_lease(row)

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
