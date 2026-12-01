"""后台会话登记、显式提交与只读观察；不持有执行生命周期。"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from mo_harness.storage.database import Database
from mo_harness.storage.event_projection import EventProjection, ProjectionError
from mo_harness.storage.event_store import EventStore, load_event_page, validate_event_page
from mo_harness.storage.managed_child_store import MAX_REVIEW_DEPTH
from mo_harness.tasks.acceptance import normalize_spec
from mo_harness.storage.task_store import (
    TaskStore, TaskStoreError, TaskSubmission,
)
from mo_harness.tasks.models import (
    ContractError, JsonObject, SessionRecord, TaskEvent, TaskState,
)


def _profile_paths(profile: JsonObject) -> dict:
    if not isinstance(profile, JsonObject):
        raise ContractError("后台配置身份必须是 JsonObject")
    values = profile.as_dict()
    if type(values.get("schema_version")) is not int or values["schema_version"] != 1:
        raise ContractError("不支持该后台配置身份版本")
    for name in (
        "requested_cwd", "cwd", "sessions_root", "process_cwd",
        "home", "config_dir", "workspace_root",
    ):
        value = values.get(name)
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ContractError("后台配置身份必须保存绝对目录")
    slug = values.get("project_slug")
    if (
        not isinstance(slug, str) or not slug or slug in {".", ".."}
        or "/" in slug or "\\" in slug or ":" in slug
    ):
        raise ContractError("后台配置身份的转录目录名无效")
    model_id = values.get("model_id")
    if not isinstance(model_id, str) or not model_id.strip():
        raise ContractError("后台配置身份缺少模型 ID")
    return values


class TaskService:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.tasks = TaskStore(database)
        self.events = EventStore(database)

    def create_session(self, profile: JsonObject) -> SessionRecord:
        """消费受信任入口采集的身份；登记时不创建转录或启动会话。"""
        values = _profile_paths(profile)
        session_id = str(uuid.uuid4())
        cwd = Path(values["cwd"])
        if (
            not cwd.is_dir()
            or Path(values["requested_cwd"]).resolve(strict=True) != cwd
        ):
            raise TaskStoreError("后台请求目录与真实目录不一致")
        transcript = (
            Path(values["sessions_root"]) / values["project_slug"]
            / f"{session_id}.jsonl"
        )
        now = datetime.now(UTC)
        return self.tasks.create_session(
            SessionRecord(
                session_id=session_id,
                requested_cwd=values["requested_cwd"],
                cwd=values["cwd"],
                transcript_path=str(transcript),
                config_version=profile.sha256,
                created_at=now,
                updated_at=now,
            ),
            background_profile=profile,
        )

    def get_profile(self, session_id: str) -> JsonObject:
        """读取已绑定身份，不重新采集当前配置来覆盖原提交。"""
        with self.tasks.session_view(session_id) as (connection, session):
            return self._read_profile(connection, session)

    def _read_profile(self, connection: sqlite3.Connection, session: SessionRecord | None) -> JsonObject:
        if session is None:
            raise TaskStoreError("后台会话不存在")
        row = connection.execute(
            "SELECT runtime_json FROM background_sessions WHERE session_id = ?",
            (session.session_id,),
        ).fetchone()
        if row is None:
            raise TaskStoreError("后台会话不存在")
        profile = JsonObject(row["runtime_json"])
        values = _profile_paths(profile)
        expected_path = (
            Path(values["sessions_root"])
            / values["project_slug"]
            / f"{session.session_id}.jsonl"
        )
        if (
            profile.sha256 != session.config_version
            or values["requested_cwd"] != session.requested_cwd
            or values["cwd"] != session.cwd
            or str(expected_path) != session.transcript_path
        ):
            raise TaskStoreError("后台配置身份与持久会话不一致")
        return profile

    def submit(
        self,
        session_id: str,
        goal: str,
        *,
        request_key: str,
        json_artifact_path: str | None = None,
        review_sources: tuple[str, ...] = (),
        max_depth: int | None = None,
        allow_child_artifacts: bool = False,
        acceptance_spec: dict | None = None,
        execution_limits: dict | None = None,
    ) -> TaskSubmission:
        # 后台命令强制使用请求键；有意再次执行由调用方换新键。
        if not isinstance(request_key, str) or not request_key.strip():
            raise ContractError("后台提交必须指定非空请求键")

        if json_artifact_path is not None and acceptance_spec is not None:
            raise ContractError("单 JSON 路径和多项验收条件只能选择一种")
        normalized = normalize_spec(acceptance_spec) if acceptance_spec is not None else None
        if json_artifact_path is not None:
            # 两种分隔符统一写入提交事件。实际目录及链接边界由 Worker 复查。
            raw = json_artifact_path.strip().replace("\\", "/")
            path = PurePosixPath(raw)
            if (
                path.is_absolute()
                or ".." in path.parts
                or ":" in raw
                or any(ord(char) < 32 for char in raw)
                or path.suffix.lower() != ".json"
            ):
                raise ContractError("请输入工作区内的相对 .json 文件路径")
            json_artifact_path = path.as_posix()

        if max_depth is not None and (type(max_depth) is not int or not 0 <= max_depth <= MAX_REVIEW_DEPTH):
            raise ContractError(f"后台最大委派深度须在 0 到 {MAX_REVIEW_DEPTH} 之间")
        if type(allow_child_artifacts) is not bool:
            raise ContractError("子任务产物授权必须是明确布尔值")
        # 与提交意图一起持久化。缺省不增加字段，已有请求键的重试仍匹配。
        limits = {} if max_depth is None else {"max_depth": max_depth}
        if execution_limits is not None:
            if (set(execution_limits) != {"max_requests", "token_limit", "timeout"}
                    or any(type(n) is not int or n <= 0 for n in execution_limits.values())):
                raise ContractError("提交的执行限额必须包含正整数请求数、Token 和时限")
            # 工作台提交时登记授权上限，跨浏览器打开同一任务仍能还原原值。
            limits["execution_limits"] = execution_limits
        if allow_child_artifacts:
            limits["allow_child_artifacts"] = True
        self.get_profile(session_id)
        return self.tasks.submit_task(
            session_id, goal, request_key=request_key,
            json_artifact_path=json_artifact_path,
            review_sources=review_sources,
            acceptance_spec=normalized,
            budget=JsonObject(json.dumps(limits)) if limits else None,
        )

    def get_task(self, session_id: str, task_id: str) -> TaskState:
        with self.task_view(session_id, task_id) as (_, task):
            return task

    def save_user_plan(self, session_id, task_id, expected_version, document):
        from mo_harness.tasks.models import TaskStep

        task = self.get_task(session_id, task_id)
        if not isinstance(document, dict) or document.keys() != {"plan", "steps"} or not isinstance(document["steps"], list):
            raise ContractError("计划文件需要 plan 和 steps 数组")
        steps = []
        for item in document["steps"]:
            if (not isinstance(item, dict) or not {"step_id", "description"} <= item.keys()
                    or item.keys() - {"step_id", "description", "depends_on", "version"}
                    or not isinstance(item.get("depends_on", []), list)):
                raise ContractError("步骤需要 step_id、description，可另给 depends_on 数组和 version")
            steps.append(TaskStep(step_id=item["step_id"], task_id=task_id, description=item["description"],
                                  depends_on=tuple(item.get("depends_on", [])), version=item.get("version", 1)))
        # 计划入口只能变更待执行步骤，保留原根预算与委派权限；存储入口再次核验版本和状态。
        return self.tasks.save_plan(task_id, expected_version=expected_version, plan=document["plan"],
                                    budget=task.budget, steps=tuple(steps))

    @contextmanager
    def task_view(self, session_id: str, task_id: str):
        # 先在该快照核验后台配置和任务归属，随后才能读取任务事件与审批正文。
        with self.tasks.session_view(session_id) as (connection, session):
            self._read_profile(connection, session)
            task = self.tasks.get_task(task_id, connection=connection)
            if task is None or task.session_id != session_id:
                raise TaskStoreError("任务不属于指定后台会话")
            yield connection, task

    def read_events(
        self,
        session_id: str,
        task_id: str,
        *,
        after_seq: int = 0,
    ) -> tuple[TaskEvent, ...]:
        # 先检查会话归属，再消费既有任务内游标，不自行制造事件副本。
        with self.task_view(session_id, task_id) as (connection, _):
            validate_event_page(after_seq)
            return load_event_page(connection, task_id, after_seq=after_seq)

    def read_report(self, session_id, task_id):
        from mo_harness.tasks.execution_report import build_report

        # task_view 已核验会话及任务归属，Database.read 保持同一只读快照。
        with self.task_view(session_id, task_id) as (connection, _):
            tasks = [dict(row) for row in connection.execute(
                "WITH RECURSIVE scope(task_id) AS ("
                "SELECT task_id FROM tasks WHERE task_id=? UNION "
                "SELECT t.task_id FROM tasks t JOIN scope s ON t.parent_task_id=s.task_id) "
                "SELECT t.task_id,t.parent_task_id,t.session_id,t.status,s.config_version "
                "FROM tasks t JOIN sessions s USING(session_id) "
                "WHERE t.task_id IN scope ORDER BY t.task_id", (task_id,),
            )]
            ids = [task["task_id"] for task in tasks]
            marks = ",".join("?" for _ in ids)
            runs = [dict(row) for row in connection.execute(
                "SELECT task_id,attempt_id AS execution_attempt_id,worker_id,"
                "requests_used,tokens_charged AS tokens_charged_including_reservations,"
                "uncertain,finished_at FROM background_runs "
                f"WHERE task_id IN ({marks}) ORDER BY token", ids,
            )]
            tools = [dict(row) for row in connection.execute(
                "SELECT task_id,attempt_id AS execution_attempt_id,invocation_id,tool_name,status "
                f"FROM tool_invocations WHERE task_id IN ({marks}) ORDER BY invocation_id", ids,
            )]
            events = [dict(row) for row in connection.execute(
                "SELECT task_id,attempt_id,event_id,event_type,seq,occurred_at,payload_json FROM task_events "
                f"WHERE task_id IN ({marks}) ORDER BY task_id,seq", ids,
            )]
            for event in events:
                event["payload"] = json.loads(event.pop("payload_json"))
        # 释放读事务后计算，不持有数据库连接遍历或执行外部活动。
        return build_report(tasks, runs, tools, events, task_id=task_id)

    def read_audit(self, session_id, task_id, *, child_id=None, after_seq=0):
        # 只投影审计字段，原工具输入、审批正文、自由文本及输出保留在执行记录中。
        with self.task_view(session_id, task_id) as (connection, _):
            validate_event_page(after_seq)
            subject = child_id or task_id
            if subject != task_id and not connection.execute(
                "SELECT 1 FROM tasks WHERE task_id=? AND root_task_id=?", (subject, task_id),
            ).fetchone():
                raise TaskStoreError("审计对象不属于该根任务")
            rows = connection.execute(
                "SELECT e.event_id,e.seq,e.attempt_id,e.occurred_at,e.event_type,e.payload_json,i.tool_name,"
                "i.recovery_capability,i.logical_operation_id "
                "FROM task_events e LEFT JOIN tool_invocations i "
                "ON i.invocation_id=json_extract(e.payload_json,'$.invocation_id') AND i.task_id=e.task_id "
                "WHERE e.task_id=? AND e.seq>? AND (i.invocation_id IS NOT NULL OR e.event_type IN "
                "('background_execution_granted','background_hook_returned','background_cancel_requested')) "
                "ORDER BY e.seq LIMIT 100", (subject, after_seq),
            ).fetchall()
        entries = []
        for row in rows:
            data = json.loads(row["payload_json"])
            entry = {key: row[key] for key in ("event_id", "seq", "attempt_id", "occurred_at", "event_type", "tool_name")}
            if row["recovery_capability"] is not None:
                entry.update(recovery_capability=row["recovery_capability"], logical_operation_id=row["logical_operation_id"])
            # 固定代码写入的身份、布尔结论与引用可共享。其余输入不因出现在 JSON 中自动公开。
            for key in (
                "invocation_id",
                "input_hash",
                "permission_mode",
                "approval_id",
                "approval_ids",
                "allowed",
                "answered_by",
                "requested_by",
                "stage",
                "disposition",
                "verdict",
                "status",
                "result_ref",
                "blocked",
                "request_allowed",
                "command_sha256",
                "exit_code",
                "execution_seconds",
                "execution_error_type",
            ):
                if key in data:
                    entry[key] = data[key]
            if row["event_type"] == "background_execution_granted":
                entry["execution_token"] = data["token"]
            if row["event_type"] == "tool_authorized":
                entry["verdict"] = data.get("decision", {}).get("verdict")
            if data.get("source") in {"background_cli", "background_web"}:
                entry["source"] = data["source"]
            if row["event_type"] in {"mcp_lookup_requested", "mcp_lookup_observed", "mcp_lookup_failed"}:
                entry.update(query_id=data["query_id"], actor=data["actor"])
                if "result_sha256" in data:
                    entry["result_sha256"] = data["result_sha256"]
            if row["event_type"] == "tool_policy_checked":
                matched = re.match(r"操作被强制拒绝规则（([\w.-]+)）拦截", data.get("reason", ""))
                if matched:
                    entry["rule_id"] = matched.group(1)
            entries.append(entry)
        return {"task_id": subject, "events": entries, "next_after_seq": entries[-1]["seq"] if entries else after_seq}

    def sync_log(self, session_id: str, task_id: str) -> int:
        """把本次读取时根任务及子任务已提交的事件补到各自 JSONL。"""
        with self.task_view(session_id, task_id) as (connection, task):
            # 固定每个任务的上限，投递期间产生的新事件由下次消费。
            marks = connection.execute(
                "SELECT e.task_id, MAX(e.seq) AS seq FROM tasks t "
                "JOIN task_events e USING(task_id) JOIN outbox o USING(event_id) "
                "WHERE t.root_task_id = ? AND o.delivered_at IS NULL GROUP BY e.task_id",
                (task.task_id,),
            ).fetchall()
        projection = EventProjection(self.database)
        confirmed = 0
        failures = []
        for row in marks:
            try:
                confirmed += projection.flush_task(row["task_id"], through_seq=row["seq"])
            except ProjectionError as error:
                # 各任务有独立转录；一份文件写不进去时继续处理其他文件。
                failures.append(f"{row['task_id']}（{error}）")
        if failures:
            raise ProjectionError("仍待补投的任务：" + "、".join(failures))
        return confirmed

    def sync_finished_log(self, session_id: str, task_id: str) -> None:
        # 业务已提交；日志失败保留 outbox，重试 sync-log 只补投影。
        try:
            self.sync_log(session_id, task_id)
        except Exception as error:
            logging.getLogger(__name__).warning(
                "任务 %s 的日志尚未同步，可通过 sync-log 补投：%s", task_id, error,
            )
