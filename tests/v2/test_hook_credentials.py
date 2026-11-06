"""Hook 模型凭证边界：仅用虚构环境和隔离 Session，不访问模型或用户配置。"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from mo_harness.config import ModelSpec, Settings
from mo_harness.runtime import loop
from mo_harness.security import hooks


def make_session(tmp_path, monkeypatch, *, omit_current=False):
    # 阻止发现用户配置与扩展；会话和 scratch 全部写入本次 basetemp。
    monkeypatch.setattr(loop, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(loop, "workspace_root", lambda: tmp_path / "workspace")
    monkeypatch.setattr(loop, "HARNESS_SECRET_ENV", set())
    current = ModelSpec("current", "https://unused.invalid", "MO_HOOK_ALPHA")
    alternate = ModelSpec("alternate", "https://unused.invalid", "MO_HOOK_BETA")
    models = {alternate.id: alternate}
    if not omit_current:
        models[current.id] = current
    provider = Mock()
    provider.stream.side_effect = AssertionError("环境边界测试不能调用模型")
    session = loop.Session(
        cwd=tmp_path, model=current, models=models, provider=provider,
        settings=Settings(sandbox="off", mcp_enabled=False), hook_settings=[],
        sessions_dir=tmp_path / "sessions", tools={}, skills={}, commands={}, agents={},
        system_prompt="仅供环境边界测试",
    )
    return session


def registration(*, background=False, command="fixture"):
    return hooks.HookRegistration("PreToolUse", "", command, 10, background, "fixture")


def completed_process(stdout=b""):
    # 模拟当前逐块读取接口；环境断言仍检查实际传入底层启动函数的完整字典。
    return SimpleNamespace(
        returncode=0,
        stdin=SimpleNamespace(write=Mock(), drain=AsyncMock(), close=Mock()),
        stdout=SimpleNamespace(read=AsyncMock(side_effect=[stdout, b""])),
        stderr=SimpleNamespace(read=AsyncMock(return_value=b"")),
    )


@pytest.mark.parametrize("omit_current,switch,background", [
    (False, False, False), (True, False, False), (False, True, False),
    (False, False, True),
])
def test_session_filters_known_model_names_before_hook_spawn(
    tmp_path, monkeypatch, omit_current, switch, background,
):
    session = make_session(tmp_path, monkeypatch, omit_current=omit_current)
    if switch:
        # set_model 接受未登记的新模型；切换后不能重新暴露旧模型凭证。
        session.set_model(ModelSpec("new", "https://unused.invalid", "MO_HOOK_GAMMA"))
    parent = {
        "MO_HOOK_ALPHA": "fictional-alpha", "MO_HOOK_BETA": "fictional-beta",
        "HOOK_SERVICE_TOKEN": "fictional-hook-service", "PLAIN_SETTING": "keep",
        "CLAUDE_PROJECT_DIR": "old-project", "AGENTFORGE_HARNESS": "old-marker",
    }
    if switch:
        parent["MO_HOOK_GAMMA"] = "fictional-gamma"
    original = dict(parent)
    monkeypatch.setattr(hooks, "os", SimpleNamespace(environ=parent, name=os.name))
    process = completed_process()
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", spawn)
    session.hooks.registrations = [registration(background=background)]

    async def scenario():
        outcome = await session.hooks.run("PreToolUse", tool_name="Read", tool_input={})
        await session.hooks.drain()
        return outcome

    outcome = asyncio.run(scenario())
    # 断言完整环境，避免只测内部集合而遗漏真正传给 spawn 的数据。
    assert spawn.await_count == 1
    assert spawn.call_args.kwargs["env"] == {
        "HOOK_SERVICE_TOKEN": "fictional-hook-service", "PLAIN_SETTING": "keep",
        "CLAUDE_PROJECT_DIR": str(tmp_path.resolve()), "AGENTFORGE_HARNESS": "1",
    }
    assert not outcome.blocked and not outcome.notices
    assert parent == original
    session.provider.stream.assert_not_called()


@pytest.mark.parametrize("platform", ["nt", "posix"])
def test_name_comparison_follows_platform_without_scrubbing_hook_service_tokens(
    tmp_path, monkeypatch, platform,
):
    parent = {"MODEL_AUTH": "fictional-upper", "model_auth": "fictional-lower",
              "HOOK_API_KEY": "fictional-service", "PATH": "fixture-path"}
    original = dict(parent)
    monkeypatch.setattr(hooks, "os", SimpleNamespace(environ=parent, name=platform))
    process = completed_process(b"ok")
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", spawn)
    runner = hooks.HookEngine([], "fixture", tmp_path / "log", tmp_path,
                              secret_env=frozenset({"model_auth"}))
    assert asyncio.run(runner._run_one(registration(), {}))[1:] == (0, "ok", "")
    expected = {"HOOK_API_KEY": "fictional-service", "PATH": "fixture-path",
                "CLAUDE_PROJECT_DIR": str(tmp_path), "AGENTFORGE_HARNESS": "1"}
    if platform == "posix":
        expected["MODEL_AUTH"] = "fictional-upper"
    assert spawn.call_args.kwargs["env"] == expected
    assert parent == original


def test_real_hook_and_descendant_receive_only_filtered_environment(tmp_path, monkeypatch):
    session = make_session(tmp_path, monkeypatch)
    parent = {"MO_HOOK_ALPHA": "fictional-alpha", "MO_HOOK_BETA": "fictional-beta",
              "HOOK_SERVICE_TOKEN": "fictional-service", "PLAIN_SETTING": "keep"}
    # Windows 默认 Shell 所需的系统路径可以继承；不复制真实凭证或整个父环境。
    if os.name == "nt":
        parent["SystemRoot"] = os.environ["SystemRoot"]
    monkeypatch.setattr(hooks, "os", SimpleNamespace(environ=parent, name=os.name))
    probe = (
        "import json, os; print(json.dumps({"
        "'alpha_absent': 'MO_HOOK_ALPHA' not in os.environ,"
        "'beta_absent': 'MO_HOOK_BETA' not in os.environ,"
        "'service': os.environ.get('HOOK_SERVICE_TOKEN'),"
        "'plain': os.environ.get('PLAIN_SETTING'),"
        "'project': os.environ.get('CLAUDE_PROJECT_DIR'),"
        "'marker': os.environ.get('AGENTFORGE_HARNESS')}))"
    )
    script = tmp_path / "hook probe.py"
    script.write_text(
        "import json, subprocess, sys\n"
        "payload = json.load(sys.stdin)\n"
        f"exec({probe!r})\n"
        f"child = subprocess.run([sys.executable, '-B', '-c', {probe!r}], "
        "capture_output=True, text=True, check=True, timeout=5)\n"
        "print(child.stdout.strip())\n"
        "print(json.dumps(payload))\n", encoding="utf-8",
    )
    args = [sys.executable, "-B", str(script)]
    command = subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
    payload = {"hook_event_name": "PreToolUse", "tool_input": {"file_path": "sample"}}
    result = asyncio.run(session.hooks._run_one(registration(command=command), payload))
    assert result[1] == 0, result[3]
    direct, descendant, received = [json.loads(line) for line in result[2].splitlines()]
    expected = {"alpha_absent": True, "beta_absent": True, "service": "fictional-service",
                "plain": "keep", "project": str(tmp_path.resolve()), "marker": "1"}
    assert direct == descendant == expected
    assert received == payload
    assert parent["MO_HOOK_ALPHA"] == "fictional-alpha"
    assert parent["MO_HOOK_BETA"] == "fictional-beta"
    session.provider.stream.assert_not_called()
