"""会话转录的写入、恢复、未知工具结果及用量映射契约。"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from mo_harness import __version__
from mo_harness.core.messages import Message, text_block, tool_result_block, tool_use_block
from mo_harness.storage import transcript


def read_entries(tmp_path: Path, entries: list, tail: str = "") -> list[Message]:
    path = tmp_path / "session.jsonl"
    path.write_text(
        "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries) + tail,
        encoding="utf-8",
    )
    return transcript.load_messages(path)


def entry(role: str, content, **fields) -> dict:
    return {"type": role, "message": {"content": content}, **fields}


# 以下四项迁移原版恢复回归场景，中文断言按 ADR-0005 保留原含义。
def test_invalid_record_shapes_do_not_hide_later_messages(tmp_path: Path):
    messages = read_entries(
        tmp_path,
        [
            None,
            42,
            "意外的顶层字符串",
            [],
            {"type": "user", "message": "错误的正文结构"},
            {"type": "assistant", "message": ["错误的正文结构"]},
            entry("user", "仍可恢复"),
        ],
        tail='{"type":',
    )
    assert [message.text() for message in messages] == ["仍可恢复"]


def test_missing_result_does_not_claim_a_side_effect_never_happened(tmp_path: Path):
    call = tool_use_block(
        "Write", {"file_path": "report.txt", "content": "完成"}, "write-1"
    )
    messages = read_entries(tmp_path, [entry("assistant", [call])])
    result = messages[1].blocks()[0]

    assert result["tool_use_id"] == "write-1"
    assert result["is_error"] is True
    assert "执行结果未知" in result["content"]
    assert "核实现有状态和副作用" in result["content"]
    assert "工具尚未执行" not in result["content"]
    assert "工具未运行" not in result["content"]


def test_recorded_results_are_preserved(tmp_path: Path):
    result = tool_result_block("read-1", "已知结果")
    messages = read_entries(
        tmp_path,
        [
            entry("assistant", [tool_use_block("Read", {}, "read-1")]),
            entry("user", [result]),
        ],
    )
    assert len(messages) == 2
    assert messages[1].blocks() == [result]


def test_compaction_discards_only_earlier_history(tmp_path: Path):
    messages = read_entries(
        tmp_path,
        [
            entry("user", "旧历史"),
            entry("user", "摘要", isCompactSummary=True),
            entry("assistant", "继续回答"),
        ],
    )
    assert [message.text() for message in messages] == ["摘要", "继续回答"]


def test_writer_keeps_message_chain_metadata_and_chinese_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    root = tmp_path / "explicit-root"
    project = tmp_path / "project"
    monkeypatch.setenv("AGENTFORGE_SESSIONS_DIR", str(tmp_path / "unused-root"))
    log = transcript.Transcript.create(project, root)
    assert log.path.parent.parent == root
    assert log.path.parent.is_dir()
    assert not log.path.exists()
    assert UUID(log.session_id)

    user = Message("user", "中文问题")
    assistant = Message(
        "assistant", "中文回答", is_meta=True,
        extra={"model": "test-model", "usage": {"output_tokens": 3}},
    )
    first_uuid = log.append(user)
    log.note("resumed", "恢复会话说明", trigger="manual")
    second_uuid = log.append(assistant, custom="外层扩展字段")
    records = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]

    assert len(records) == 3
    first, note, second = records
    assert first["parentUuid"] is None
    assert first["uuid"] == first_uuid
    assert second["uuid"] == second_uuid
    assert second["parentUuid"] == first_uuid
    assert second["isMeta"] is True
    assert second["isSidechain"] is False
    assert second["sessionId"] == log.session_id
    assert second["cwd"] == str(project)
    assert second["version"] == f"agentforge-harness/{__version__}"
    assert second["custom"] == "外层扩展字段"
    assert second["message"] == {"role": "assistant", "content": "中文回答", **assistant.extra}
    assert note["type"] == "system" and note["trigger"] == "manual"
    assert "parentUuid" not in note
    assert first["timestamp"].endswith("Z")
    assert datetime.fromisoformat(first["timestamp"]).tzinfo == UTC
    assert "中文回答".encode("utf-8") in log.path.read_bytes()
    assert transcript.load_messages(log.path) == [user, assistant]


def test_extra_body_and_entry_fields_keep_original_override_priority(tmp_path: Path):
    log = transcript.Transcript.create(tmp_path / "project", tmp_path / "logs")
    message = Message(
        "user", "原正文", is_meta=True,
        extra={"role": "assistant", "content": "覆盖正文", "model": "test-model"},
    )
    log.append(message, isMeta=False, version="custom-format")
    record = json.loads(log.path.read_text(encoding="utf-8"))

    assert record["type"] == "user"
    assert record["message"]["role"] == "assistant"
    assert record["message"]["content"] == "覆盖正文"
    assert record["isMeta"] is False
    assert record["version"] == "custom-format"
    # 恢复以外层 type 为准，保留正文扩展字段。
    assert transcript.load_messages(log.path) == [
        Message("user", "覆盖正文", extra={"model": "test-model"})
    ]


def test_failed_append_does_not_advance_the_next_message_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    log = transcript.Transcript.create(tmp_path / "project", tmp_path / "logs")
    first_uuid = log.append(Message("user", "第一次成功"))
    original_writer = log._write

    def fail_write(record):
        raise OSError("模拟写入失败")

    monkeypatch.setattr(log, "_write", fail_write)
    with pytest.raises(OSError, match="模拟写入失败"):
        log.append(Message("assistant", "未写入的记录"))
    monkeypatch.setattr(log, "_write", original_writer)
    log.append(Message("assistant", "第二次成功"))
    records = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]

    assert len(records) == 2
    assert records[1]["parentUuid"] == first_uuid


def test_partial_results_are_prepended_to_the_existing_user_object():
    assistant = Message(
        "assistant", [tool_use_block("Read", {}, "a"), tool_use_block("Read", {}, "b")]
    )
    known = tool_result_block("a", "已有结果")
    existing = Message("user", [text_block("保留文本"), known], extra={"custom": "保留"})
    history = [assistant, existing]
    repaired = transcript.repair_history(history)

    assert repaired[0] is assistant
    assert repaired[1] is existing
    assert existing.blocks()[0]["tool_use_id"] == "b"
    assert existing.blocks()[0]["is_error"] is True
    assert existing.blocks()[1:] == [text_block("保留文本"), known]
    assert existing.blocks()[-1] is known
    assert existing.extra == {"custom": "保留"}
    assert transcript.repair_history(repaired) == repaired


def test_repair_only_checks_the_immediately_following_user_message():
    assistant = Message("assistant", [tool_use_block("Read", {}, "a")])
    plain = Message("user", "普通文本")
    later = Message("user", [tool_result_block("a", "更后面的结果")])

    repaired = transcript.repair_history([assistant, plain, later])

    assert len(repaired) == 4
    assert repaired[1].is_meta is True
    assert repaired[1].blocks()[0]["tool_use_id"] == "a"
    assert repaired[1].blocks()[0]["is_error"] is True
    assert repaired[2] is plain and repaired[3] is later


def test_invalid_compaction_record_does_not_clear_valid_history(tmp_path: Path):
    messages = read_entries(
        tmp_path,
        [
            entry("user", "仍需保留"),
            entry("user", 42, isCompactSummary=True),
            entry("assistant", "后续回答"),
        ],
    )
    assert [message.text() for message in messages] == ["仍需保留", "后续回答"]


def test_invalid_utf8_is_replaced_inside_an_otherwise_valid_record(tmp_path: Path):
    path = tmp_path / "session.jsonl"
    path.write_bytes(b'{"type":"user","message":{"content":"bad\xffbyte"}}\n')

    assert transcript.load_messages(path)[0].content == "bad\ufffdbyte"


def test_missing_file_keeps_original_io_error(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        transcript.load_messages(tmp_path / "missing.jsonl")


def test_session_root_keeps_environment_priority_and_original_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("AGENTFORGE_SESSIONS_DIR", raising=False)
    assert transcript.sessions_root() == home / ".local/share/agentforge-harness/sessions"
    configured = tmp_path / "configured"
    monkeypatch.setenv("AGENTFORGE_SESSIONS_DIR", str(configured))
    assert transcript.sessions_root() == configured
    assert not configured.exists()


def test_sessions_are_project_scoped_and_sorted_by_file_mtime(tmp_path: Path):
    root, project = tmp_path / "logs", tmp_path / "project"
    assert transcript.list_sessions(project, root) == []
    first = transcript.Transcript.create(project, root)
    second = transcript.Transcript.create(project, root)
    first.append(Message("user", "较旧"))
    second.append(Message("user", "较新"))
    os.utime(first.path, (1_000, 1_000))
    os.utime(second.path, (2_000, 2_000))
    (first.path.parent / "ignored.txt").write_text("忽略其他后缀", encoding="utf-8")
    other = transcript.Transcript.create(tmp_path / "other-project", root)
    other.append(Message("user", "其他项目"))

    assert transcript.list_sessions(project, root) == [second.path, first.path]


@pytest.mark.parametrize(
    "usage,expected",
    [
        (None, {"input_tokens": 0, "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0, "output_tokens": 0}),
        ({"prompt_tokens": 400, "completion_tokens": 20,
          "prompt_tokens_details": {"cached_tokens": 300}},
         {"input_tokens": 100, "cache_read_input_tokens": 300,
          "cache_creation_input_tokens": 0, "output_tokens": 20}),
        ({"prompt_tokens": 20, "prompt_tokens_details": {"cached_tokens": 30}},
         {"input_tokens": 0, "cache_read_input_tokens": 30,
          "cache_creation_input_tokens": 0, "output_tokens": 0}),
        ({"prompt_tokens": 5}, {"input_tokens": 5, "cache_read_input_tokens": 0,
                                "cache_creation_input_tokens": 0, "output_tokens": 0}),
    ],
)
def test_usage_mapping_preserves_cache_split_and_defaults(usage, expected):
    assert transcript.usage_to_anthropic(usage) == expected


def test_usage_mapping_does_not_silently_add_numeric_string_conversion():
    with pytest.raises(TypeError):
        transcript.usage_to_anthropic({"prompt_tokens": "10"})
