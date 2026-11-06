"""0079 固定清单：Session、CLI 与 Web 的退出入口；不启动模型、网络或浏览器。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from mo_harness.config import ModelSpec, Settings
from mo_harness.interfaces import cli
from mo_harness.interfaces.web import server as web
from mo_harness.runtime import loop
from mo_harness.security import processes
from mo_harness.security.hooks import HookOutcome


@pytest.fixture
def make_session(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(loop, "workspace_root", lambda: tmp_path / "workspace")
    monkeypatch.setattr(loop, "HARNESS_SECRET_ENV", set())

    def make():
        provider = Mock()
        provider.stream.side_effect = AssertionError("退出验收不能调用模型")
        return loop.Session(
            cwd=tmp_path, model=ModelSpec("fixture", "https://unused.invalid", "FAKE_KEY"),
            provider=provider, settings=Settings(sandbox="off", mcp_enabled=False),
            hook_settings=[], sessions_dir=tmp_path / "sessions", tools={}, skills={},
            commands={}, agents={}, system_prompt="退出验收",
        )

    return make


def test_session_end_failure_still_closes_all_resources_and_retry_does_not_replay(make_session, monkeypatch):
    async def scenario():
        session = make_session()
        end = AsyncMock(side_effect=ValueError("end-error"))
        monkeypatch.setattr(session.hooks, "run", end)
        hook_close = AsyncMock(side_effect=RuntimeError("hook-close-error"))
        monkeypatch.setattr(session.hooks, "close", hook_close)
        startups = AsyncMock()
        monkeypatch.setattr(session, "_retry_startups", startups)
        session.mcp = SimpleNamespace(close=AsyncMock())
        with pytest.raises(ValueError, match="end-error"):
            await session.close()
        hook_close.assert_awaited_once()
        startups.assert_awaited_once_with(final=True)
        session.mcp.close.assert_awaited_once()
        hook_close.side_effect = None
        await session.close()
        await session.close()
        assert end.await_count == 1 and hook_close.await_count == 2
        with pytest.raises(RuntimeError, match="关闭"):
            await session.start()

    asyncio.run(scenario())


def test_session_close_waits_for_turn_and_preserves_repeated_caller_cancel(make_session, monkeypatch):
    async def scenario():
        session = make_session()
        entered, cleaning, release = (asyncio.Event() for _ in range(3))
        order = []

        async def turn():
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cleaning.set()
                await release.wait()
                order.append("turn")

        async def event(name, **fields):
            order.append(name)
            return HookOutcome()

        monkeypatch.setattr(session.hooks, "run", event)
        session._turn_task = asyncio.create_task(turn())
        await entered.wait()
        closing = asyncio.create_task(session.close())
        await cleaning.wait()
        closing.cancel("first-close")
        await asyncio.sleep(0)
        closing.cancel("second-close")
        await asyncio.sleep(0)
        assert not closing.done() and order == []
        release.set()
        with pytest.raises(asyncio.CancelledError, match="first-close"):
            await closing
        assert order == ["turn", "SessionEnd"]
        assert session.hooks._close_task.done()
        await session.close()
        assert order == ["turn", "SessionEnd"]

    asyncio.run(scenario())


@pytest.mark.parametrize("branch", ["prompt", "repl", "web", "agent"])
def test_cli_failure_always_awaits_owned_resources(tmp_path, monkeypatch, branch):
    async def scenario():
        failure = ValueError(f"{branch}-failure")
        fake = SimpleNamespace(
            hooks=SimpleNamespace(close=AsyncMock()), _retry_startups=AsyncMock(), close=AsyncMock(),
            start=AsyncMock(side_effect=failure), connect_mcp=AsyncMock(),
            run_agent=AsyncMock(side_effect=failure), agents={"worker": object()}, bus=SimpleNamespace(subscribe=Mock()),
        )
        model = ModelSpec("fixture", "https://unused.invalid", "FAKE_KEY")
        monkeypatch.setattr(cli, "load_settings", lambda: Settings(mcp_enabled=False))
        monkeypatch.setattr(cli, "load_models", lambda: {model.id: model})
        monkeypatch.setattr(cli, "load_secrets", lambda: {})
        monkeypatch.setattr(cli, "api_key_for", lambda *args: "fictional")
        monkeypatch.setattr(cli, "Session", lambda **kwargs: fake)
        monkeypatch.setattr(cli, "repl", AsyncMock(side_effect=failure))
        monkeypatch.setattr(web, "serve", AsyncMock(side_effect=failure))
        args = SimpleNamespace(
            mode=None, allow=[], prompt="task" if branch != "repl" else "",
            agent="worker" if branch == "agent" else None, model="fixture", resume=None,
            cwd=tmp_path, no_mcp=True, no_hooks=True, web=branch == "web", open=False, port=0,
        )
        with pytest.raises(ValueError) as raised:
            await cli.run(args)
        assert raised.value is failure
        if branch == "agent":
            fake.close.assert_not_awaited()
            fake.hooks.close.assert_awaited_once()
            fake._retry_startups.assert_awaited_once_with(final=True)
        else:
            fake.close.assert_awaited_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("manage", [False, True])
def test_web_lifespan_preserves_external_ownership_and_cleans_start_failure(make_session, monkeypatch, manage):
    async def scenario():
        session = make_session()
        monkeypatch.setattr(session, "start", AsyncMock(side_effect=ValueError("start-error")))
        monkeypatch.setattr(session, "close", AsyncMock())
        manager = SimpleNamespace(close=AsyncMock())
        session.mcp = manager
        app = web.create_app(session, {}, "fictional-token", 0, manage_session=manage)
        if manage:
            with pytest.raises(ValueError, match="start-error"):
                async with app.router.lifespan_context(app):
                    pytest.fail("启动失败不能进入服务主体")
            session.close.assert_awaited_once()
            manager.close.assert_awaited_once()
        else:
            async with app.router.lifespan_context(app):
                pass
            session.start.assert_not_awaited()
            session.close.assert_not_awaited()
            manager.close.assert_not_awaited()
            assert session.mcp is manager

    asyncio.run(scenario())


def test_panel_closes_pending_and_remaining_sessions_after_one_failure(make_session, monkeypatch):
    async def scenario():
        first, pending = make_session(), make_session()
        manager = SimpleNamespace(close=AsyncMock())
        first.mcp = pending.mcp = manager
        panel = web.Panel(first, {}, "fictional-token")
        panel._pending_sessions.add(pending)
        monkeypatch.setattr(first, "close", AsyncMock(side_effect=ValueError("first-close-error")))
        monkeypatch.setattr(pending, "close", AsyncMock())
        with pytest.raises(ValueError, match="first-close-error"):
            await panel.shutdown(True)
        first.close.assert_awaited_once()
        pending.close.assert_awaited_once()
        manager.close.assert_awaited_once()
        assert not panel._pending_sessions and first.mcp is pending.mcp is None
        with pytest.raises(RuntimeError, match="关闭"):
            panel.add_tab(make_session())

    asyncio.run(scenario())


def test_web_serve_fallback_closes_panel_when_server_raises(make_session, monkeypatch):
    async def scenario():
        import uvicorn

        session = make_session()
        monkeypatch.setattr(session, "close", AsyncMock())
        monkeypatch.setattr(uvicorn, "Server", lambda _: SimpleNamespace(serve=AsyncMock(side_effect=ValueError("serve-error"))))
        with pytest.raises(ValueError, match="serve-error"):
            await web.serve(session, {}, 0)
        session.close.assert_awaited_once()

    asyncio.run(scenario())
