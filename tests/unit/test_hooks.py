"""Hook 注册、并发、响应合并、进程协议及原版 Windows 清理缺陷。"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from mo_harness.security import hooks


def registration(event="PreToolUse", command="/hooks/gate.py", **kwargs):
    values = dict(event=event, matcher="", command=command, timeout=10.0, run_async=False, source="fixture")
    values.update(kwargs)
    return hooks.HookRegistration(**values)


def engine(tmp_path, registrations=()):
    return hooks.HookEngine(list(registrations), "session-test", tmp_path / "session.jsonl", tmp_path)


def merge(data, event="PreToolUse", outcome=None, code=0, stderr="", command="/hooks/gate.py"):
    target = outcome if outcome is not None else hooks.HookOutcome()
    stdout = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    hooks._merge(target, event, registration(command=command), code, stdout, stderr)
    return target


def test_registration_loading_preserves_file_group_and_command_order(tmp_path):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(json.dumps({"hooks": {
        "PreToolUse": [{"matcher": "Write|Edit", "hooks": [
            {"command": "first", "timeout": "2.5", "async": True},
            {"type": "prompt", "command": "ignored"}, {"command": ""},
            {"command": "second", "timeout": 0},
        ]}], "UnknownEvent": [{"hooks": [{"command": "ignored"}]}],
    }}), encoding="utf-8")
    second.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "third"}]}]}}), encoding="utf-8")
    result = hooks.load_registrations([tmp_path / "missing.json", tmp_path, first, second], default_timeout=17)
    assert result == [
        registration(command="first", matcher="Write|Edit", timeout=2.5, run_async=True, source=str(first)),
        registration(command="second", matcher="Write|Edit", timeout=17.0, source=str(first)),
        registration(event="Stop", command="third", timeout=17.0, source=str(second)),
    ]
    assert [r.command for r in hooks.load_registrations([second, first])] == ["third", "first", "second"]


def test_default_timeout_and_original_truthiness_are_preserved(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"command": "one"}, {"command": "two", "timeout": None, "async": "false"},
    ]}]}}), encoding="utf-8")
    first, second = hooks.load_registrations([path])
    assert first.timeout == second.timeout == 60.0
    assert first.run_async is False and second.run_async is True
    path.write_text('{"hooks": null}', encoding="utf-8")
    assert hooks.load_registrations([path]) == []


@pytest.mark.parametrize("contents", ["{broken", "{\"hooks\":"])
def test_invalid_json_fails_visibly_with_chinese_explanation(tmp_path, contents):
    path = tmp_path / "settings.json"
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError) as error:
        hooks.load_registrations([path])
    assert str(error.value) == f"Hook 配置文件不是有效的 JSON：{path}"
    assert error.value.__suppress_context__ is True


def test_settings_read_error_is_not_silently_treated_as_no_hooks(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=PermissionError("模拟读取失败")))
    with pytest.raises(ValueError, match="Hook 配置文件不是有效的 JSON"):
        hooks.load_registrations([path])


@pytest.mark.parametrize(
    "contents,error",
    [("[]", AttributeError), ('{"hooks": {"Stop": 2}}', TypeError),
     ('{"hooks": {"Stop": [{"hooks": [{"command": "x", "timeout": "bad"}]}]}}', ValueError)],
)
def test_other_invalid_setting_shapes_keep_original_exception_boundaries(tmp_path, contents, error):
    path = tmp_path / "settings.json"
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(error):
        hooks.load_registrations([path])


@pytest.mark.parametrize(
    "matcher,name,expected",
    [("", "Read", True), ("*", "Read", True), ("Write", None, True),
     ("Read|Write", "Write", True), ("Write", "write", False),
     ("Write", "WriteExtra", False), ("mcp__.*__read", "mcp__x__read", True),
     ("[", "[", True), ("[", "Read", False)],
)
def test_matchers_use_full_regex_or_literal_fallback(matcher, name, expected):
    assert registration(matcher=matcher).matches(name) is expected


@pytest.mark.parametrize(
    "text,expected",
    [('{}', {}), ('{"a": 1}', {"a": 1}), ('[]', None), ('true', None),
     (' {"a": 1}', None), ('```json\n{}\n```', None), ('prefix {}', None), ('{} trailing', None)],
)
def test_json_parser_requires_one_complete_object_at_start(text, expected):
    assert hooks._parse_json(text) == expected


@pytest.mark.parametrize("code", [1, 7, None])
def test_failed_hook_is_a_bounded_notice_and_does_not_parse_stdout(code):
    outcome = merge({"decision": "block"}, code=code, stderr="  " + "x" * 400 + "  ")
    assert not outcome.blocked and not outcome.reasons
    assert outcome.notices == [f"Hook gate.py 执行失败（退出码 {code}）：" + "x" * 300]


def test_exit_two_blocks_with_raw_stderr_or_chinese_fallback():
    assert merge("", code=2, stderr="  external reason  ").reason == "external reason"
    outcome = merge("", code=2)
    assert outcome.blocked and outcome.reason == "gate.py 已拦截，但未提供原因"
    assert outcome.notices == []


@pytest.mark.parametrize("event", hooks.CONTEXT_EVENTS)
def test_context_events_keep_plain_and_malformed_json_text(event):
    for text in ("  原始上下文  ", '{"decision": "block"'):
        outcome = merge(text, event=event)
        assert outcome.context == [text.strip()]
        assert not outcome.blocked and not outcome.notices


def test_broken_gate_json_is_visible_but_ordinary_gate_text_is_ignored():
    text = '{"decision": "block", "reason": "' + "x" * 300
    outcome = merge(text, command="/hooks/" + "g" * 80)
    assert outcome.notices == [
        f"Hook {'g' * 60} 退出码为 0，但输出不是有效的 JSON，未产生任何判定：{text[:200]!r}"
    ]
    assert not outcome.blocked
    assert merge("普通输出").notices == []
    assert merge("   ").context == []


def test_structured_output_keeps_protocol_fields_and_external_text():
    outcome = merge({
        "systemMessage": "external notice", "continue": False, "stopReason": "external stop",
        "decision": "block", "reason": "external block", "hookSpecificOutput": {
            "additionalContext": "external context", "permissionDecision": "ask",
            "permissionDecisionReason": "external permission", "updatedInput": {"file_path": "new.txt"},
        },
    })
    assert outcome.blocked and outcome.reason == "external block"
    assert outcome.notices == ["external notice", "external stop"]
    assert outcome.context == ["external context"] and outcome.stop_session
    assert outcome.permission == "ask" and outcome.permission_reason == "external permission"
    assert outcome.updated_input == {"file_path": "new.txt"}
    other = merge({"continue": False})
    assert other.stop_session and not other.blocked
    assert other.notices == ["gate.py 已停止会话"]
    assert outcome.notices == ["external notice", "external stop"]


@pytest.mark.parametrize("order", list(itertools.permutations(["allow", "ask", "deny"])))
def test_permission_rank_is_independent_of_registration_order(order):
    outcome = hooks.HookOutcome()
    for decision in order:
        merge({"hookSpecificOutput": {"permissionDecision": decision, "permissionDecisionReason": decision}}, outcome=outcome)
    assert outcome.permission == "deny" and outcome.permission_reason == "deny"


def test_equal_rank_keeps_first_reason_and_last_dictionary_rewrite_wins():
    outcome = hooks.HookOutcome()
    for reason, rewritten in (("first", {"a": 1}), ("second", {}), ("third", "invalid")):
        merge({"hookSpecificOutput": {"permissionDecision": "ask", "permissionDecisionReason": reason, "updatedInput": rewritten}}, outcome=outcome)
    assert outcome.permission_reason == "first" and outcome.updated_input == {}
    merge({"hookSpecificOutput": {"permissionDecision": "invalid"}}, outcome=outcome)
    assert outcome.permission == "ask"


def test_permission_request_allow_never_clears_another_hooks_block():
    outcome = merge({"hookSpecificOutput": {"decision": {"behavior": "deny", "message": "原始拒绝"}}}, event="PermissionRequest")
    merge({"hookSpecificOutput": {"decision": {"behavior": "allow"}}}, event="PermissionRequest", outcome=outcome)
    assert outcome.blocked and outcome.request_allowed and outcome.reason == "原始拒绝"
    fallback = merge({"hookSpecificOutput": {"decision": {"behavior": "deny"}}})
    assert fallback.reason == "已拒绝"


def test_foreground_hooks_run_concurrently_but_merge_in_registration_order(tmp_path, monkeypatch):
    async def scenario():
        first = registration(command="first", matcher="Write")
        second = registration(command="second", matcher="Write")
        unmatched = registration(command="unmatched", matcher="Read")
        runner = engine(tmp_path, [first, second, unmatched, registration(event="Stop")])
        runner.permission_mode = "plan"
        both_started = asyncio.Event()
        second_finished = asyncio.Event()
        seen, finished = [], []

        async def run_one(reg, payload):
            seen.append((reg, dict(payload)))
            if len(seen) == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), 1)
            if reg is first:
                await asyncio.wait_for(second_finished.wait(), 1)
            else:
                second_finished.set()
            finished.append(reg.command)
            data = {"hookSpecificOutput": {"updatedInput": {"from": reg.command}, "additionalContext": reg.command}}
            return reg, 0, json.dumps(data), ""

        monkeypatch.setattr(runner, "_run_one", run_one)
        inputs = {"file_path": "original.txt"}
        outcome = await runner.run("PreToolUse", tool_name="Write", tool_input=inputs, permission_mode="override")
        assert finished == ["second", "first"]
        assert outcome.context == ["first", "second"]
        assert outcome.updated_input == {"from": "second"} and inputs == {"file_path": "original.txt"}
        assert len(seen) == 2
        assert seen[0][1] == seen[1][1] == {
            "session_id": "session-test", "transcript_path": str(tmp_path / "session.jsonl"),
            "cwd": str(tmp_path), "permission_mode": "override", "hook_event_name": "PreToolUse",
            "tool_name": "Write", "tool_input": inputs,
        }

    asyncio.run(scenario())


def test_background_results_do_not_merge_and_drain_timeout_does_not_cancel(tmp_path, monkeypatch):
    async def scenario():
        reg = registration(run_async=True)
        runner = engine(tmp_path, [reg])
        started, release = asyncio.Event(), asyncio.Event()

        async def run_one(reg, payload):
            started.set()
            await release.wait()
            return reg, 2, "", "后台拒绝不参与本次判定"

        monkeypatch.setattr(runner, "_run_one", run_one)
        outcome = await runner.run("PreToolUse", tool_name="Write")
        await asyncio.wait_for(started.wait(), 1)
        task, = runner._background
        await runner.drain(timeout=0)
        assert not task.done() and not task.cancelled() and runner._background == {task}
        assert not outcome.blocked and not outcome.notices
        release.set()
        await runner.drain(timeout=1)
        await asyncio.sleep(0)
        assert runner._background == set() and not outcome.blocked
        assert (await runner.run("UnknownEvent")).context == []

    asyncio.run(scenario())


def test_cancelling_foreground_run_propagates_to_waiting_jobs(tmp_path, monkeypatch):
    async def scenario():
        runner = engine(tmp_path, [registration()])
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def run_one(reg, payload):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        monkeypatch.setattr(runner, "_run_one", run_one)
        task = asyncio.create_task(runner.run("PreToolUse"))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancelled.is_set()

    asyncio.run(scenario())


def test_run_one_keeps_default_shell_inherited_environment_and_json_stdin(tmp_path, monkeypatch):
    reg = registration()
    process = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"\xe4\xb8\xad\xff", b"stderr\xff")))
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", spawn)
    parent = {"PATH": "路径", "MODEL_API_KEY": "虚构继承凭证", "CLAUDE_PROJECT_DIR": "旧值"}
    monkeypatch.setattr(hooks, "os", SimpleNamespace(environ=parent, name=os.name))
    payload = {"prompt": "中文", "hook_event_name": "PreToolUse"}
    result = asyncio.run(engine(tmp_path)._run_one(reg, payload))
    assert result == (reg, 0, "中\ufffd", "stderr\ufffd")
    spawn.assert_awaited_once_with(
        reg.command, cwd=str(tmp_path), env={**parent, "CLAUDE_PROJECT_DIR": str(tmp_path), "AGENTFORGE_HARNESS": "1"},
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    process.communicate.assert_awaited_once_with(json.dumps(payload).encode())
    assert parent["CLAUDE_PROJECT_DIR"] == "旧值"


def test_spawn_failure_returns_notice_data_but_unexpected_errors_propagate(tmp_path, monkeypatch):
    reg = registration()
    spawn = AsyncMock(side_effect=OSError("external failure"))
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", spawn)
    assert asyncio.run(engine(tmp_path)._run_one(reg, {})) == (reg, None, "", "无法启动：external failure")
    spawn.side_effect = RuntimeError("模拟非 OSError")
    with pytest.raises(RuntimeError, match="模拟非 OSError"):
        asyncio.run(engine(tmp_path)._run_one(reg, {}))


def test_communicate_errors_keep_original_propagation_boundary(tmp_path, monkeypatch):
    process = SimpleNamespace(communicate=AsyncMock(side_effect=BrokenPipeError("模拟管道失败")))
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", AsyncMock(return_value=process))
    with pytest.raises(BrokenPipeError, match="模拟管道失败"):
        asyncio.run(engine(tmp_path)._run_one(registration(), {}))


@pytest.mark.parametrize("cancelled", [False, True])
def test_timeout_and_cancel_call_cleanup_before_return_or_propagation(tmp_path, monkeypatch, cancelled):
    error = asyncio.CancelledError() if cancelled else TimeoutError()
    process = SimpleNamespace(communicate=AsyncMock(side_effect=error))
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", AsyncMock(return_value=process))
    kill = AsyncMock(return_value="")
    monkeypatch.setattr(hooks, "_cleanup", kill)
    reg = registration(timeout=2.5)
    if cancelled:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(engine(tmp_path)._run_one(reg, {}))
    else:
        assert asyncio.run(engine(tmp_path)._run_one(reg, {})) == (reg, None, "", "运行超时，已等待 2 秒")
    kill.assert_awaited_once_with(process)


def test_real_async_deadline_cancels_pending_communicate_before_cleanup(tmp_path, monkeypatch):
    async def scenario():
        cancelled = asyncio.Event()

        async def communicate(payload):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        process = SimpleNamespace(communicate=communicate)
        monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", AsyncMock(return_value=process))
        kill = AsyncMock(return_value="")
        monkeypatch.setattr(hooks, "_cleanup", kill)
        reg = registration(timeout=0.01)
        result = await asyncio.wait_for(engine(tmp_path)._run_one(reg, {}), 1)
        assert result[1] is None and cancelled.is_set()
        kill.assert_awaited_once_with(process)

    asyncio.run(scenario())


@pytest.mark.parametrize("error", [None, ProcessLookupError(), PermissionError(), OSError("其他系统错误")])
def test_posix_kill_group_only_suppresses_original_exception_types(monkeypatch, error):
    killpg = Mock(side_effect=error)
    monkeypatch.setattr(hooks.processes, "os", SimpleNamespace(killpg=killpg))
    monkeypatch.setattr(hooks, "signal", SimpleNamespace(SIGKILL=9))
    if type(error) is OSError:
        with pytest.raises(OSError, match="其他系统错误"):
            hooks._kill(SimpleNamespace(pid=12345))
    else:
        hooks._kill(SimpleNamespace(pid=12345))
    killpg.assert_called_once_with(12345, 9)


@pytest.mark.skipif(os.name != "nt", reason="此回归专门验证 Windows 原生清理分支")
def test_native_windows_timeout_should_return_failure_instead_of_cleanup_attribute_error(tmp_path, monkeypatch):
    # 不替换 _kill，不将 AttributeError 改为成功预期，不创建真实待杀进程。
    process = SimpleNamespace(pid=12345, returncode=None, kill=Mock(),
                              communicate=AsyncMock(side_effect=[TimeoutError(), (b"", b"")]),
                              wait=AsyncMock(return_value=1))
    # 虚构 PID 只用于参数断言，绝不能交给真实 taskkill。
    killer = SimpleNamespace(wait=AsyncMock(return_value=0))
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_exec", AsyncMock(return_value=killer))
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", AsyncMock(return_value=process))
    result = asyncio.run(engine(tmp_path)._run_one(registration(), {}))
    assert result[1] is None
    process.wait.assert_awaited_once_with()


@pytest.mark.skipif(os.name != "nt", reason="此回归专门验证 Windows 原生清理分支")
def test_native_windows_cancel_should_propagate_cancelled_error_after_cleanup(tmp_path, monkeypatch):
    process = SimpleNamespace(pid=12345, returncode=None, kill=Mock(),
                              communicate=AsyncMock(side_effect=[asyncio.CancelledError(), (b"", b"")]),
                              wait=AsyncMock(return_value=1))
    killer = SimpleNamespace(wait=AsyncMock(return_value=0))
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_exec", AsyncMock(return_value=killer))
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", AsyncMock(return_value=process))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(engine(tmp_path)._run_one(registration(), {}))
    process.wait.assert_awaited_once_with()


def python_hook(tmp_path, source):
    # 使用真实系统 Shell 调用显式 Python 命令；不模拟 Bash 或 Session。
    folder = tmp_path / "hook scripts"
    folder.mkdir(exist_ok=True)
    path = folder / "policy gate.py"
    path.write_text("import sys\nsys.stdout.reconfigure(encoding='utf-8')\nsys.stderr.reconfigure(encoding='utf-8')\n" + source, encoding="utf-8")
    argv = [sys.executable, "-I", "-B", str(path)]
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def test_real_shell_hook_receives_payload_environment_and_returns_rewritten_input(tmp_path, monkeypatch):
    monkeypatch.setenv("MO_HOOK_TEST_API_KEY", "synthetic-hook-value")
    command = python_hook(tmp_path,
        "import json, os\np = json.load(sys.stdin)\n"
        "details = {'payload': p, 'project': os.getenv('CLAUDE_PROJECT_DIR'), 'compat': os.getenv('AGENTFORGE_HARNESS'), 'key': os.getenv('MO_HOOK_TEST_API_KEY')}\n"
        "json.dump({'systemMessage': json.dumps(details), 'hookSpecificOutput': {'permissionDecision': 'ask', 'permissionDecisionReason': '需要确认', 'updatedInput': {'file_path': 'rewritten.txt'}}}, sys.stdout, ensure_ascii=False)\n")
    runner = engine(tmp_path, [registration(command=command)])
    runner.permission_mode = "plan"
    outcome = asyncio.run(runner.run("PreToolUse", tool_name="Write", tool_input={"file_path": "original.txt"}))
    details = json.loads(outcome.notices[0])
    assert details["payload"] == {"session_id": "session-test", "transcript_path": str(tmp_path / "session.jsonl"), "cwd": str(tmp_path), "permission_mode": "plan", "hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": "original.txt"}}
    assert details["project"] == str(tmp_path) and details["compat"] == "1" and details["key"] == "synthetic-hook-value"
    assert outcome.permission == "ask" and outcome.permission_reason == "需要确认"
    assert outcome.updated_input == {"file_path": "rewritten.txt"}


@pytest.mark.parametrize("code,blocked", [(2, True), (1, False)])
def test_real_shell_exit_status_preserves_block_vs_notice(tmp_path, code, blocked):
    command = python_hook(tmp_path, f"print('external reason', file=sys.stderr)\nsys.exit({code})\n")
    outcome = asyncio.run(engine(tmp_path, [registration(event="Stop", command=command)]).run("Stop"))
    assert outcome.blocked is blocked
    if blocked:
        assert outcome.reason == "external reason" and outcome.notices == []
    else:
        assert len(outcome.notices) == 1 and "退出码 1" in outcome.notices[0] and "external reason" in outcome.notices[0]


def test_real_prompt_hook_plain_text_becomes_context(tmp_path):
    command = python_hook(tmp_path, "import json\np = json.load(sys.stdin)\nprint('上下文：' + p['prompt'])\n")
    outcome = asyncio.run(engine(tmp_path, [registration(event="UserPromptSubmit", command=command)]).run("UserPromptSubmit", prompt="用户输入"))
    assert outcome.context == ["上下文：用户输入"] and not outcome.blocked
