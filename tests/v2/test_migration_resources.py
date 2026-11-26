"""V2-02 迁移资源：冻结身份、完整语句边界及资源读取错误。"""

from __future__ import annotations

import pytest

from mo_harness.storage import migrations
from mo_harness.storage.migrations import MigrationError


def test_initial_resource_matches_frozen_migration_identity():
    # 预期来自拆分前已核对的身份，不从待测常量反向生成。
    loaded = migrations.load_migrations()
    assert [(item.version, item.name, len(item.statements)) for item in loaded] == [
        (1, "initial_tasks", 4),
        (2, "task_events_and_outbox", 3),
        (3, "tool_invocations", 2),
        (4, "approval_requests", 1),
        (5, "tool_results", 1),
        (6, "posttool_runs", 1),
        (7, "tool_message_links", 1),
        (8, "file_checkpoints", 2),
        (9, "background_sessions", 1),
        (10, "background_worker", 3),
        (11, "review_slots", 5),
        (12, "workflows", 3),
        (13, "workflow_pairs", 3),
        (14, "tool_recovery", 1),
    ]
    initial = loaded[0]
    assert (initial.version, initial.name, len(initial.statements)) == (
        1, "initial_tasks", 4,
    )
    assert initial.checksum == (
        "cffad94879f6b122a58ce60d0141d617"
        "228bb5dd18c0cd316fd6837961980390"
    )


def test_split_keeps_quoted_semicolon_and_trigger_body_together():
    script = (
        "CREATE TRIGGER fixture AFTER INSERT ON sample "
        "BEGIN SELECT ';'; SELECT 2; END; "
        "SELECT 'second;value'; -- trailing ;\n/* comment ; */"
    )
    assert migrations._split_statements(script) == (
        "CREATE TRIGGER fixture AFTER INSERT ON sample "
        "BEGIN SELECT ';'; SELECT 2; END;",
        "SELECT 'second;value';",
    )


@pytest.mark.parametrize("script", [
    "", " \n-- comment only\n", "SELECT 1", "SELECT 'unfinished;",
    "SELECT 1; /* unfinished",
])
def test_empty_or_incomplete_script_is_rejected(script):
    with pytest.raises(MigrationError):
        migrations._split_statements(script)


def test_resource_reader_normalizes_crlf_without_using_cwd(tmp_path, monkeypatch):
    (tmp_path / "fixture.sql").write_bytes(b"SELECT 1;\r\nSELECT 2;\r\n")
    monkeypatch.setattr(migrations, "files", lambda package: tmp_path)
    assert migrations._read_script("fixture.sql") == "SELECT 1;\nSELECT 2;\n"


@pytest.mark.parametrize("kind", ["missing", "invalid-utf8"])
def test_resource_reader_reports_missing_or_invalid_encoding(tmp_path, monkeypatch, kind):
    if kind == "invalid-utf8":
        (tmp_path / "fixture.sql").write_bytes(b"\xff\xfe")
    monkeypatch.setattr(migrations, "files", lambda package: tmp_path)
    with pytest.raises(MigrationError, match="UTF-8") as caught:
        migrations._read_script("fixture.sql")
    assert caught.value.__cause__ is not None


def test_manifest_rejects_noncontiguous_versions_before_resource_io(monkeypatch):
    monkeypatch.setattr(migrations, "_MIGRATION_FILES", (
        (2, "fixture", "must-not-read.sql"),
    ))

    def unexpected_read(filename):
        pytest.fail("非法迁移清单不应继续读取 SQL")

    monkeypatch.setattr(migrations, "_read_script", unexpected_read)
    with pytest.raises(MigrationError, match="连续递增"):
        migrations.load_migrations()
