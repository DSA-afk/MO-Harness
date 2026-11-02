"""工具基础契约：路径、完整输出落盘与简单参数检查。"""

import os
from pathlib import Path
from uuid import UUID

import pytest

from mo_harness.core.messages import tools_to_openai
from mo_harness.security.sandbox import Sandbox
from mo_harness.tools import base


@pytest.fixture
def ctx(tmp_path: Path) -> base.ToolContext:
    return base.ToolContext(
        cwd=tmp_path / "project",
        scratch=tmp_path / "scratch" / "nested",
        sandbox=Sandbox("off", []),
        output_cap=4,
    )


def test_resolve_uses_context_cwd_and_normalizes_parent_segments(ctx):
    assert ctx.resolve("nested/../file.txt") == (ctx.cwd / "file.txt").resolve()
    # resolve 自身不实施权限判断，是否允许越出 cwd 由调用链决定。
    assert ctx.resolve("../outside.txt") == (ctx.cwd.parent / "outside.txt").resolve()


def test_resolve_keeps_absolute_path_and_expands_user_directory(ctx, tmp_path, monkeypatch):
    absolute = tmp_path / "outside" / "file.txt"
    assert ctx.resolve(str(absolute)) == absolute.resolve()
    user_dir = tmp_path / "test-user"
    monkeypatch.setenv("USERPROFILE", str(user_dir))
    monkeypatch.setenv("HOME", str(user_dir))
    assert ctx.resolve("~/file.txt") == (user_dir / "file.txt").resolve()


@pytest.mark.parametrize("text", ["", "中文甲", "中文甲乙"])
def test_cap_at_or_below_character_limit_returns_original_without_io(ctx, text):
    assert ctx.cap(text) == text
    assert not ctx.scratch.exists()


def test_cap_spills_exact_utf8_text_and_returns_chinese_path_notice(ctx, monkeypatch):
    monkeypatch.setattr(base.uuid, "uuid4", lambda: UUID("12345678-1234-5678-1234-567812345678"))
    text = "甲乙丙丁戊\n终"
    result = ctx.cap(text)
    spill = ctx.scratch / "output-12345678.txt"
    assert result == (
        "甲乙丙丁\n\n[输出已截断至 4 个字符，原文共 7 个字符；"
        f"完整文本已保存至 {spill}]"
    )
    extracted = Path(result.rsplit("完整文本已保存至 ", 1)[1].removesuffix("]"))
    assert extracted == spill
    assert extracted.read_text(encoding="utf-8") == text
    # 保留 write_text 的平台换行语义：Windows 落盘时将 LF 转为 CRLF。
    assert extracted.read_bytes() == text.replace("\n", os.linesep).encode("utf-8")
    assert list(ctx.scratch.iterdir()) == [spill]


def test_cap_propagates_directory_creation_error(ctx, tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("占位文件", encoding="utf-8")
    ctx.scratch = blocker / "scratch"
    with pytest.raises(OSError):
        ctx.cap("超过四字上限")
    assert blocker.read_text(encoding="utf-8") == "占位文件"


def test_cap_propagates_write_error_instead_of_returning_nonexistent_path(ctx, monkeypatch):
    def fail_write(path, *args, **kwargs):
        raise PermissionError("测试写入被拒绝")

    monkeypatch.setattr(Path, "write_text", fail_write)
    with pytest.raises(PermissionError, match="测试写入被拒绝"):
        ctx.cap("超过四字上限")
    assert ctx.scratch.is_dir()
    assert list(ctx.scratch.iterdir()) == []


class SchemaTool(base.Tool):
    name = "SchemaTool"
    description = "用于验证基础参数契约的测试工具。"
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "count": {"type": "integer"},
            "enabled": {"type": "boolean"},
            "items": {"type": "array", "items": {"type": "string"}},
            "weight": {"type": "number"},
            "metadata": {"type": "object"},
            "mode": {"type": "string", "enum": ["allowed"]},
        },
        "required": ["name", "count"],
    }


@pytest.mark.parametrize(
    ("tool_input", "error"),
    [
        ({}, "缺少必需参数：name"),
        ({"count": "错误类型"}, "缺少必需参数：name"),
        ({"name": "甲"}, "缺少必需参数：count"),
        ({"name": 3, "count": 1}, "参数 name 必须为 string 类型"),
        ({"name": "甲", "count": 1.5}, "参数 count 必须为 integer 类型"),
        ({"name": "甲", "count": 1, "enabled": 0}, "参数 enabled 必须为 boolean 类型"),
        ({"name": "甲", "count": 1, "items": ()}, "参数 items 必须为 array 类型"),
        ({"name": "甲", "count": 1, "weight": "2"}, "参数 weight 必须为 number 类型"),
        ({"count": "错误类型", "name": 3}, "参数 count 必须为 integer 类型"),
        ({"name": "甲", "count": 1}, None),
        ({"name": "甲", "count": True}, None),
        ({"name": "甲", "count": 1, "enabled": False}, None),
        ({"name": "甲", "count": 1, "weight": 2.5}, None),
        ({"name": "甲", "count": 1, "weight": True}, None),
        ({"name": "甲", "count": 1, "items": [3]}, None),
        ({"name": "甲", "count": 1, "metadata": "原版不检查 object"}, None),
        ({"name": "甲", "count": 1, "mode": "原版不检查枚举"}, None),
        ({"name": "甲", "count": 1, "unknown": object()}, None),
    ],
)
def test_check_preserves_required_order_simple_types_and_original_limits(tool_input, error):
    assert SchemaTool().check(tool_input) == error


def test_spec_is_consumed_by_existing_model_message_conversion():
    tool = SchemaTool()
    assert tools_to_openai([tool.spec()]) == [
        {
            "type": "function",
            "function": {
                "name": "SchemaTool",
                "description": "用于验证基础参数契约的测试工具。",
                "parameters": SchemaTool.input_schema,
            },
        }
    ]
