"""V2-02 SQLite 边界：本地临时库，不接入任务运行时或真实数据。"""

from __future__ import annotations

import sqlite3

import pytest

from mo_harness.storage import database as module
from mo_harness.storage.database import Database, DatabaseError, Migration


def insert_session(connection, session_id="session"):
    connection.execute(
        """INSERT INTO sessions (
            session_id, requested_cwd, cwd, transcript_path, config_version,
            created_at, updated_at, status, schema_version
        ) VALUES (?, 'D:/entry', 'D:/actual', 'fixture.jsonl', 'config-1',
                  '2026-11-04T00:00:00+00:00', '2026-11-04T00:00:00+00:00',
                  'active', 1)""",
        (session_id,),
    )


def insert_task(connection, **changes):
    # 固定有效样本；每个约束用例只改变它声明的字段。
    values = dict(
        task_id="task", session_id="session", root_task_id="task",
        parent_task_id=None, goal="检查数据库", status="queued", version=1,
        plan="", budget_json="{}", created_at="2026-11-04T00:00:00+00:00",
        updated_at="2026-11-04T00:00:00+00:00", schema_version=1,
        client_request_key=None, request_hash=None,
    )
    values.update(changes)
    connection.execute(
        f"INSERT INTO tasks ({', '.join(values)}) "
        f"VALUES ({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )


@pytest.fixture
def database(tmp_path):
    result = Database(tmp_path / "任务库 #1.sqlite3")
    result.initialize()
    return result


def table_names(connection):
    return {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table'"
    )}


def test_review_slot_upgrade_preserves_unknown_legacy_worker(tmp_path, monkeypatch):
    database = Database(tmp_path / "v10-slot.sqlite3")
    with monkeypatch.context() as legacy:
        legacy.setattr(module, "_MIGRATIONS", module._MIGRATIONS[:10])
        database.initialize()
        with database.transaction() as connection:
            insert_session(connection)
            insert_task(connection, status="needs_review")
            connection.execute("INSERT INTO run_attempts VALUES ('old', 'task', '2026-11-24')")
            connection.execute(
                "INSERT INTO background_runs(task_id, attempt_id, worker_id, pid, task_version, lease_until, "
                "deadline, max_requests, token_limit, uncertain) VALUES ('task','old','old',1,1,0,1,4,1000,1)"
            )
    backup = database.initialize(backup_dir=tmp_path / "backups")
    assert backup.is_file()
    with database.transaction() as connection:
        row = connection.execute("SELECT token, slot, budget_token, uncertain, finished_at FROM background_runs").fetchone()
        assert tuple(row) == (1, 0, None, 1, None)
        connection.execute("INSERT INTO run_attempts VALUES ('new', 'task', '2026-11-24')")
        with pytest.raises(sqlite3.IntegrityError, match="incompatible active background slot"):
            connection.execute(
                "INSERT INTO background_runs(task_id, attempt_id, worker_id, pid, task_version, lease_until, "
                "deadline, max_requests, token_limit, slot, budget_token) "
                "VALUES ('task','new','new',2,1,10,20,4,1000,1,1)"
            )


def test_upgrade_refuses_live_worker_lock(tmp_path, monkeypatch):
    from mo_harness.storage.jsonl_io import _locked

    database = Database(tmp_path / "upgrade.db")
    with monkeypatch.context() as old:
        old.setattr(module, "_MIGRATIONS", module._MIGRATIONS[:11])
        database.initialize()
    backups = tmp_path / "backups"
    with _locked(database.path.with_name("upgrade.db.worker"), 1):
        with pytest.raises(DatabaseError, match="持有运行锁"):
            database.initialize(backup_dir=backups)
    assert not backups.exists()
    backup = database.initialize(backup_dir=backups)
    with sqlite3.connect(backup) as saved:
        assert saved.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 11


def test_initialize_reopen_and_commit_with_escaped_path(tmp_path):
    path = tmp_path / "子目录" / "任务库 #1.sqlite3"
    database = Database(path)
    assert database.initialize() is None
    with database.transaction() as connection:
        assert connection.in_transaction
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA synchronous").fetchone()[0] == 2
        insert_session(connection)
        insert_task(connection, client_request_key="request", request_hash="a" * 64)
        connection.execute(
            """INSERT INTO task_steps VALUES (
                'step', 'task', '检查提交', '[]', '[]', 'pending', 1, 1
            )"""
        )
    reopened = Database(path)
    assert reopened.initialize() is None
    with reopened.read() as connection:
        assert table_names(connection) == {
            "schema_migrations", "sessions", "tasks", "task_steps",
            "task_events", "outbox",
            "run_attempts", "tool_invocations",
            "approval_requests",
            "tool_results",
            "posttool_runs",
            "tool_message_links",
            "file_checkpoints",
        }
        assert connection.execute("SELECT goal FROM tasks").fetchone()[0] == "检查数据库"
        assert connection.execute("SELECT task_id FROM task_steps").fetchone()[0] == "task"
        history = connection.execute("SELECT * FROM schema_migrations").fetchone()
        assert (history["version"], history["name"], history["checksum"]) == (
            1, module._MIGRATIONS[0].name, module._MIGRATIONS[0].checksum,
        )
        assert connection.execute("PRAGMA application_id").fetchone()[0] == module._APPLICATION_ID
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


@pytest.mark.parametrize("error_type", [RuntimeError, KeyboardInterrupt])
def test_transaction_rolls_back_rows_and_ddl_on_base_exception(database, error_type):
    with pytest.raises(error_type):
        with database.transaction() as connection:
            insert_session(connection)
            insert_task(connection)
            connection.execute("CREATE TABLE must_rollback (value TEXT)")
            raise error_type("模拟事务中断")
    with database.read() as connection:
        assert connection.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
        assert "must_rollback" not in table_names(connection)
    # 失败上下文已释放锁，下一短事务仍能提交。
    with database.transaction() as connection:
        insert_session(connection)


def test_read_is_readonly_and_missing_file_is_not_created(tmp_path, database):
    with database.read() as connection:
        assert connection.in_transaction
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            insert_session(connection)
    missing = Database(tmp_path / "missing.sqlite3")
    for context in (missing.read, missing.transaction):
        with pytest.raises(sqlite3.OperationalError):
            with context():
                pytest.fail("未初始化库不能进入业务上下文")
    assert not missing.path.exists()


@pytest.mark.parametrize("changes", [
    {"session_id": "missing"},
    {"root_task_id": "missing", "parent_task_id": "missing"},
    {"parent_task_id": "task"},
    {"root_task_id": "different"},
    {"status": "invented"},
    {"version": 0},
    {"version": 1.5},
    {"budget_json": "[]"},
    {"budget_json": "{broken"},
    {"schema_version": 2},
    {"client_request_key": "request"},
    {"request_hash": "a" * 64},
    {"client_request_key": "   ", "request_hash": "a" * 64},
    {"client_request_key": "request", "request_hash": "A" * 64},
    {"client_request_key": "request", "request_hash": "a" * 63},
])
def test_task_database_constraints_roll_back_entire_transaction(database, changes):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as connection:
            insert_session(connection)
            insert_task(connection, **changes)
    with database.read() as connection:
        assert connection.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0


def test_request_key_is_unique_per_session_across_connections(database):
    with database.transaction() as connection:
        insert_session(connection)
        insert_session(connection, "other-session")
        insert_task(connection, client_request_key="request", request_hash="a" * 64)
    second = Database(database.path)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        with second.transaction() as connection:
            insert_task(connection, task_id="duplicate", root_task_id="duplicate",
                        client_request_key="request", request_hash="a" * 64)
    with second.transaction() as connection:
        insert_task(connection, task_id="other", root_task_id="other",
                    session_id="other-session", client_request_key="request",
                    request_hash="a" * 64)
        # 无请求键的独立任务允许重复目标，不按工具或目标文本永久去重。
        insert_task(connection, task_id="no-key-1", root_task_id="no-key-1")
        insert_task(connection, task_id="no-key-2", root_task_id="no-key-2")
    with database.read() as connection:
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 4


@pytest.mark.parametrize("statement", [
    "UPDATE sessions SET message_seq = -1",
    "UPDATE sessions SET source_message_seq = 0",
    "UPDATE sessions SET parent_session_id = 'missing'",
    "UPDATE sessions SET status = 'running'",
    "UPDATE task_steps SET task_id = 'missing'",
    "UPDATE task_steps SET status = 'queued'",
    "UPDATE task_steps SET version = 0",
    "UPDATE task_steps SET depends_on_json = '{}'",
    "UPDATE task_steps SET evidence_refs_json = '{broken'",
])
def test_session_and_step_constraints(database, statement):
    with database.transaction() as connection:
        insert_session(connection)
        insert_task(connection)
        connection.execute(
            "INSERT INTO task_steps VALUES ('step', 'task', '检查', '[]', '[]', 'pending', 1, 1)"
        )
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as connection:
            connection.execute(statement)


@pytest.mark.parametrize("setup, message", [
    ("CREATE TABLE foreign_data (value TEXT)", "已有其他内容"),
    ("PRAGMA application_id = 1234", "不属于"),
    (f"PRAGMA application_id = {module._APPLICATION_ID}", "缺少有效的迁移历史"),
])
def test_initialize_refuses_foreign_or_incomplete_database(tmp_path, setup, message):
    path = tmp_path / "foreign.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(setup)
    with pytest.raises(DatabaseError, match=message):
        Database(path).initialize()


@pytest.mark.parametrize("statement, message", [
    ("DELETE FROM schema_migrations", "历史为空"),
    ("UPDATE schema_migrations SET checksum = 'changed'", "不一致"),
    ("UPDATE schema_migrations SET name = 'changed'", "不一致"),
    ("UPDATE schema_migrations SET version = version + 10", "不一致"),
    ("INSERT INTO schema_migrations VALUES (3, 'future', 'digest', 'stamp')", "高于当前程序"),
])
def test_all_entrypoints_refuse_changed_history(database, statement, message):
    with sqlite3.connect(database.path) as connection:
        connection.execute(statement)
    for context in (database.read, database.transaction):
        with pytest.raises(DatabaseError, match=message):
            with context():
                pytest.fail("历史不匹配不能进入业务上下文")
    with pytest.raises(DatabaseError, match=message):
        database.initialize()


def add_migration(monkeypatch, *statements):
    monkeypatch.setattr(module, "_MIGRATIONS", (*module._MIGRATIONS, Migration(
        version=len(module._MIGRATIONS) + 1, name="fixture_upgrade", statements=statements,
    )))


@pytest.mark.parametrize("journal", ["delete", "wal"])
def test_upgrade_requires_backup_and_keeps_preupgrade_data(database, tmp_path, monkeypatch, journal):
    with sqlite3.connect(database.path) as connection:
        assert connection.execute(f"PRAGMA journal_mode = {journal}").fetchone()[0] == journal
    with database.transaction() as connection:
        insert_session(connection)
        insert_task(connection)
    original = module._MIGRATIONS
    add_migration(monkeypatch,
                  "CREATE TABLE fixture_upgrade (value TEXT)",
                  "UPDATE tasks SET plan = '升级后'")
    with pytest.raises(DatabaseError, match="先调用 initialize"):
        with database.read():
            pytest.fail("旧版本未升级")
    with pytest.raises(DatabaseError, match="必须指定 backup_dir"):
        database.initialize()
    backup = database.initialize(backup_dir=tmp_path / "backups")
    assert backup is not None and backup.is_file()
    assert not list(backup.parent.glob("*.partial"))
    with database.read() as connection:
        assert connection.execute("SELECT plan FROM tasks").fetchone()[0] == "升级后"
        assert connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == len(original) + 1
        assert "fixture_upgrade" in table_names(connection)
    assert database.initialize() is None
    # 用升级前程序契约实际重开备份；不是仅断言“备份文件存在”。
    monkeypatch.setattr(module, "_MIGRATIONS", original)
    with Database(backup).read() as connection:
        assert connection.execute("SELECT plan FROM tasks").fetchone()[0] == ""
        assert "fixture_upgrade" not in table_names(connection)


def test_failed_upgrade_rolls_back_schema_rows_and_history(database, tmp_path, monkeypatch):
    with database.transaction() as connection:
        insert_session(connection)
        insert_task(connection)
    original = module._MIGRATIONS
    add_migration(monkeypatch,
                  "CREATE TABLE fixture_partial (value TEXT)",
                  "UPDATE tasks SET plan = '不能留下'",
                  "INSERT INTO missing_table VALUES (1)")
    with pytest.raises(sqlite3.OperationalError, match="missing_table"):
        database.initialize(backup_dir=tmp_path / "backups")
    backups = list((tmp_path / "backups").glob("*.sqlite3"))
    assert len(backups) == 1
    monkeypatch.setattr(module, "_MIGRATIONS", original)
    for path in (database.path, backups[0]):
        with Database(path).read() as connection:
            assert "fixture_partial" not in table_names(connection)
            assert connection.execute("SELECT plan FROM tasks").fetchone()[0] == ""
            assert connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == len(original)


def test_backup_timeout_blocks_upgrade_and_keeps_partial(database, tmp_path, monkeypatch):
    original = module._MIGRATIONS
    add_migration(monkeypatch, "CREATE TABLE must_not_exist (value TEXT)")
    ticks = iter((0.0, 100.0))
    monkeypatch.setattr(module.time, "monotonic", lambda: next(ticks, 100.0))
    with pytest.raises(DatabaseError, match="备份超过"):
        database.initialize(backup_dir=tmp_path / "backups")
    assert len(list((tmp_path / "backups").glob("*.partial"))) == 1
    assert not list((tmp_path / "backups").glob("*.sqlite3"))
    monkeypatch.setattr(module, "_MIGRATIONS", original)
    with database.read() as connection:
        assert "must_not_exist" not in table_names(connection)


def test_initial_migration_failure_does_not_leave_identity_or_schema(tmp_path, monkeypatch):
    original = module._MIGRATIONS
    monkeypatch.setattr(module, "_MIGRATIONS", (Migration(1, "fixture_failure", (
        "CREATE TABLE fixture_partial (value TEXT)",
        "INSERT INTO missing_table VALUES (1)",
    )),))
    database = Database(tmp_path / "initial-failure.sqlite3")
    with pytest.raises(sqlite3.OperationalError):
        database.initialize()
    with sqlite3.connect(database.path) as connection:
        assert connection.execute("PRAGMA application_id").fetchone()[0] == 0
        assert table_names(connection) == set()
    monkeypatch.setattr(module, "_MIGRATIONS", original)
    assert database.initialize() is None


def test_immediate_transaction_obeys_lock_timeout(database):
    second = Database(database.path, timeout=0.02)
    with database.transaction() as first:
        insert_session(first)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            with second.transaction():
                pytest.fail("第二写入者不能越过现有写锁")
    with second.read() as connection:
        assert connection.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
