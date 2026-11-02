"""新会话激活只发给创建者；不用真实模型、MCP 或 Session。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from mo_harness.interfaces.web.server import Panel


class PanelStub:
    new_tab = Panel.new_tab
    broadcast = Panel.broadcast
    tabs_payload = Panel.tabs_payload

    def __init__(self, cwd):
        self.max_tabs = 4
        self.models = {"sample": SimpleNamespace(id="sample")}
        self.clients = set()
        self.tabs = {}
        self.created = []
        self.add_tab(self.factory(cwd, self.models["sample"]))

    @property
    def first(self):
        return next(iter(self.tabs.values()))

    def factory(self, cwd, model):
        async def start():
            await asyncio.sleep(0)  # 允许两个连接的创建请求交错。
        session = SimpleNamespace(cwd=cwd, requested_cwd=cwd, model=model, start=start)
        self.created.append(session)
        return session

    def add_tab(self, session):
        tab_id = f"t{len(self.tabs) + 1}"
        tab = SimpleNamespace(id=tab_id, label=f"会话 {len(self.tabs) + 1}", session=session,
                              busy=False, pending={})
        tab.state = lambda: {"type": "State", "tab": tab_id, "label": tab.label}
        tab.broadcast = lambda payload: self.broadcast({**payload, "tab": tab_id})
        self.tabs[tab_id] = tab
        return tab


def drain(queue):
    messages = []
    while not queue.empty():
        messages.append(queue.get_nowait())
    return messages


def test_creation_activation_only_reaches_requesting_connection(tmp_path):
    async def scenario():
        panel = PanelStub(tmp_path)
        owner, observer = asyncio.Queue(), asyncio.Queue()
        panel.clients.update([owner, observer])
        await panel.new_tab({"type": "tab_new", "model": "sample"}, owner)
        own, other = drain(owner), drain(observer)
        assert [m["active"] for m in own if "active" in m] == ["t2"]
        assert not any("active" in m for m in other)
        assert any(m["type"] == "State" and m["tab"] == "t2" for m in other)
        assert any(m["type"] == "Tabs" and len(m["tabs"]) == 2 for m in other)
        assert own[-1]["type"] == "Tabs" and own[-1]["active"] == "t2"
    asyncio.run(scenario())


def test_concurrent_creators_receive_distinct_private_activation(tmp_path):
    async def scenario():
        panel = PanelStub(tmp_path)
        left, right = asyncio.Queue(), asyncio.Queue()
        panel.clients.update([left, right])
        await asyncio.gather(panel.new_tab({"type": "tab_new"}, left),
                             panel.new_tab({"type": "tab_new"}, right))
        a = [m["active"] for m in drain(left) if "active" in m]
        b = [m["active"] for m in drain(right) if "active" in m]
        assert len(a) == len(b) == 1
        assert a[0] != b[0] and set(a + b) == {"t2", "t3"}
    asyncio.run(scenario())


@pytest.mark.parametrize("reason", ["limit", "missing_directory"])
def test_refusal_does_not_create_or_broadcast_activation(tmp_path, reason):
    async def scenario():
        panel = PanelStub(tmp_path)
        owner, observer = asyncio.Queue(), asyncio.Queue()
        panel.clients.update([owner, observer])
        message = {"type": "tab_new"}
        if reason == "limit":
            panel.max_tabs = 1
        else:
            message["cwd"] = str(tmp_path / "missing")
        await panel.new_tab(message, owner)
        assert len(panel.tabs) == 1 and len(panel.created) == 1
        assert observer.empty()
        reply = drain(owner)
        assert len(reply) == 1 and reply[0]["type"] == "Notice"
        assert "active" not in reply[0]
    asyncio.run(scenario())
