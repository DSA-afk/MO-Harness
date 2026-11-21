"""后台会话登记、显式提交与只读观察；不持有执行生命周期。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore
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
        session = self.tasks.get_session(session_id)
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT runtime_json FROM background_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if session is None or row is None:
            raise TaskStoreError("后台会话不存在")
        profile = JsonObject(row["runtime_json"])
        values = _profile_paths(profile)
        expected_path = (
            Path(values["sessions_root"])
            / values["project_slug"]
            / f"{session_id}.jsonl"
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
    ) -> TaskSubmission:
        # 后台命令强制使用请求键；有意再次执行由调用方换新键。
        if not isinstance(request_key, str) or not request_key.strip():
            raise ContractError("后台提交必须指定非空请求键")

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

        self.get_profile(session_id)
        return self.tasks.submit_task(
            session_id, goal, request_key=request_key,
            json_artifact_path=json_artifact_path,
        )

    def get_task(self, session_id: str, task_id: str) -> TaskState:
        self.get_profile(session_id)
        task = self.tasks.get_task(task_id)
        if task is None or task.session_id != session_id:
            raise TaskStoreError("任务不属于指定后台会话")
        return task

    def read_events(
        self,
        session_id: str,
        task_id: str,
        *,
        after_seq: int = 0,
    ) -> tuple[TaskEvent, ...]:
        # 先检查会话归属，再消费既有任务内游标，不自行制造事件副本。
        self.get_task(session_id, task_id)
        return self.events.read_events(task_id, after_seq=after_seq)
