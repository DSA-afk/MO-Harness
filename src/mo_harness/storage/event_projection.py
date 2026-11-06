"""将已提交任务事件投递为兼容 JSONL system 记录。

文件追加与数据库确认分两步完成，不宣称跨介质原子提交。
本模块不运行任务、模型或工具；失败后只补投日志。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore, OutboxItem
from mo_harness.storage.jsonl_io import append_jsonl


class ProjectionError(RuntimeError):
    """持久事件的文件投递尚未确认完成。"""


class EventProjection:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.events = EventStore(database)

    def _entry(self, item: OutboxItem) -> dict[str, Any]:
        event = item.event

        with self.database.read() as connection:
            task = connection.execute(
                "SELECT session_id FROM tasks WHERE task_id = ?",
                (event.task_id,),
            ).fetchone()
            if task is None:
                raise ProjectionError("投递事件所属任务不存在")
            session_id = task["session_id"]

        # system 记录不会进入 load_messages 恢复的模型消息历史，
        # 也不伪装成 user／assistant 消息或工具结果。
        return {
            "type": "system",
            "subtype": "task_event",
            "content": f"任务事件：{event.event_type}",
            "timestamp": event.occurred_at.isoformat(
                timespec="microseconds",
            ).replace("+00:00", "Z"),
            "sessionId": session_id,
            "event_id": event.event_id,
            "task_event": {
                "task_id": event.task_id,
                "parent_task_id": event.parent_task_id,
                "attempt_id": event.attempt_id,
                "seq": event.seq,
                "event_type": event.event_type,
                "schema_version": event.schema_version,
                "payload": event.payload.as_dict(),
            },
        }

    def _deliver(self, item: OutboxItem) -> bool:
        event_id = item.event.event_id

        try:
            path = Path(item.transcript_path)
            if not path.is_absolute():
                raise ProjectionError("持久投递目标必须使用绝对路径")

            entry = self._entry(item)

            # 查询连接已经退出；文件扫描、等待和同步不占数据库事务。
            # 完整记录已存在时只核对并同步，不重复追加。
            append_jsonl(
                path,
                entry,
                identity=("event_id", event_id),
            )

            # 文件完成同步之后才登记成功。
            # 这里失败时，下次仍按稳定身份核对日志，不重跑业务操作。
            return self.events.mark_delivered(event_id)

        except Exception as error:
            try:
                # 只记录固定错误标识，不将原始异常正文写进 outbox。
                self.events.mark_failed(
                    event_id,
                    error_code="projection_failed",
                )
            except Exception as reporting_error:
                error.add_note(
                    "记录投递失败状态时再次失败："
                    f"{type(reporting_error).__name__}"
                )

            raise ProjectionError(
                f"任务事件投递未确认：{event_id}"
            ) from error

    def project_batch(self, *, limit: int = 100) -> int:
        """处理一批当前最早事件，返回本次新增确认数量。"""
        confirmed = 0

        # 每个任务只取最早待投递事件；不同任务不要求全局 seq。
        for item in self.events.list_pending(limit=limit):
            confirmed += int(self._deliver(item))

        return confirmed

    def flush_task(self, task_id: str, *, through_seq: int) -> int:
        """同步到指定已提交位置；任一失败立即向调用方报告。"""
        confirmed = 0

        while True:
            pending = self.events.pending_for_task(
                task_id,
                through_seq=through_seq,
                limit=100,
            )
            if not pending:
                return confirmed

            # 数据库查询已结束，逐条按任务 seq 投递并确认。
            # 目标位置之后新增的事件不影响本次同步边界。
            for item in pending:
                confirmed += int(self._deliver(item))