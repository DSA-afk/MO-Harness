"""真实 Windows 目录联接的路径策略；不把结果当作符号链接或 SMB 验收。"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from mo_harness.config import ModelSpec, Settings
from mo_harness.core import events as ev
from mo_harness.extensions.agents import Agent
from mo_harness.interfaces.web.server import Panel
from mo_harness.runtime import loop
from mo_harness.security.hooks import HookOutcome
from mo_harness.security.permissions import DenyRule, Permissions
from mo_harness.tools.files import Glob, Grep, Read

pytestmark = pytest.mark.skipif(os.name != "nt", reason="本文件验证真实 Windows 目录联接")


@pytest.fixture
def junction(tmp_path):
    import _winapi

    boundary = tmp_path.resolve()
    links = []

    def create(target, link):
        target = target.resolve()
        link = link.absolute()
        target.relative_to(boundary)
        link.relative_to(boundary)
        assert target.is_dir()
        link.parent.mkdir(parents=True, exist_ok=True)
        link.parent.resolve().relative_to(boundary)
        assert not os.path.lexists(link)
        _winapi.CreateJunction(str(target), str(link))
        links.append((link, target))
        assert link.is_junction()
        assert link.resolve() == target
        return link

    yield create

    for link, target in reversed(links):
        # 非递归删除经过边界和类型确认的链接本身；不得沿链接删除目标。
        link.parent.resolve().relative_to(boundary)
        assert link.is_junction()
        os.rmdir(link)
        assert not os.path.lexists(link)
        assert target.is_dir()


@pytest.fixture
def make_session(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(loop, "workspace_root", lambda: tmp_path / "workspace")
    monkeypatch.setattr(loop, "HARNESS_SECRET_ENV", set())

    def make(cwd, extra_deny=()):
        monkeypatch.setattr(loop, "load_extra_deny", lambda path: extra_deny)
        provider = Mock()
        provider.stream.side_effect = AssertionError("目录联接测试不应调用模型")
        session = loop.Session(
            cwd=cwd, model=ModelSpec("fixture", "https://unused.invalid", "MO_TEST_KEY"),
            provider=provider,
            settings=Settings(permission_mode="bypassPermissions", sandbox="off", mcp_enabled=False),
            sessions_dir=tmp_path / "sessions", hook_settings=[],
            tools={"Read": Read(), "Glob": Glob(), "Grep": Grep()},
            skills={}, commands={}, agents={}, system_prompt="真实目录联接测试",
        )
        session.hooks.run = AsyncMock(return_value=HookOutcome())
        return session

    return make


def put(path, text="JUNCTION_MARKER"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def invoke(session, tool, inputs):
    result = asyncio.run(session._run_one_tool({
        "type": "tool_use", "id": "junction-test", "name": tool, "input": inputs,
    }, None))
    session.provider.stream.assert_not_called()
    return result


FILE_TOOLS = [("Read", "file_path", True), ("Glob", "path", True),
              ("Grep", "path", True), ("Write", "file_path", False), ("Edit", "file_path", False)]


@pytest.mark.parametrize("tool,key,read_only", FILE_TOOLS)
@pytest.mark.parametrize("secret_side", ["input", "target"])
def test_explicit_junction_checks_both_path_names(tmp_path, junction, tool, key, read_only, secret_side):
    project = tmp_path / "project"
    project.mkdir()
    target = tmp_path / (".ssh" if secret_side == "target" else "storage")
    put(target / "sample.txt")
    link = junction(target, project / ("alias" if secret_side == "target" else ".ssh"))
    permissions = Permissions("bypassPermissions", project)
    result = permissions.decide(tool, {key: str(link / "sample.txt")}, read_only)
    assert result.verdict == "deny" and "secret-files" in result.reason


@pytest.mark.parametrize("tool,key,read_only", FILE_TOOLS)
@pytest.mark.parametrize("spelling", ["relative", "canonical"])
def test_project_junction_name_is_not_lost(tmp_path, junction, tool, key, read_only, spelling):
    target = put(tmp_path / "storage" / "sample.txt")
    alias = junction(target.parent, tmp_path / ".ssh")
    permissions = Permissions("bypassPermissions", alias)
    raw = "sample.txt" if spelling == "relative" else str(target)
    result = permissions.decide(tool, {key: raw}, read_only)
    assert result.verdict == "deny" and "secret-files" in result.reason


@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_edit_rule_keeps_project_junction_name(tmp_path, junction, tool):
    target = put(tmp_path / "storage" / "sample.txt")
    alias = junction(target.parent, tmp_path / "notes" / "inbox")
    permissions = Permissions("bypassPermissions", alias)
    result = permissions.decide(tool, {"file_path": "sample.txt"}, False)
    assert result.verdict == "deny" and "curated-inbox" in result.reason


@pytest.mark.parametrize("tool,inputs", [
    ("Read", {"file_path": "sample.txt"}),
    ("Glob", {"pattern": "*.txt"}),
    ("Grep", {"pattern": "JUNCTION_MARKER", "output_mode": "content"}),
])
def test_session_preserves_project_alias_before_permission_check(tmp_path, junction, make_session, tool, inputs):
    target = put(tmp_path / "storage" / "sample.txt")
    alias = junction(target.parent, tmp_path / ".ssh")
    session = make_session(alias)
    result = invoke(session, tool, inputs)
    assert result.is_error and "secret-files" in result.content
    assert "JUNCTION_MARKER" not in result.content
    # 执行 cwd 和目录归属继续使用真实目录，不能靠取消 resolve 修复。
    assert session.cwd == session.tool_ctx.cwd == target.parent.resolve()


@pytest.mark.parametrize("tool", ["Glob", "Grep"])
def test_search_candidates_retain_project_alias(tmp_path, junction, make_session, tool):
    target = put(tmp_path / "storage" / "private.txt", "JUNCTION_PRIVATE")
    public = put(target.parent / "public.txt", "JUNCTION_PUBLIC")
    alias = junction(target.parent, tmp_path / "selected")
    rule = DenyRule("alias-private", "测试入口别名下文件受限", read=r"/selected/private\.txt$")
    session = make_session(alias, (rule,))
    assert session.permissions.decide(tool, {"path": "."}, True).verdict == "allow"
    inputs = {"pattern": "*.txt"} if tool == "Glob" else {
        "pattern": "JUNCTION_", "output_mode": "content",
    }
    result = invoke(session, tool, inputs)
    assert not result.is_error
    assert str(public) in result.content
    assert "private.txt" not in result.content and "JUNCTION_PRIVATE" not in result.content
    assert "已跳过受限路径" in result.content


def test_child_session_inherits_selected_alias(tmp_path, junction, make_session, monkeypatch):
    target = put(tmp_path / "storage" / "sample.txt")
    parent = make_session(junction(target.parent, tmp_path / ".ssh"))
    parent.agents["worker"] = Agent("worker", "测试", "测试", tmp_path)
    observed = []

    async def inspect_child(child, prompt):
        observed.append(child.permissions.decide("Read", {"file_path": "sample.txt"}, True))
        return ev.TurnEnded("done", "已检查子会话")

    monkeypatch.setattr(loop.Session, "send", inspect_child)
    asyncio.run(parent.run_agent("worker", "只检查路径权限"))
    assert len(observed) == 1
    assert observed[0].verdict == "deny" and "secret-files" in observed[0].reason


@pytest.mark.parametrize("source", ["explicit", "inherited"])
def test_web_new_tab_preserves_selected_alias(tmp_path, junction, make_session, source):
    target = put(tmp_path / "storage" / "sample.txt")
    alias = junction(target.parent, tmp_path / ".ssh")
    first = make_session(target.parent if source == "explicit" else alias)
    panel = Panel(first, {first.model.id: first.model}, "test-token",
                  factory=lambda cwd, model: make_session(cwd))
    message = {"cwd": str(alias)} if source == "explicit" else {}
    asyncio.run(panel.new_tab(message, asyncio.Queue()))
    new_session = list(panel.tabs.values())[-1].session
    assert new_session is not first
    result = new_session.permissions.decide("Read", {"file_path": "sample.txt"}, True)
    assert result.verdict == "deny" and "secret-files" in result.reason


@pytest.mark.parametrize("tool", ["Glob", "Grep"])
def test_real_junction_cannot_expand_search_root(tmp_path, junction, make_session, tool):
    project = tmp_path / "project"
    put(project / "public.txt", "JUNCTION_PUBLIC")
    outside = put(tmp_path / "outside" / "private.txt", "JUNCTION_PRIVATE")
    junction(outside.parent, project / "escape")
    session = make_session(project)
    inputs = {"pattern": "escape/*.txt"} if tool == "Glob" else {
        "pattern": "JUNCTION_", "output_mode": "content",
    }
    result = invoke(session, tool, inputs)
    assert not result.is_error
    assert "private.txt" not in result.content and "JUNCTION_PRIVATE" not in result.content


def test_normal_project_alias_keeps_execution_and_permission_targets_aligned(tmp_path, junction, make_session):
    target = put(tmp_path / "storage" / "sample.txt")
    alias = junction(target.parent, tmp_path / "friendly")
    session = make_session(alias)
    assert session.cwd == target.parent.resolve()
    assert session.tool_ctx.resolve("sample.txt") == target.resolve()
    assert session.permissions._read_target("Read", {"file_path": "sample.txt"}) == target.resolve()
    assert not invoke(session, "Read", {"file_path": "sample.txt"}).is_error
