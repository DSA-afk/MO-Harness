"""V2 凭证规则需同时覆盖链接解析前后的路径；本文件使用解析替身。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mo_harness.security.permissions import DenyRule, Permissions


@pytest.fixture
def redirect_resolution(monkeypatch):
    """隔离验证权限策略，不将解析替身当作真实链接或目录联接验收。"""
    original_resolve = Path.resolve

    def install(source: Path, target: Path) -> None:
        source = original_resolve(source)
        target = original_resolve(target)

        def resolve(path, *args, **kwargs):
            resolved = original_resolve(path, *args, **kwargs)
            return target if resolved == source else resolved

        monkeypatch.setattr(Path, "resolve", resolve)

    return install


@pytest.mark.parametrize(
    "tool,key,read_only",
    [
        ("Read", "file_path", True),
        ("Glob", "path", True),
        ("Grep", "path", True),
        ("Write", "file_path", False),
        ("Edit", "file_path", False),
    ],
)
@pytest.mark.parametrize("secret_side", ["before-resolution", "after-resolution"])
def test_secret_rule_checks_both_sides_of_redirect(
    tmp_path, redirect_resolution, tool, key, read_only, secret_side
):
    # 只构造路径，不创建或读取凭证；两端都位于测试目录中。
    secret = tmp_path / ".ssh" / "id_test"
    ordinary = tmp_path / "storage" / "id_test"
    source, target = (secret, ordinary) if secret_side == "before-resolution" else (ordinary, secret)
    permissions = Permissions("bypassPermissions", tmp_path, allow_patterns=("*",))
    permissions.session_allow.add(tool)
    redirect_resolution(source, target)

    # 使用相对输入，要求权限层先补齐项目目录，且不改写工具参数。
    inputs = {key: str(source.relative_to(tmp_path))}
    original_input = inputs.copy()
    result = permissions.decide(tool, inputs, read_only)
    assert result.verdict == "deny"
    assert "secret-files" in result.reason
    assert inputs == original_input


@pytest.mark.parametrize("tool", ["Read", "Edit"])
@pytest.mark.parametrize("spelling", ["native", "posix"])
def test_custom_read_rule_keeps_pre_resolution_absolute_path(
    tmp_path, redirect_resolution, tool, spelling
):
    source = (tmp_path / "restricted" / "file.txt").resolve()
    target = (tmp_path / "storage" / "file.txt").resolve()
    subject = str(source) if spelling == "native" else source.as_posix()
    rule = DenyRule("restricted-alias", "测试路径别名受限", read="^" + re.escape(subject) + "$")
    permissions = Permissions("bypassPermissions", tmp_path, extra_deny=(rule,))
    redirect_resolution(source, target)

    result = permissions.decide(tool, {"file_path": "restricted/file.txt"}, tool == "Read")
    assert result.verdict == "deny"
    assert "restricted-alias" in result.reason
