"""本机 SQLite 连接、短事务和版本迁移。

调用方在启动阶段显式 initialize，之后通过 read/transaction 使用连接。
连接只在当前上下文及当前线程使用，不跨 await、不包住外部调用。
"""

from __future__ import annotations

import math
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from mo_harness.storage.diagnostics import record_sqlite_write
from mo_harness.storage.jsonl_io import JsonlWriteError, _locked
from mo_harness.storage.migrations import (
    Migration as Migration,
    MigrationError,
    load_migrations,
)

# 文件身份与 schema 版本分开，避免误把其他应用的数据库当作任务库。
_APPLICATION_ID = 0x4D4F4852


class DatabaseError(RuntimeError):
    """数据库身份、迁移或使用方式不符合约定。"""


# 加载结果仍使用原来的迁移对象与元组，后续执行流程不变。
try:
    _MIGRATIONS = load_migrations()
except MigrationError as error:
    raise DatabaseError("无法加载数据库迁移资源") from error


def _positive_seconds(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DatabaseError(f"{name} 必须是正的有限秒数")
    try:
        seconds = float(value)
    except (ValueError, OverflowError) as error:
        raise DatabaseError(f"{name} 必须是正的有限秒数") from error
    if not math.isfinite(seconds) or seconds <= 0:
        raise DatabaseError(f"{name} 必须是正的有限秒数")
    return seconds

def _validate_migrations() -> None:
    versions = tuple(item.version for item in _MIGRATIONS)
    if not versions or versions != tuple(range(1, len(versions) + 1)):
        raise DatabaseError("迁移版本必须从 1 开始连续递增")

def _history(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    """读取并核验迁移历史；空列表只表示尚未初始化的空数据库。"""
    _validate_migrations()
    application_id = connection.execute("PRAGMA application_id").fetchone()[0]

    if application_id == 0:
        existing = connection.execute(
            "SELECT name FROM sqlite_schema "
            "WHERE name NOT GLOB 'sqlite_*' LIMIT 1"
        ).fetchone()
        if existing is not None:
            raise DatabaseError("数据库已有其他内容，不能自动接管")
        return []

    if application_id != _APPLICATION_ID:
        raise DatabaseError("数据库不属于 MO-Harness")

    try:
        rows = connection.execute(
            "SELECT version, name, checksum "
            "FROM schema_migrations ORDER BY version"
        ).fetchall()
    except sqlite3.Error as error:
        raise DatabaseError("数据库缺少有效的迁移历史") from error

    if not rows:
        raise DatabaseError("数据库身份存在，但迁移历史为空")
    if len(rows) > len(_MIGRATIONS):
        raise DatabaseError("数据库版本高于当前程序，拒绝降级使用")

    for row, migration in zip(rows, _MIGRATIONS):
        actual = (row["version"], row["name"], row["checksum"])
        expected = (migration.version, migration.name, migration.checksum)
        if actual != expected:
            raise DatabaseError("迁移历史与当前程序不一致")

    return rows

def _require_current(connection: sqlite3.Connection) -> None:
    if len(_history(connection)) != len(_MIGRATIONS):
        raise DatabaseError("数据库尚未升级，请先调用 initialize")


class Database:
    def __init__(
        self,
        path: Path,
        *,
        timeout: float = 5.0,
        backup_timeout: float = 30.0,
    ) -> None:
        if str(path) == ":memory:":
            raise DatabaseError("任务库必须使用本机持久文件")
        self.path = Path(path).expanduser().absolute()
        self.timeout = _positive_seconds("timeout", timeout)
        self.backup_timeout = _positive_seconds(
            "backup_timeout", backup_timeout,
        )

    @contextmanager
    def _connection(
        self,
        mode: str,
        *,
        path: Path | None = None,
    ) -> Iterator[sqlite3.Connection]:
        target = self.path if path is None else path
        # as_uri 负责路径转义；mode 由本模块传入固定值。
        connection = sqlite3.connect(
            target.as_uri() + f"?mode={mode}",
            uri=True,
            timeout=self.timeout,
            autocommit=True,
        )
        original: BaseException | None = None

        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise DatabaseError("当前 SQLite 未启用外键约束")

            # 不切换现有数据库的 journal 模式，但拒绝无法满足持久事务的模式。
            journal = connection.execute("PRAGMA journal_mode").fetchone()[0]
            if journal not in {"delete", "truncate", "persist", "wal"}:
                raise DatabaseError("数据库日志模式不支持持久事务")
            connection.execute("PRAGMA synchronous = FULL")

            yield connection

        except BaseException as error:
            original = error
            try:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
            except sqlite3.Error as rollback_error:
                error.add_note(f"事务回滚失败：{rollback_error}")
            raise

        finally:
            try:
                connection.close()
            except sqlite3.Error as close_error:
                if original is None:
                    close_error.add_note(
                        "关闭失败不能据此判断事务未提交，须核对持久记录"
                    )
                    raise
                original.add_note(f"数据库连接关闭失败：{close_error}")

    def initialize(self, *, backup_dir: Path | None = None) -> Path | None:
        """初始化或升级；发生升级备份时返回备份路径。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)

        with ExitStack() as run_locks, self._connection("rwc") as connection:
            # 先取得写事务，再核对版本，避免两个初始化者同时应用迁移。
            connection.execute("BEGIN IMMEDIATE")
            applied = _history(connection)
            current = len(applied)

            if current == len(_MIGRATIONS):
                connection.execute("COMMIT")
                return None

            backup: Path | None = None
            if current:
                if backup_dir is None:
                    raise DatabaseError("升级已有数据库必须指定 backup_dir")
                # 已启动的旧执行者可能正等待模型或审批。持有执行进程锁才可升级，
                # 让旧 Worker 保持可提交，不在其中途改变数据库契约。
                try:
                    for slot in ("supervisor", "worker", "worker.1"):
                        run_locks.enter_context(_locked(self.path.with_name(self.path.name + "." + slot), 0.1))
                except (JsonlWriteError, TimeoutError) as error:
                    raise DatabaseError("后台执行者仍持有运行锁，请待其停止后升级") from error
                # 尚未执行迁移写入；保留写锁期间取得升级前的已提交快照。
                backup = self._backup(
                    Path(backup_dir).expanduser().absolute(),
                    current,
                )
            else:
                connection.execute(
                    """
                    CREATE TABLE schema_migrations (
                                                       version INTEGER PRIMARY KEY CHECK(version >= 1),
                                                       name TEXT NOT NULL,
                                                       checksum TEXT NOT NULL,
                                                       applied_at TEXT NOT NULL
                    )
                    """
                )
                connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")

            # 不使用 executescript；所有迁移语句及历史记录共用当前事务。
            for migration in _MIGRATIONS[current:]:
                for statement in migration.statements:
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO schema_migrations "
                    "(version, name, checksum, applied_at) VALUES (?, ?, ?, ?)",
                    (
                        migration.version,
                        migration.name,
                        migration.checksum,
                        datetime.now(UTC).isoformat(timespec="microseconds"),
                    ),
                )

            connection.execute("COMMIT")
            return backup

    def _backup(self, folder: Path, version: int) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        filename = f"{self.path.name}.schema-{version}-{uuid.uuid4().hex}.sqlite3"
        completed = folder / filename
        partial = folder / (filename + ".partial")

        # 独占创建；失败的中间文件保留 .partial，不能误认为完整备份。
        with partial.open("xb"):
            pass

        deadline = time.monotonic() + self.backup_timeout

        def progress(status: int, remaining: int, total: int) -> None:
            # 截止检查发生在备份进度回调中，不承诺操作系统 I/O 的硬时限。
            if time.monotonic() > deadline:
                raise DatabaseError("数据库备份超过约定等待时间")

        # 不在持有写事务的同一连接上执行 backup。
        # 独立只读连接读取已提交状态；外层写锁阻止其他写入者改变该状态。
        with self._connection("ro") as source:
            with self._connection("rw", path=partial) as destination:
                source.backup(
                    destination,
                    pages=128,
                    progress=progress,
                    sleep=0.05,
                )

        # 两端连接均关闭后再发布完整备份，兼容 Windows 文件句柄规则。
        partial.rename(completed)
        return completed

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """在一致的只读视图中查询；离开上下文前完成结果读取。"""
        with self._connection("ro") as connection:
            connection.execute("BEGIN")
            _require_current(connection)
            yield connection
            connection.execute("ROLLBACK")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """执行短写事务；调用方只提交业务 SQL，不自行结束事务。"""
        started = time.monotonic()
        begin = commit = 0.0
        try:
            with self._connection("rw") as connection:
                boundary = time.monotonic()
                try:
                    connection.execute("BEGIN IMMEDIATE")
                finally:
                    begin = time.monotonic() - boundary
                _require_current(connection)
                yield connection
                boundary = time.monotonic()
                try:
                    connection.execute("COMMIT")
                finally:
                    commit = time.monotonic() - boundary
        except (sqlite3.Error, DatabaseError) as error:
            # 业务拒绝和主动取消各自按原异常处理，不计为 SQLite 故障。
            code = getattr(error, "sqlite_errorname", None) or type(error).__name__
            record_sqlite_write(self.path, time.monotonic() - started, begin, commit, code)
            raise
        else:
            record_sqlite_write(self.path, time.monotonic() - started, begin, commit, None)

    def check_writable(self) -> None:
        """核对当前可取得写锁，不提交业务数据，也不计为业务写入。"""
        with self._connection("rw") as connection:
            _require_current(connection)
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("ROLLBACK")
