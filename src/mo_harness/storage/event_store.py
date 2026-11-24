"""持久任务事件和兼容投递的 outbox。

append_event 复用调用方的短写事务，不自行提交。
EventStore 提供读取和投递结果登记，不执行文件写入或任务状态迁移。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from mo_harness.storage.database import Database
from mo_harness.tasks.models import ContractError, JsonObject, TaskEvent

class EventStoreError(RuntimeError):
    """事件归属、事务或投递顺序不符合约定。"""


class EventConflict(EventStoreError):
    """稳定事件 ID 已绑定不同内容。"""


@dataclass(frozen=True, slots=True)
class OutboxItem:
    event: TaskEvent
    transcript_path: str
    attempts: int
    last_error_code: str | None
    session_id: str


def _text(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{name} 必须是非空字符串")


def _limit(value: int) -> None:
    # bool 不能作为整数分页参数，单次读取也不能无限制增长。
    if type(value) is not int or not 1 <= value <= 1000:
        raise ContractError("limit 必须是 1～1000 的整数")


def _event_from_row(row: sqlite3.Row) -> TaskEvent:
    # 已保存的数据仍经过契约检查，不直接返回可变 SQL 行。
    return TaskEvent(
        event_id=row["event_id"],
        task_id=row["task_id"],
        parent_task_id=row["parent_task_id"],
        attempt_id=row["attempt_id"],
        seq=row["seq"],
        occurred_at=datetime.fromisoformat(row["occurred_at"]),
        event_type=row["event_type"],
        payload=JsonObject(row["payload_json"]),
        schema_version=row["schema_version"],
    )


def validate_event_page(after_seq: int, limit: int = 100) -> None:
    _limit(limit)
    if type(after_seq) is not int or after_seq < 0:
        raise ContractError("after_seq 必须是大于等于 0 的整数")


def load_event_page(
    connection: sqlite3.Connection, task_id: str, *, after_seq: int, limit: int = 100,
) -> tuple[TaskEvent, ...]:
    """在调用方核验的任务及游标范围内读取同一快照中的一页事件。"""
    rows = connection.execute(
        "SELECT * FROM task_events WHERE task_id = ? AND seq > ? ORDER BY seq LIMIT ?",
        (task_id, after_seq, limit),
    )
    return tuple(_event_from_row(row) for row in rows)


def append_event(
    connection: sqlite3.Connection,
    *,
    event_id: str,
    task_id: str,
    occurred_at: datetime,
    event_type: str,
    payload: JsonObject,
    attempt_id: str | None = None,
) -> TaskEvent:
    """在 Database.transaction 提供的连接内追加事件和 outbox。

    调用方不能在捕获异常后继续提交业务写入；异常应离开事务上下文，
    由 Database 统一回滚状态、事件及 outbox。
    """
    if not connection.in_transaction:
        raise EventStoreError("追加事件必须处于调用方的写事务内")

    _text("event_id", event_id)
    _text("task_id", task_id)

    task = connection.execute(
        "SELECT parent_task_id FROM tasks WHERE task_id = ?",
        (task_id,),
    ).fetchone()
    if task is None:
        raise EventStoreError("事件所属任务不存在")

    # 只有关联执行尝试的事件才查询尝试表；既有任务事件继续使用 None。
    # 同一事务也能看到刚登记的尝试，不能把其他任务的尝试写入本任务事件。
    if attempt_id is not None:
        _text("attempt_id", attempt_id)
        attempt = connection.execute(
            "SELECT task_id FROM run_attempts WHERE attempt_id = ?",
            (attempt_id,),
        ).fetchone()
        if attempt is None or attempt["task_id"] != task_id:
            raise EventStoreError("事件的执行尝试不属于当前任务")

    existing = connection.execute(
        "SELECT * FROM task_events WHERE event_id = ?",
        (event_id,),
    ).fetchone()

    if existing is None:
        # 调用方已经持有 BEGIN IMMEDIATE 写锁。
        # seq 由当前已提交事实及本事务内的写入分配，不由订阅者生成。
        seq = connection.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 "
            "FROM task_events WHERE task_id = ?",
            (task_id,),
        ).fetchone()[0]
    else:
        seq = existing["seq"]

    event = TaskEvent(
        event_id=event_id,
        task_id=task_id,
        parent_task_id=task["parent_task_id"],
        seq=seq,
        attempt_id=attempt_id,
        occurred_at=occurred_at,
        event_type=event_type,
        payload=payload,
    )

    if existing is not None:
        stored = _event_from_row(existing)
        if stored != event:
            raise EventConflict("事件 ID 已绑定不同内容")

        outbox = connection.execute(
            "SELECT 1 FROM outbox WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        if outbox is None:
            raise EventStoreError("已保存事件缺少 outbox 记录")

        # 相同事件重放不分配新 seq，也不重置已经完成的投递状态。
        return stored

    connection.execute(
        """
        INSERT INTO task_events (
            event_id, task_id, parent_task_id, attempt_id, seq,
            occurred_at, event_type, payload_json, schema_version
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event.event_id,
            event.task_id,
            event.parent_task_id,
            event.attempt_id,
            event.seq,
            event.occurred_at.isoformat(timespec="microseconds"),
            event.event_type,
            event.payload.text,
            event.schema_version,
        ),
    )
    connection.execute(
        "INSERT INTO outbox (event_id) VALUES (?)",
        (event.event_id,),
    )

    # 两次 INSERT 不在这里提交；与前面的任务写入共用外层事务。
    return event


def _delivery_row(
    connection: sqlite3.Connection,
    event_id: str,
) -> sqlite3.Row:
    row = connection.execute(
        """
        SELECT e.task_id, e.seq, o.delivered_at
        FROM task_events AS e
        JOIN outbox AS o ON o.event_id = e.event_id
        WHERE e.event_id = ?
        """,
        (event_id,),
    ).fetchone()
    if row is None:
        raise EventStoreError("事件或 outbox 记录不存在")
    return row

class EventStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def get_event(self, event_id: str) -> TaskEvent | None:
        _text("event_id", event_id)

        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM task_events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
            return None if row is None else _event_from_row(row)

    def read_events(
        self,
        task_id: str,
        *,
        after_seq: int = 0,
        limit: int = 100,
    ) -> tuple[TaskEvent, ...]:
        """读取任务内游标之后的事件，不改变投递状态。"""
        _text("task_id", task_id)
        validate_event_page(after_seq, limit)
        with self.database.read() as connection:
            task = connection.execute(
                "SELECT 1 FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if task is None:
                raise EventStoreError("任务不存在")

            return load_event_page(connection, task_id, after_seq=after_seq, limit=limit)

    def list_pending(self, *, limit: int = 100) -> tuple[OutboxItem, ...]:
        """每个任务只返回最早一条尚未确认投递的事件。"""
        _limit(limit)

        with self.database.read() as connection:
            rows = connection.execute(
                """
                SELECT e.*, o.attempts, o.last_error_code, s.transcript_path, s.session_id
                FROM outbox AS o
                         JOIN task_events AS e ON e.event_id = o.event_id
                         JOIN tasks AS t ON t.task_id = e.task_id
                         JOIN sessions AS s ON s.session_id = t.session_id
                WHERE o.delivered_at IS NULL
                  AND NOT EXISTS (
                    SELECT 1
                    FROM task_events AS earlier
                             JOIN outbox AS pending
                                  ON pending.event_id = earlier.event_id
                    WHERE earlier.task_id = e.task_id
                      AND earlier.seq < e.seq
                      AND pending.delivered_at IS NULL
                )
                ORDER BY e.task_id, e.seq
                    LIMIT ?
                """,
                (limit,),
            ).fetchall()

            return tuple(
                OutboxItem(
                    event=_event_from_row(row),
                    transcript_path=row["transcript_path"],
                    attempts=row["attempts"],
                    last_error_code=row["last_error_code"],
                    session_id=row["session_id"],
                )
                for row in rows
            )

    def mark_delivered(self, event_id: str) -> bool:
        """文件投递方完成核对后登记成功；重复确认返回 False。"""
        return bool(self.mark_delivered_batch((event_id,)))

    def mark_delivered_batch(self, event_ids: tuple[str, ...]) -> int:
        """按文件已同步的顺序，在同一短写事务内确认一页事件。"""
        for event_id in event_ids:
            _text("event_id", event_id)
        with self.database.transaction() as connection:
            stamp = datetime.now(UTC).isoformat(timespec="microseconds")
            confirmed = 0
            for event_id in event_ids:
                current = _delivery_row(connection, event_id)
                if current["delivered_at"] is not None:
                    continue
                earlier = connection.execute(
                    "SELECT 1 FROM task_events e JOIN outbox o USING(event_id) "
                    "WHERE e.task_id = ? AND e.seq < ? AND o.delivered_at IS NULL LIMIT 1",
                    (current["task_id"], current["seq"]),
                ).fetchone()
                if earlier is not None:
                    raise EventStoreError("不能越过尚未完成的较早事件")
                connection.execute(
                    "UPDATE outbox SET attempts = attempts + 1, delivered_at = ?, last_error_code = NULL "
                    "WHERE event_id = ? AND delivered_at IS NULL", (stamp, event_id),
                )
                confirmed += 1
        return confirmed

    def mark_failed(self, event_id: str, *, error_code: str) -> bool:
        """记录一次失败结果，保留待投递状态，不保存原始异常正文。"""
        _text("event_id", event_id)
        if (
            not isinstance(error_code, str)
            or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", error_code) is None
        ):
            raise ContractError("error_code 必须是最多 64 字符的小写错误标识")

        with self.database.transaction() as connection:
            current = _delivery_row(connection, event_id)
            if current["delivered_at"] is not None:
                # 迟到的失败报告不能撤销已经确认完成的投递。
                return False

            connection.execute(
                """
                UPDATE outbox
                SET attempts = attempts + 1, last_error_code = ?
                WHERE event_id = ? AND delivered_at IS NULL
                """,
                (error_code, event_id),
            )

        return True

    def pending_for_task(
            self,
            task_id: str,
            *,
            through_seq: int,
            limit: int = 100,
    ) -> tuple[OutboxItem, ...]:
        """查询指定已提交事件位置之前尚未确认投递的记录。"""
        _text("task_id", task_id)
        _limit(limit)
        if type(through_seq) is not int or through_seq < 0:
            raise ContractError("through_seq 必须是大于等于 0 的整数")

        with self.database.read() as connection:
            if through_seq == 0:
                exists = connection.execute(
                    "SELECT 1 FROM tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
            else:
                # 同步目标必须已经提交，不能把未来位置当作完成证明。
                exists = connection.execute(
                    "SELECT 1 FROM task_events WHERE task_id = ? AND seq = ?",
                    (task_id, through_seq),
                ).fetchone()
            if exists is None:
                raise EventStoreError("任务或要求同步的事件位置不存在")
            rows = connection.execute(
                """
                SELECT e.*, o.attempts, o.last_error_code, s.transcript_path, s.session_id
                FROM task_events AS e
                JOIN outbox AS o ON o.event_id = e.event_id
                JOIN tasks AS t ON t.task_id = e.task_id
                JOIN sessions AS s ON s.session_id = t.session_id
                WHERE e.task_id = ? AND e.seq <= ?
                  AND o.delivered_at IS NULL
                ORDER BY e.seq
                LIMIT ?
                """,
                (task_id, through_seq, limit),
            ).fetchall()
            return tuple(
                OutboxItem(
                    event=_event_from_row(row),
                    transcript_path=row["transcript_path"],
                    attempts=row["attempts"],
                    last_error_code=row["last_error_code"],
                    session_id=row["session_id"],
                )
                for row in rows
            )
