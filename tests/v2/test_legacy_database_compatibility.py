"""用固定旧历史行构造版本 1 数据库，验证资源拆分后的重开兼容。"""

from __future__ import annotations

import sqlite3

from mo_harness.storage.database import Database, Migration
from mo_harness.storage import migrations
from mo_harness.storage import database as database_module


def test_version_one_database_keeps_frozen_history_when_reopened(tmp_path, monkeypatch):
    # 此用例保留“同版本重开”的断言；真实 1→2 升级另有专门用例。
    monkeypatch.setattr(database_module, "_MIGRATIONS", (database_module._MIGRATIONS[0],))
    path = tmp_path / "legacy-v1.sqlite3"
    frozen_history = (
        1, "initial_tasks",
        "cffad94879f6b122a58ce60d0141d617228bb5dd18c0cd316fd6837961980390",
        "2026-11-04T00:00:00+00:00",
    )

    # 独立构造旧格式夹具，不用新执行器生成待核验的历史记录。
    # executescript 只用于测试夹具，不改变生产迁移的逐条执行方式。
    with sqlite3.connect(path) as connection:
        connection.executescript(migrations._read_script("0001_initial_tasks.sql"))
        connection.execute("PRAGMA application_id = 0x4D4F4852")
        connection.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
            "name TEXT NOT NULL, checksum TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        connection.execute("INSERT INTO schema_migrations VALUES (?, ?, ?, ?)", frozen_history)
        connection.execute(
            """INSERT INTO sessions (
                session_id, requested_cwd, cwd, transcript_path, config_version,
                created_at, updated_at, status, schema_version
            ) VALUES ('legacy', 'D:/entry', 'D:/actual', 'fixture.jsonl', 'config-1',
                      '2026-11-04T00:00:00+00:00', '2026-11-04T00:00:00+00:00',
                      'active', 1)"""
        )

    # 相同版本不要求升级备份，也不能重写已保存的历史时间或身份。
    assert Migration is migrations.Migration
    assert Database(path).initialize() is None
    with Database(path).read() as connection:
        assert tuple(connection.execute("SELECT * FROM schema_migrations").fetchone()) == frozen_history
        assert connection.execute("SELECT cwd FROM sessions WHERE session_id = 'legacy'").fetchone()[0] == "D:/actual"
