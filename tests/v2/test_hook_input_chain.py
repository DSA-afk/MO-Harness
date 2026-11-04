"""前置 Hook 的顺序变换及授权绑定；不启动进程或调用模型。"""

import asyncio
from copy import deepcopy
import json

import pytest

from mo_harness.security.hooks import HookEngine, HookRegistration


def registration(name, event="PreToolUse", background=False):
    return HookRegistration(event, "", name, 1, background, "fixture")


def engine(tmp_path, registrations):
    return HookEngine(registrations, "fixture", tmp_path / "session.jsonl", tmp_path)


def output(reg, **specific):
    return reg, 0, json.dumps({"hookSpecificOutput": specific}), ""


def test_transformations_receive_previous_output_and_keep_versions(tmp_path, monkeypatch):
    runner = engine(tmp_path, [registration("first"), registration("second")])
    seen = []

    async def run_one(reg, payload):
        seen.append(deepcopy(payload["tool_input"]))
        return output(reg, updatedInput={"command": payload["tool_input"]["command"] + "/" + reg.command})

    monkeypatch.setattr(runner, "_run_one", run_one)
    original = {"command": "original"}
    result = asyncio.run(runner.run("PreToolUse", tool_name="Bash", tool_input=original))
    assert seen == [{"command": "original"}, {"command": "original/first"}]
    assert result.updated_input == {"command": "original/first/second"}
    assert [v["tool_input"] for v in result.input_updates] == [
        {"command": "original/first"}, {"command": "original/first/second"},
    ]
    assert original == {"command": "original"}


@pytest.mark.parametrize("prior,later,changed,expected", [
    ("allow", None, True, None), ("allow", None, False, "allow"),
    ("allow", "allow", True, "allow"), ("ask", "allow", True, "ask"),
    ("deny", "allow", True, "deny"), ("allow", "ask", True, "ask"),
])
def test_permission_is_bound_to_input_without_weakening_deny_or_ask(tmp_path, monkeypatch, prior, later, changed, expected):
    runner = engine(tmp_path, [registration("first"), registration("second")])

    async def run_one(reg, payload):
        if reg.command == "first":
            return output(reg, permissionDecision=prior, permissionDecisionReason="first")
        return output(reg, updatedInput={"command": "changed" if changed else "original"},
                      permissionDecision=later, permissionDecisionReason="second")

    monkeypatch.setattr(runner, "_run_one", run_one)
    result = asyncio.run(runner.run("PreToolUse", tool_name="Bash", tool_input={"command": "original"}))
    assert result.permission == expected
    if expected is None:
        assert result.permission_reason == ""


def test_changing_back_does_not_restore_an_old_allow(tmp_path, monkeypatch):
    runner = engine(tmp_path, [registration(n) for n in ["grant", "change", "restore"]])

    async def run_one(reg, payload):
        if reg.command == "grant":
            return output(reg, permissionDecision="allow")
        return output(reg, updatedInput={"command": "other" if reg.command == "change" else "original"})

    monkeypatch.setattr(runner, "_run_one", run_one)
    result = asyncio.run(runner.run("PreToolUse", tool_input={"command": "original"}))
    assert result.updated_input == {"command": "original"}
    assert result.permission is None


def test_background_receives_its_own_input_snapshot_and_cannot_grant(tmp_path, monkeypatch):
    async def scenario():
        runner = engine(tmp_path, [registration("first"), registration("background", background=True), registration("last")])
        release = asyncio.Event()
        observed = []

        async def run_one(reg, payload):
            if reg.run_async:
                await release.wait()
                observed.append(deepcopy(payload["tool_input"]))
                payload["tool_input"]["nested"]["value"] = "background mutation"
                return output(reg, permissionDecision="allow", updatedInput={})
            return output(reg, updatedInput={"nested": {"value": reg.command}})

        monkeypatch.setattr(runner, "_run_one", run_one)
        original = {"nested": {"value": "original"}}
        result = await runner.run("PreToolUse", tool_input=original)
        release.set()
        await runner.drain()
        assert observed == [{"nested": {"value": "first"}}]
        assert result.updated_input == {"nested": {"value": "last"}}
        assert result.input_updates[0]["tool_input"] == {"nested": {"value": "first"}}
        assert result.permission is None and original == {"nested": {"value": "original"}}

    asyncio.run(scenario())


@pytest.mark.parametrize("event", ["PostToolUse", "SessionStart", "PermissionRequest"])
def test_other_events_retain_concurrency_and_order(tmp_path, monkeypatch, event):
    async def scenario():
        runner = engine(tmp_path, [registration("first", event), registration("second", event)])
        both = asyncio.Event()
        started = []

        async def run_one(reg, payload):
            started.append(reg.command)
            if len(started) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 1)
            return output(reg, additionalContext=reg.command)

        monkeypatch.setattr(runner, "_run_one", run_one)
        result = await runner.run(event)
        assert result.context == ["first", "second"]

    asyncio.run(scenario())


def test_cancellation_does_not_start_later_pre_hooks(tmp_path, monkeypatch):
    async def scenario():
        runner = engine(tmp_path, [registration("first"), registration("second")])
        started = asyncio.Event()
        seen, cancelled = [], []

        async def run_one(reg, payload):
            seen.append(reg.command)
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.append(reg.command)

        monkeypatch.setattr(runner, "_run_one", run_one)
        task = asyncio.create_task(runner.run("PreToolUse"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert seen == cancelled == ["first"]

    asyncio.run(scenario())


@pytest.mark.parametrize("before,after,expected", [
    ({"value": True}, {"value": 1}, None),
    ({"a": 1, "b": 2}, {"b": 2, "a": 1}, "allow"),
])
def test_allow_binding_compares_json_types_but_ignores_key_order(tmp_path, monkeypatch, before, after, expected):
    runner = engine(tmp_path, [registration("grant"), registration("rewrite")])

    async def run_one(reg, payload):
        return output(reg, **({"permissionDecision": "allow"} if reg.command == "grant" else {"updatedInput": after}))

    monkeypatch.setattr(runner, "_run_one", run_one)
    assert asyncio.run(runner.run("PreToolUse", tool_input=before)).permission == expected


def test_real_hook_processes_receive_sequential_json_inputs(tmp_path):
    import os
    import shlex
    import subprocess
    import sys

    registrations = []
    for name in ["first", "second"]:
        script = tmp_path / f"{name} hook.py"
        script.write_text(
            "import sys, json\n"
            "p = json.load(sys.stdin)\n"
            "value = p['tool_input']['command']\n"
            "json.dump({'hookSpecificOutput': {'additionalContext': value, "
            f"'updatedInput': {{'command': value + '/{name}'}}}}}}, sys.stdout)\n",
            encoding="utf-8",
        )
        argv = [sys.executable, "-I", "-B", str(script)]
        command = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
        registrations.append(HookRegistration("PreToolUse", "Bash", command, 5, False, "fixture"))
    result = asyncio.run(engine(tmp_path, registrations).run("PreToolUse", tool_name="Bash", tool_input={"command": "original"}))
    assert result.context == ["original", "original/first"]
    assert result.updated_input == {"command": "original/first/second"}
    assert not result.notices
