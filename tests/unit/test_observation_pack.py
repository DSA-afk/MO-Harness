"""Large tool results go in full twice, then as excerpt and archive path."""

from __future__ import annotations

from pathlib import Path

import pytest

from mo_harness.core.messages import (
    Message,
    text_block,
    tool_result_block,
    tool_use_block,
)
from mo_harness.context.observation_pack import pack_observations

BIG = "".join(f"line {i:05d} " + "x" * 60 + "\n" for i in range(400))


def history(result: str, assistants_after: int) -> list[Message]:
    call = tool_use_block("Bash", {"command": "make test"}, "toolu_1")
    messages = [
        Message("user", "run the tests"),
        Message("assistant", [call]),
        Message("user", [tool_result_block("toolu_1", result)]),
    ]
    messages += [
        Message("assistant", [text_block(f"step {i}")])
        for i in range(assistants_after)
    ]
    return messages


def result_of(messages: list[Message]) -> str:
    return messages[2].content[0]["content"]


def test_result_is_sent_in_full_for_two_requests(tmp_path: Path):
    for after in (0, 1):
        packed, errors = pack_observations(history(BIG, after), tmp_path)
        assert result_of(packed) == BIG and errors == []
    assert list(tmp_path.iterdir()) == []


def test_old_large_result_becomes_excerpt_and_exact_archive(tmp_path: Path):
    original = history(BIG, 2)
    packed, errors = pack_observations(original, tmp_path)
    text = result_of(packed)
    assert errors == []
    assert text.startswith("[大型工具结果已归档：")
    assert "可使用 Read 的 offset 和 limit 参数读取任意部分" in text
    assert "以下为开头和结尾各 512 个字符。]" in text
    assert len(text) < 1400
    assert text.count("line 00000") == 1 and "line 00399" in text
    archive = next(tmp_path.iterdir())
    assert str(archive) in text
    assert archive.read_text(encoding="utf-8") == BIG
    assert result_of(original) == BIG


def test_small_results_and_plain_text_are_never_packed(tmp_path: Path):
    packed, _ = pack_observations(history("ok\n" * 10, 5), tmp_path)
    assert result_of(packed) == "ok\n" * 10
    plain = [Message("user", BIG), Message("assistant", "a"), Message("assistant", "b")]
    assert pack_observations(plain, tmp_path)[0][0].content == BIG


def test_packed_text_is_stable_between_requests(tmp_path: Path):
    first, _ = pack_observations(history(BIG, 2), tmp_path)
    second, _ = pack_observations(history(BIG, 3), tmp_path)
    assert result_of(first) == result_of(second)
    assert len(list(tmp_path.iterdir())) == 1


def test_archive_failure_sends_the_result_in_full(tmp_path: Path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("", encoding="utf-8")
    packed, errors = pack_observations(history(BIG, 2), blocker / "scratch")
    assert result_of(packed) == BIG
    assert len(errors) == 1


@pytest.mark.parametrize(
    ("size", "should_pack"),
    [(9, False), (10, False), (11, True)],
)
def test_size_must_strictly_exceed_limit(
    tmp_path: Path,
    size: int,
    should_pack: bool,
):
    text = "x" * size
    packed, errors = pack_observations(
        history(text, 2), tmp_path, limit=10, excerpt=4
    )
    assert errors == []
    if should_pack:
        assert result_of(packed) != text
        archive = next(tmp_path.iterdir())
        assert archive.read_text(encoding="utf-8") == text
    else:
        assert result_of(packed) == text
        assert list(tmp_path.iterdir()) == []
