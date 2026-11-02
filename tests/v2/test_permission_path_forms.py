"""V2-01 首批：凭证路径的表示形式不能使强制拒绝失效。"""

from __future__ import annotations

import re
import pytest

from mo_harness.security.permissions import MODES, DenyRule, Permissions


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "tool,key,read_only",
    [("Read", "file_path", True), ("Glob", "path", True),
     ("Grep", "path", True), ("Write", "file_path", False),
     ("Edit", "file_path", False)],
)
def test_secret_paths_stay_denied_despite_mode_or_grants(tmp_path, mode, tool, key, read_only):
    # 只构造测试路径并调用权限判断，不创建或读取任何凭证文件。
    target = tmp_path / "fake-home" / ".ssh" / "id_test"
    permissions = Permissions(mode, tmp_path, allow_patterns=("*",))
    permissions.session_allow.add(tool)
    result = permissions.decide(tool, {key: str(target)}, read_only)
    assert result.verdict == "deny"
    assert "secret-files" in result.reason


@pytest.mark.parametrize("spelling", ["native", "posix"])
def test_custom_read_regex_still_matches_native_and_posix_paths(tmp_path, spelling):
    target = (tmp_path / "private.txt").resolve()
    subject = str(target) if spelling == "native" else target.as_posix()
    rule = DenyRule("private-file", "测试路径受限", read=re.escape(subject))
    permissions = Permissions("bypassPermissions", tmp_path, extra_deny=(rule,))
    assert permissions.decide("Read", {"file_path": "private.txt"}, True).verdict == "deny"


def test_normal_project_file_still_uses_existing_mode_policy(tmp_path):
    permissions = Permissions("default", tmp_path)
    inputs = {"file_path": str(tmp_path / "src" / "main.py")}
    assert permissions.decide("Read", inputs, True).verdict == "allow"
    assert permissions.decide("Write", inputs, False).verdict == "ask"
