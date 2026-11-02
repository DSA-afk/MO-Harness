"""搜索候选路径必须受拒绝规则和已批准搜索起点约束。

使用真实 Session 工具入口与临时文本文件，不调用模型、外部 Hook 或 Shell。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from mo_harness.config import ModelSpec, Settings
from mo_harness.runtime import loop
from mo_harness.security.hooks import HookOutcome
from mo_harness.security.permissions import DenyRule
from mo_harness.security.sandbox import Sandbox
from mo_harness.tools.base import ToolContext
from mo_harness.tools.files import Glob, Grep


@pytest.fixture
def search_session(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(loop, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(loop, "workspace_root", lambda: tmp_path / "workspace")
    monkeypatch.setattr(loop, "HARNESS_SECRET_ENV", set())

    def make(extra_deny=(), mode="bypassPermissions", approver=None):
        # 规则经真实 Permissions 构造；只隔离用户的配置文件读取。
        monkeypatch.setattr(loop, "load_extra_deny", lambda path: extra_deny)
        provider = Mock()
        provider.stream.side_effect = AssertionError("搜索测试不应调用模型")
        session = loop.Session(
            cwd=project,
            model=ModelSpec("fixture", "https://unused.invalid", "MO_V2_TEST_KEY"),
            provider=provider,
            settings=Settings(permission_mode=mode, sandbox="off", mcp_enabled=False),
            approver=approver,
            hook_settings=[], sessions_dir=tmp_path / "sessions",
            tools={"Glob": Glob(), "Grep": Grep()},
            skills={}, commands={}, agents={}, system_prompt="测试搜索候选权限",
        )
        session.hooks.run = AsyncMock(return_value=HookOutcome())
        return session

    return make


def put(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def search(session, tool, **overrides):
    inputs = {"pattern": "**/*.txt"} if tool == "Glob" else {
        "pattern": "NEEDLE", "output_mode": "content",
    }
    inputs.update(overrides)
    result = asyncio.run(session._run_one_tool({
        "type": "tool_use", "id": "search-fixture", "name": tool, "input": inputs,
    }, None))
    session.provider.stream.assert_not_called()
    return result


@pytest.mark.parametrize("tool", ["Glob", "Grep"])
@pytest.mark.parametrize("restriction", ["builtin", "custom"])
def test_recursive_search_excludes_restricted_files_before_reading(
    search_session, monkeypatch, tool, restriction
):
    rules = () if restriction == "builtin" else (
        DenyRule("restricted-search", "测试子目录受限", read=r"/restricted(?:/|$)"),
    )
    session = search_session(extra_deny=rules)
    ordinary = put(session.cwd / "public.txt", "NEEDLE_PUBLIC")
    directory = ".ssh" if restriction == "builtin" else "restricted"
    protected = put(session.cwd / directory / "private.txt", "NEEDLE_PRIVATE")
    opened = []
    original_open = Path.open

    def record_open(path, *args, **kwargs):
        if path == protected:
            opened.append(path)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", record_open)
    result = search(session, tool)
    # 不能先读取后删掉输出；正常文件仍返回，并告知搜索结果经过过滤。
    assert opened == []
    assert not result.is_error
    assert str(ordinary) in result.content
    assert "private.txt" not in result.content
    assert "NEEDLE_PRIVATE" not in result.content
    assert "已跳过受限路径" in result.content


def test_glob_pattern_cannot_escape_selected_root(search_session):
    session = search_session()
    put(session.cwd.parent / "outside" / "escaped.txt", "NEEDLE_OUTSIDE")
    result = search(session, "Glob", pattern="../outside/*.txt")
    assert not result.is_error
    assert "escaped.txt" not in result.content
    assert "已跳过受限路径" in result.content


@pytest.mark.parametrize("tool", ["Glob", "Grep"])
def test_one_time_approval_covers_normal_files_under_external_root(search_session, tool):
    approver = Mock()
    approver.ask = AsyncMock(return_value=True)
    session = search_session(mode="default", approver=approver)
    target = put(session.cwd.parent / "external" / "allowed.txt", "NEEDLE_ALLOWED")
    # 起点在 read_roots 外，只批准此次调用，不设置 session_allow。
    result = search(session, tool, path=str(target.parent))
    assert not result.is_error
    assert str(target) in result.content
    approver.ask.assert_awaited_once()
    assert session.permissions.session_allow == set()


@pytest.mark.parametrize("tool_class,inputs", [
    (Glob, {"pattern": "*.txt"}),
    (Grep, {"pattern": "NEEDLE"}),
])
def test_missing_candidate_guard_stops_search(tmp_path, tool_class, inputs):
    target = put(tmp_path / "public.txt", "NEEDLE_PUBLIC")
    ctx = ToolContext(tmp_path, tmp_path / "scratch", Sandbox("off", []))
    result = asyncio.run(tool_class().run(inputs, ctx))
    assert result.is_error
    assert "搜索权限检查器未配置" in result.content
    assert str(target) not in result.content


def test_candidate_guard_failure_does_not_fall_back_to_reading(search_session, monkeypatch):
    session = search_session()
    target = put(session.cwd / "private.txt", "NEEDLE_PRIVATE")
    opened = []
    original_open = Path.open

    def record_open(path, *args, **kwargs):
        if path == target:
            opened.append(path)
        return original_open(path, *args, **kwargs)

    def fail(*args):
        raise OSError("模拟候选权限检查失败")

    # 替换本次工具上下文回调，证明检查异常不能转换成允许。
    session.tool_ctx.search_path_allowed = fail
    monkeypatch.setattr(Path, "open", record_open)
    result = search(session, "Grep")
    assert opened == []
    assert result.is_error
    assert "NEEDLE_PRIVATE" not in result.content
    assert "模拟候选权限检查失败" in result.content
