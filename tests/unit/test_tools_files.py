"""文件工具复现：读写状态、编辑保护、搜索与文件异常边界。"""

import asyncio
import os
import re
from pathlib import Path

import pytest

from mo_harness.security.permissions import Permissions
from mo_harness.security.sandbox import Sandbox
from mo_harness.tools import files
from mo_harness.tools.base import ToolContext


@pytest.fixture
def ctx(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    context = ToolContext(project, tmp_path / "scratch", Sandbox("off", []), output_cap=200_000)
    permissions = Permissions("bypassPermissions", project)
    # 使用真实权限策略；延迟调用以支持业务补丁写入前后的同一套回归断言。
    context.search_path_allowed = (
        lambda name, path, root: permissions.search_path_allowed(name, path, root)
    )
    return context


def call(tool, ctx, **tool_input):
    return asyncio.run(tool().run(tool_input, ctx))


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_edit_requires_a_read_and_a_unique_match(ctx):
    # 迁移冻结 test_safety 的完整先读、唯一替换及全量替换链。
    target = put(ctx.cwd / "a.txt", "one\ntwo\none\n")
    edit = {"file_path": "a.txt", "old_string": "two", "new_string": "2"}
    assert call(files.Edit, ctx, **edit).is_error
    assert "     2\ttwo" in call(files.Read, ctx, file_path="a.txt").content
    assert not call(files.Edit, ctx, **edit).is_error
    twice = {"file_path": "a.txt", "old_string": "one", "new_string": "1"}
    assert "匹配到 2 处" in call(files.Edit, ctx, **twice).content
    assert not call(files.Edit, ctx, **twice, replace_all=True).is_error
    assert target.read_text(encoding="utf-8") == "1\n2\n1\n"


def test_write_refuses_to_clobber_an_unread_file(ctx):
    target = put(ctx.cwd / "keep.txt", "precious")
    result = call(files.Write, ctx, file_path="keep.txt", content="gone")
    assert result.is_error
    assert target.read_text(encoding="utf-8") == "precious"
    assert target not in ctx.read_files


def test_grep_and_glob(ctx):
    # 迁移冻结 test_safety 的搜索场景，不依赖尚未完成的 default_tools。
    put(ctx.cwd / "pkg/a.py", "import os\nVALUE = 1\n")
    put(ctx.cwd / "pkg/b.txt", "VALUE = 2\n")
    put(ctx.cwd / ".git/c.py", "VALUE = 3\n")
    found = call(files.Grep, ctx, pattern="VALUE", glob="*.py", output_mode="content")
    assert found.content.endswith("a.py:2:VALUE = 1")
    assert call(files.Grep, ctx, pattern="(").is_error
    listed = call(files.Glob, ctx, pattern="**/*.py").content
    assert "a.py" in listed and ".git" not in listed


def test_read_paginates_and_registers_partial_read_for_later_write(ctx):
    target = put(ctx.cwd / "a.txt", "甲\n乙\n丙\n")
    result = call(files.Read, ctx, file_path="a.txt", offset=2, limit=1)
    assert result.content == "     2\t乙\n[另有 1 行；请使用 offset=3 继续读取]"
    assert not result.is_error and ctx.read_files == {target}
    assert not call(files.Write, ctx, file_path="a.txt", content="替换内容").is_error
    assert target.read_text(encoding="utf-8") == "替换内容"


@pytest.mark.parametrize("limit, returned", [(None, 2000), (0, 2000), (2001, 2001)])
def test_read_uses_original_default_without_forcing_an_explicit_limit_down(ctx, limit, returned):
    put(ctx.cwd / "large.txt", "\n".join(f"行{i}" for i in range(1, 2002)))
    arguments = {} if limit is None else {"limit": limit}
    result = call(files.Read, ctx, file_path="large.txt", **arguments)
    numbered = [line for line in result.content.splitlines() if "\t" in line]
    assert len(numbered) == returned
    assert numbered[-1] == f"{returned:>6}\t行{returned}"
    assert ("offset=2001" in result.content) is (returned == 2000)


@pytest.mark.parametrize("offset", [None, 0, -3])
def test_read_offset_defaults_or_clamps_to_first_line(ctx, offset):
    put(ctx.cwd / "a.txt", "甲\n乙")
    arguments = {} if offset is None else {"offset": offset}
    result = call(files.Read, ctx, file_path="a.txt", limit=1, **arguments)
    assert result.content == "     1\t甲\n[另有 1 行；请使用 offset=2 继续读取]"


@pytest.mark.parametrize("text, offset, total", [("", 1, 0), ("甲\n乙\n", 8, 2)])
def test_read_empty_range_is_success_and_still_marks_the_file_read(ctx, text, offset, total):
    target = put(ctx.cwd / "a.txt", text)
    result = call(files.Read, ctx, file_path="a.txt", offset=offset)
    assert result.content == f"（该范围内无内容：文件共 {total} 行）"
    assert not result.is_error and target in ctx.read_files


@pytest.mark.parametrize(
    "data, expected",
    [(b"x" * 2001, "x" * 2000), (b"\xff\n", "\ufffd")],
)
def test_read_truncates_displayed_lines_and_replaces_invalid_utf8(ctx, data, expected):
    (ctx.cwd / "a.txt").write_bytes(data)
    assert call(files.Read, ctx, file_path="a.txt").content == f"     1\t{expected}"


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_read_rejects_missing_files_and_directories_without_marking_them_read(ctx, kind):
    target = ctx.cwd / kind
    if kind == "directory":
        target.mkdir()
    result = call(files.Read, ctx, file_path=kind)
    assert result.is_error
    assert ("是目录" if kind == "directory" else "文件不存在") in result.content
    assert ctx.read_files == set()


@pytest.mark.parametrize("error", [PermissionError("访问被拒绝"), OSError("测试读取失败")])
def test_read_preserves_handled_and_unhandled_io_error_boundary(ctx, monkeypatch, error):
    put(ctx.cwd / "a.txt", "原内容")

    def fail_read(path, *args, **kwargs):
        raise error

    monkeypatch.setattr(Path, "read_text", fail_read)
    if isinstance(error, PermissionError):
        result = call(files.Read, ctx, file_path="a.txt")
        assert result.is_error and "无权访问" in result.content
    else:
        with pytest.raises(OSError, match="测试读取失败"):
            call(files.Read, ctx, file_path="a.txt")
    assert ctx.read_files == set()


def test_read_caps_formatted_output_and_spills_that_exact_output(ctx):
    put(ctx.cwd / "a.txt", "甲\n乙")
    ctx.output_cap = 10
    result = call(files.Read, ctx, file_path="a.txt")
    spill = Path(result.content.rsplit("完整文本已保存至 ", 1)[1].removesuffix("]"))
    assert "输出已截断至 10 个字符" in result.content
    assert spill.parent == ctx.scratch
    assert spill.read_text(encoding="utf-8") == "     1\t甲\n     2\t乙"


def test_write_creates_parents_and_tracks_the_new_file(ctx):
    target = ctx.cwd / "nested/new.txt"
    result = call(files.Write, ctx, file_path="nested/new.txt", content="中文内容")
    assert not result.is_error and result.content == f"已写入 4 字符至 {target}"
    assert target.read_bytes() == "中文内容".encode("utf-8")
    assert ctx.read_files == {target}
    assert not call(files.Write, ctx, file_path="nested/new.txt", content="再次写入").is_error
    assert target.read_text(encoding="utf-8") == "再次写入"


@pytest.mark.parametrize("kind", ["mkdir", "write"])
def test_write_io_failure_returns_error_without_registering_success(ctx, monkeypatch, kind):
    if kind == "mkdir":
        put(ctx.cwd / "blocker", "父路径是文件")
        name = "blocker/new.txt"
    else:
        name = "new.txt"

        def fail_write(path, *args, **kwargs):
            raise PermissionError("测试写入被拒绝")

        monkeypatch.setattr(Path, "write_text", fail_write)
    result = call(files.Write, ctx, file_path=name, content="内容")
    assert result.is_error and "无法写入" in result.content
    assert ctx.read_files == set()


@pytest.mark.parametrize(
    "kind, reason",
    [
        ("missing", "文件不存在"),
        ("unread", "编辑前请先使用 Read"),
        ("same", "old_string 与 new_string 内容相同"),
        ("absent", "文件中未找到 old_string"),
        ("multiple", "old_string 匹配到 2 处"),
        ("invalid_utf8", "无法读取"),
    ],
)
def test_edit_refusal_and_run_reject_without_modifying_files(ctx, kind, reason):
    target = ctx.cwd / "a.txt"
    if kind != "missing":
        put(target, "one\ntwo\none\n")
    if kind != "unread":
        ctx.read_files.add(target)
    if kind == "invalid_utf8":
        target.write_bytes(b"\xff")
    old = "absent" if kind == "absent" else "one"
    new = old if kind == "same" else "changed"
    arguments = {"file_path": "a.txt", "old_string": old, "new_string": new}
    before = target.read_bytes() if target.exists() else None
    assert reason in files.Edit().refusal(arguments, ctx)
    result = call(files.Edit, ctx, **arguments)
    assert result.is_error and reason in result.content
    assert (target.read_bytes() if target.exists() else None) == before


def test_edit_checks_again_if_file_changes_after_preflight(ctx):
    target = put(ctx.cwd / "a.txt", "old")
    ctx.read_files.add(target)
    arguments = {"file_path": "a.txt", "old_string": "old", "new_string": "new"}
    assert files.Edit().refusal(arguments, ctx) is None
    target.write_text("外部变化", encoding="utf-8")
    result = call(files.Edit, ctx, **arguments)
    assert result.is_error and "文件中未找到 old_string" in result.content
    assert target.read_text(encoding="utf-8") == "外部变化"


@pytest.mark.parametrize("stage", ["preflight_read", "execution_read", "write"])
def test_edit_preserves_io_error_boundaries(ctx, monkeypatch, stage):
    target = put(ctx.cwd / "a.txt", "old")
    before = target.read_bytes()
    ctx.read_files.add(target)
    original_read = Path.read_text
    reads = 0

    def read_with_failure(path, *args, **kwargs):
        nonlocal reads
        reads += 1
        if stage == "preflight_read" or (stage == "execution_read" and reads == 2):
            raise OSError("测试读取失败")
        return original_read(path, *args, **kwargs)

    def write_with_failure(path, *args, **kwargs):
        raise OSError("测试写入失败")

    monkeypatch.setattr(Path, "read_text", read_with_failure)
    if stage == "write":
        monkeypatch.setattr(Path, "write_text", write_with_failure)
    arguments = {"file_path": "a.txt", "old_string": "old", "new_string": "new"}
    if stage == "execution_read":
        with pytest.raises(OSError, match="测试读取失败"):
            call(files.Edit, ctx, **arguments)
    else:
        result = call(files.Edit, ctx, **arguments)
        assert result.is_error
        assert ("无法读取" if stage == "preflight_read" else "无法写入") in result.content
    assert target.read_bytes() == before


def test_glob_orders_by_mtime_and_excludes_all_skip_directories(ctx):
    old = put(ctx.cwd / "a.py", "旧")
    middle = put(ctx.cwd / "pkg/c.py", "中")
    new = put(ctx.cwd / "b.py", "新")
    for stamp, path in enumerate([old, middle, new], 1):
        os.utime(path, (1_700_000_000 + stamp, 1_700_000_000 + stamp))
    for name in files.SKIP_DIRS:
        put(ctx.cwd / name / "hidden.py", "跳过")
    (ctx.cwd / "directory.py").mkdir()
    result = call(files.Glob, ctx, pattern="**/*.py")
    assert result.content.splitlines() == [str(new), str(middle), str(old)]
    assert not result.is_error and ctx.read_files == set()


@pytest.mark.parametrize("kind", ["missing", "file", "empty"])
def test_glob_root_errors_and_empty_success(ctx, kind):
    target = ctx.cwd / kind
    if kind == "file":
        put(target, "内容")
    elif kind == "empty":
        target.mkdir()
    result = call(files.Glob, ctx, pattern="*", path=str(target))
    assert result.is_error is (kind != "empty")
    assert ("未找到匹配文件" if kind == "empty" else "目标不是目录") in result.content


def test_glob_returns_at_most_one_thousand_files(ctx):
    for index in range(1001):
        (ctx.cwd / f"item-{index:04d}.txt").touch()
    result = call(files.Glob, ctx, pattern="*.txt")
    assert not result.is_error
    assert len(result.content.splitlines()) == 1000
    assert all(Path(line).is_file() for line in result.content.splitlines())


@pytest.mark.parametrize("mode", [None, "content", "count"])
def test_grep_modes_filter_names_and_preserve_sorted_traversal(ctx, mode):
    first = put(ctx.cwd / "a.py", "alpha\nALPHA\n")
    put(ctx.cwd / "b.txt", "alpha\n")
    last = put(ctx.cwd / "pkg/c.py", "beta\nalpha\n")
    for name in files.SKIP_DIRS:
        put(ctx.cwd / name / "hidden.py", "alpha")
    arguments = {} if mode is None else {"output_mode": mode}
    result = call(files.Grep, ctx, pattern="alpha", glob="*.py", case_insensitive=True, **arguments)
    expected = {
        None: [str(first), str(last)],
        "count": [f"{first}:2", f"{last}:1"],
        "content": [f"{first}:1:alpha", f"{first}:2:ALPHA", f"{last}:2:alpha"],
    }
    assert result.content.splitlines() == expected[mode]
    assert not result.is_error and ctx.read_files == set()


def test_grep_single_file_defaults_to_case_sensitive_matching(ctx):
    target = put(ctx.cwd / "a.txt", "needle\nNEEDLE\n")
    result = call(files.Grep, ctx, path=str(target), pattern="NEEDLE", output_mode="content")
    assert result.content == f"{target}:2:NEEDLE"


@pytest.mark.parametrize("kind", ["regex", "missing", "mode", "no_match"])
def test_grep_reports_invalid_inputs_and_no_match(ctx, kind):
    arguments = {"pattern": "none"}
    if kind == "regex":
        arguments["pattern"] = "("
    elif kind == "missing":
        arguments["path"] = "missing"
    elif kind == "mode":
        arguments["output_mode"] = "unknown"
    result = call(files.Grep, ctx, **arguments)
    expected = {"regex": "正则表达式无效", "missing": "路径不存在", "mode": "未知 output_mode", "no_match": "未找到匹配内容"}
    assert expected[kind] in result.content
    assert result.is_error is (kind != "no_match")


@pytest.mark.parametrize("mode", ["files_with_matches", "content", "count"])
def test_grep_head_limit_counts_output_entries_and_adds_chinese_notice(ctx, mode):
    target = put(ctx.cwd / "a.txt", "hit\nhit\n")
    put(ctx.cwd / "b.txt", "hit")
    result = call(files.Grep, ctx, pattern="hit", output_mode=mode, head_limit=1)
    first = {"files_with_matches": str(target), "content": f"{target}:1:hit", "count": f"{target}:2"}[mode]
    assert result.content == first + "\n[已达到 head_limit=1，停止搜索]"


@pytest.mark.parametrize("limit", [None, 0])
def test_grep_head_limit_uses_original_default_when_absent_or_zero(ctx, limit):
    target = put(ctx.cwd / "a.txt", "hit\n" * 501)
    arguments = {} if limit is None else {"head_limit": limit}
    result = call(files.Grep, ctx, pattern="hit", output_mode="content", **arguments)
    rows = result.content.splitlines()
    assert len(rows) == 501
    assert rows[499] == f"{target}:500:hit"
    assert rows[-1] == "[已达到 head_limit=500，停止搜索]"


@pytest.mark.parametrize(
    "data, expected",
    [
        (b"needle\0", []),
        (b"\xffneedle\n", [(1, "\ufffdneedle")]),
        (b"x" * 2000 + b"needle", [(1, "x" * 2000)]),
        (b"x" * 2048 + b"\0needle", [(1, "x" * 2000)]),
    ],
)
def test_search_file_binary_probe_decoding_and_full_line_match(ctx, data, expected):
    target = ctx.cwd / "a.txt"
    target.write_bytes(data)
    assert files._search_file(target, re.compile("needle")) == expected


def test_search_file_skips_io_errors(ctx):
    assert files._search_file(ctx.cwd / "missing.txt", re.compile("needle")) == []
