"""V2 编辑路径规则：同时检查原始写法与工具实际解析的目标。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mo_harness.security.permissions import DenyRule, Permissions


@pytest.mark.parametrize("tool", ["Write", "Edit"])
@pytest.mark.parametrize("case", ["native", "inside-inbox", "parent-components"])
def test_curated_inbox_is_denied_for_equivalent_edit_targets(tmp_path, tool, case):
    # 三种输入最终都指向 notes/inbox；不实际写入任何业务文件。
    if case == "native":
        project = tmp_path
        raw = str(Path("notes") / "inbox" / "draft.md")
    elif case == "inside-inbox":
        project = tmp_path / "notes" / "inbox"
        raw = "draft.md"
    else:
        project = tmp_path / "notes" / "work"
        raw = "../inbox/draft.md"

    # 显式允许与会话授权都不能覆盖强制拒绝规则。
    permissions = Permissions("bypassPermissions", project, allow_patterns=("*",))
    permissions.session_allow.add(tool)
    result = permissions.decide(tool, {"file_path": raw}, False)
    assert result.verdict == "deny"
    assert "curated-inbox" in result.reason


@pytest.mark.parametrize("tool", ["Write", "Edit"])
@pytest.mark.parametrize("spelling", ["native", "posix"])
def test_custom_path_rule_checks_resolved_target(tmp_path, tool, spelling):
    target = (tmp_path / "protected.txt").resolve()
    subject = str(target) if spelling == "native" else target.as_posix()
    rule = DenyRule("protected-target", "测试编辑目标受限", path="^" + re.escape(subject) + "$")
    permissions = Permissions("bypassPermissions", tmp_path, extra_deny=(rule,))
    # 原始文本不含绝对目录；匹配必须来自实际解析目标。
    result = permissions.decide(tool, {"file_path": "protected.txt"}, False)
    assert result.verdict == "deny"
    assert "protected-target" in result.reason


@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_custom_relative_rule_accepts_native_separators(tmp_path, tool):
    rule = DenyRule("relative-path", "测试相对路径受限", path=r"^blocked/")
    permissions = Permissions("bypassPermissions", tmp_path, extra_deny=(rule,))
    # 该规则锚定相对路径开头，绝对目标不能替代原始路径的分隔符转换。
    raw = str(Path("blocked") / "file.txt")
    result = permissions.decide(tool, {"file_path": raw}, False)
    assert result.verdict == "deny"
    assert "relative-path" in result.reason


@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_custom_path_rule_keeps_exact_raw_input_and_does_not_mutate_it(tmp_path, tool):
    rule = DenyRule("raw-spelling", "测试原始写法受限", path=r"^\./blocked\.txt$")
    permissions = Permissions("bypassPermissions", tmp_path, extra_deny=(rule,))
    inputs = {"file_path": "./blocked.txt"}
    result = permissions.decide(tool, inputs, False)
    assert result.verdict == "deny"
    assert "raw-spelling" in result.reason
    assert inputs == {"file_path": "./blocked.txt"}


@pytest.mark.parametrize("tool", ["Write", "Edit"])
@pytest.mark.parametrize("directory", ["inbox-copy", "inboxes"])
def test_similar_directory_names_are_not_denied(tmp_path, tool, directory):
    permissions = Permissions("bypassPermissions", tmp_path)
    raw = str(Path("notes") / directory / "draft.md")
    assert permissions.decide(tool, {"file_path": raw}, False).verdict == "allow"
