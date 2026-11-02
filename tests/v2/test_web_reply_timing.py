"""只验证Web展示时钟：不调用模型、不改变消息内容或权限。"""
import pytest

from mo_harness.core import events as ev
from mo_harness.core.messages import Message
from mo_harness.interfaces.web.server import Tab
from tests.v2.test_subagent_chat import context


@pytest.mark.parametrize("reason", ["done", "cancelled", "error"])
def test_full_turn_clock_and_history_identity(context, monkeypatch, reason):
    parent, tab, sent = context
    now = [10.0]
    monkeypatch.setattr("mo_harness.interfaces.web.server.time.monotonic", lambda: now[0])
    old = Message("assistant", "重复的回复")
    parent.messages.append(old)
    tab.on_event(ev.TurnStarted("问题"))
    assert sent[0]["reply_timing"] == {"elapsed_ms":0,"running":True,"reason":""}
    first = Message("assistant", "先检查。")
    second = Message("assistant", "重复的回复")
    parent.messages.extend([Message("user", "问题"), first, second])
    now[0] = 12.5
    snapshot = tab.state()
    assert snapshot["reply_timing"]["elapsed_ms"] == 2500
    assert snapshot["history"][0]["reply_timing"] is None
    assert snapshot["history"][-1]["reply_timing"]["running"]
    now[0] = 77.25  # 包含工具／人工审批等轮内等待，不按流式片段重新起算。
    tab.on_event(ev.TurnEnded(reason, "完成"))
    now[0] = 1000
    final = tab.state()
    expected = {"elapsed_ms":67250,"running":False,"reason":reason}
    assert final["reply_timing"] is None
    assert final["history"][-1]["reply_timing"] == expected
    assert final["history"][-2]["reply_timing"] == expected
    assert old.extra == first.extra == second.extra == {}
    parent.messages = [Message("assistant", "重复的回复")]
    assert tab.state()["history"][0]["reply_timing"] is None
    assert not tab._message_timings


def test_parent_and_child_clocks_are_independent(context, monkeypatch):
    _, tab, _ = context
    now = [10.0]
    monkeypatch.setattr("mo_harness.interfaces.web.server.time.monotonic", lambda: now[0])
    tab.on_event(ev.TurnStarted("父任务"))
    now[0] = 12
    tab.on_event(ev.SubagentStarted("worker", "sample", "子任务", "child", "task"))
    now[0] = 17
    state = tab.state()
    assert state["reply_timing"]["elapsed_ms"] == 7000
    assert state["subagents"][0]["reply_timing"]["elapsed_ms"] == 5000
    tab.on_event(ev.SubagentFinished("worker", "done", 1, "child"))
    now[0] = 20
    assert tab.state()["subagents"][0]["reply_timing"]["elapsed_ms"] == 5000
    assert tab.state()["reply_timing"]["elapsed_ms"] == 10000
    # 快照不得被未来时钟变化或其他页面修改污染。
    assert state["subagents"][0]["reply_timing"]["elapsed_ms"] == 5000


def test_untimed_restored_history_stays_unknown(context):
    parent, tab, _ = context
    parent.messages.append(Message("assistant", "来自旧转录"))
    assert tab.state()["history"][0]["reply_timing"] is None
