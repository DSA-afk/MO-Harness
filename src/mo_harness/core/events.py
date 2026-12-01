"""类型化事件总线：核心与前端通信的唯一方式。

终端 REPL 和浏览器面板均在此订阅。核心从不直接打印。
"仅事件"规则的唯一例外是审批，它需要返回答案；通过 ``Approver`` 协议处理。
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Protocol

# 只携带执行归属，不参与权限判断；异步任务各自持有上下文，结束时由调用方恢复。
active_tool_call: ContextVar[str] = ContextVar("active_tool_call", default="")
active_subagent: ContextVar[str] = ContextVar("active_subagent", default="")


@dataclass
class Event:
    pass


@dataclass
class TurnStarted(Event):
    prompt: str
    # Web 对话用同一事件向所有窗口交付图片；终端与旧调用默认无附件。
    images: tuple[str, ...] = ()


@dataclass
class TextDelta(Event):
    text: str


@dataclass
class ReasoningDelta(Event):
    text: str


@dataclass
class ToolStarted(Event):
    tool_use_id: str
    name: str
    input: dict[str, Any]


@dataclass
class ToolFinished(Event):
    tool_use_id: str
    name: str
    content: str
    is_error: bool


@dataclass
class HookContext(Event):
    """Hook 注入到模型上下文中的文本。"""

    event: str
    text: str


@dataclass
class HookBlocked(Event):
    event: str
    reason: str


@dataclass
class Notice(Event):
    """用户应看到但非模型输出的信息。"""

    level: str  # info | warn | error
    text: str


@dataclass
class UsageUpdated(Event):
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int | None
    context_window: int
    soft_budget: int

    @property
    def context_fraction(self) -> float:
        """下次请求开始时占窗口的比例：上次提示词加上上次回答。"""
        used = self.prompt_tokens + self.completion_tokens
        return used / self.context_window if self.context_window else 0.0


@dataclass
class TodosUpdated(Event):
    todos: list[dict[str, Any]]


@dataclass
class SubagentStarted(Event):
    agent: str
    model: str
    prompt: str
    run_id: str = ""
    tool_use_id: str = ""


@dataclass
class SubagentFinished(Event):
    agent: str
    reason: str
    tool_calls: int
    run_id: str = ""


@dataclass
class SubagentEvent(Event):
    """子会话的可见事件；封装后不会混入父会话正文或用量。"""

    run_id: str
    event: Event


@dataclass
class Compacted(Event):
    trigger: str  # manual | auto
    summary: str
    messages_before: int


@dataclass
class FilesTouched(Event):
    """本次会话中工具读取或写入的项目文件，最新的在前。"""

    paths: list[str]


@dataclass
class PlanProposed(Event):
    plan: str


@dataclass
class PlanResolved(Event):
    approved: bool


@dataclass
class ModeChanged(Event):
    mode: str


@dataclass
class ModelChanged(Event):
    model: str

@dataclass
class ModelRequestUpdated(Event):
    """一次模型请求的阶段指标，data 携带请求与尝试身份。"""

    data: dict[str, Any]


@dataclass
class HarnessStageUpdated(Event):
    """后台阶段边界只携带计时身份和单调耗时，不携带请求正文。"""

    stage: str
    observation_id: str
    finished: bool
    duration_seconds: float | None = None

@dataclass
class TurnEnded(Event):
    reason: str  # done | cancelled | error | stop_blocks_exhausted
    text: str = ""


Listener = Callable[[Event], None]


@dataclass
class EventBus:
    _listeners: list[Listener] = field(default_factory=list)

    def subscribe(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def emit(self, event: Event) -> None:
        for listener in self._listeners:
            listener(event)


class Approver(Protocol):
    async def ask(self, tool_name: str, tool_input: dict[str, Any], reason: str) -> bool: ...


class DenyAll:
    """无头运行的审批规则：任何需要人工介入的事项都会被拒绝"""

    async def ask(self, tool_name: str, tool_input: dict[str, Any], reason: str) -> bool:
        return False
