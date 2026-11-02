"""V2 搜索起点策略：默认目录和凭证目录本身也必须经过拒绝规则。"""

from __future__ import annotations

import re

import pytest

from mo_harness.security.permissions import DenyRule, Permissions


@pytest.mark.parametrize("tool", ["Glob", "Grep"])
@pytest.mark.parametrize("directory", [".ssh", ".gnupg", ".aws"])
def test_secret_directory_itself_is_denied(tmp_path, tool, directory):
    # 只判断测试目录中的路径，不创建或读取任何真实凭证。
    permissions = Permissions("bypassPermissions", tmp_path)
    result = permissions.decide(tool, {"path": str(tmp_path / directory)}, True)
    assert result.verdict == "deny"
    assert "secret-files" in result.reason


@pytest.mark.parametrize("tool", ["Glob", "Grep"])
@pytest.mark.parametrize("inputs", [{}, {"path": ""}, {"path": None}], ids=["missing", "empty", "none"])
def test_default_search_path_is_checked_against_custom_deny(tmp_path, tool, inputs):
    target = (tmp_path / "restricted-search").resolve()
    # 用独立规则证明默认目标被检查，避免测试只依赖内置凭证正则。
    rule = DenyRule("search-root", "测试搜索根目录受限", read=re.escape(str(target)) + "$" )
    permissions = Permissions("bypassPermissions", target, extra_deny=(rule,))
    permissions.session_allow.add(tool)
    result = permissions.decide(tool, inputs, True)
    assert result.verdict == "deny"
    assert "search-root" in result.reason


@pytest.mark.parametrize("tool", ["Glob", "Grep"])
@pytest.mark.parametrize("relative", [".ssh", ".ssh/nested"])
def test_omitted_path_cannot_search_from_inside_secret_directory(tmp_path, tool, relative):
    permissions = Permissions("bypassPermissions", tmp_path / relative)
    result = permissions.decide(tool, {"pattern": "*"}, True)
    assert result.verdict == "deny"
    assert "secret-files" in result.reason


@pytest.mark.parametrize("tool", ["Glob", "Grep"])
@pytest.mark.parametrize("directory", [".ssh-backup", ".gnupg-notes", ".awsome"])
def test_lookalike_directory_names_are_not_secret_directories(tmp_path, tool, directory):
    permissions = Permissions("bypassPermissions", tmp_path)
    assert permissions.decide(tool, {"path": str(tmp_path / directory)}, True).verdict == "allow"
