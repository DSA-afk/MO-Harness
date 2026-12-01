"""代理会话：每个前端驱动的单轮状态机。

一轮的流程：运行提示词 Hook、流式调用模型、在权限检查和工具 Hook 之后
执行工具调用、再次流式调用，当模型停止时运行 Stop Hook。Stop Hook 可以
拦截；其原因会返回给模型，轮次在 ``stop_hook_active`` 置位后继续，
最多拦截 ``max_stop_blocks`` 次。
"""

from __future__ import annotations

import logging
import time
import asyncio
import contextlib
import hashlib
import json
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from mo_harness.config import ModelSpec, Settings, config_dir, workspace_root
from mo_harness.context.context import ContextMeter, build_system_prompt
from mo_harness.context.observation_pack import pack_observations
from mo_harness.context.task_facts import task_facts
from mo_harness.core import events as ev
from mo_harness.core.messages import (
    Block,
    Message,
    assistant_from_turn,
    text_block,
    tool_result_block,
)
from mo_harness.core.streaming import StreamAssembler
from mo_harness.extensions.agents import (
    Agent,
    TaskTool,
    agent_roots,
    load_agents,
    resolve_model,
)
from mo_harness.extensions.mcp_client import HARNESS_SECRET_ENV, McpManager
from mo_harness.extensions.skills import (
    Command,
    Skill,
    SkillTool,
    command_roots,
    load_commands,
    load_skills,
    skill_roots,
    skills_prompt,
)
from mo_harness.providers.client import Provider, ProviderError
from mo_harness.providers.request_policy import request_chunks, request_size
from mo_harness.runtime.executor import (
    check_tool_permission,
    merge_pretool_permission,
    recovery_capability,
    request_tool_approval,
    run_posttool_hook,
    run_tool_call,
)
from mo_harness.runtime.recovery import recover_history
from mo_harness.security import processes
from mo_harness.security.hooks import HookEngine, load_registrations
from mo_harness.security.permissions import Permissions, load_extra_deny
from mo_harness.security.sandbox import Sandbox
from mo_harness.storage.execution_store import ExecutionConflict, ExecutionStore, ExecutionStoreError
from mo_harness.storage.task_store import TaskStore
from mo_harness.storage.work_state import read_work_state
from mo_harness.storage.transcript import (
    Transcript, compacted_view, has_only_projected_events, last_compact_input,
    load_messages, usage_to_anthropic,
)
from mo_harness.tasks.managed_agent import ManagedReviewTask, ReviewQueued
from mo_harness.tasks.models import ContractError, InvocationStatus, JsonObject, SessionRecord, TaskStatus, ToolInvocation
from mo_harness.tools import Tool, ToolContext, ToolResult, default_tools
from mo_harness.tools.search import ToolSearch

TOOL_CRASHES = (OSError, ValueError, RuntimeError, KeyError, TypeError, UnicodeError)


def default_hook_settings(cwd: Path) -> list[Path]:
    """其 Hook 生效的配置文件：用户的、工作区的、项目的。"""
    # 按原优先级收集候选路径；这里不检查配置文件是否存在。
    candidates = [
        Path.home() / ".claude" / "settings.json",
        workspace_root() / ".claude" / "settings.json",
        cwd / ".claude" / "settings.json",
        config_dir() / "hooks.json",
    ]
    unique: list[Path] = []
    for path in candidates:
        # 以解析后的路径去重，保留首次出现的原 Path 对象和顺序。
        if path.resolve() not in [p.resolve() for p in unique]:
            unique.append(path)
    return unique


COMPACT_PROMPT = """\
撰写本对话的摘要，该摘要将替换原历史：此消息之后，上方历史将被删除，仅保留你的摘要。按以下顺序包含：
1. 用户的要求，在措辞重要处使用用户原话，以及任何持久指令。
2. 已完成的工作：读取、创建和修改的文件（完整路径），运行的命令及其结果。
3. 做出的决策及原因；失败的方法及原因。
4. 后续需要的事实（名称、数字、错误消息、ID）。
5. 任务列表及各项的状态。
6. 确切的下一步操作。
不要调用工具，仅回答摘要。"""

SUBAGENT_HOOK_EVENTS = ("PreToolUse", "PostToolUse", "PermissionRequest")
FORWARDED = (ev.Notice, ev.HookBlocked, ev.FilesTouched)  # 子代理事件，用户应可见

PLAN_MODE_NOTE = (
    "规划模式已开启。仅使用读取工具进行调研；不要编辑文件或运行会修改内容的命令。"
    "计划完成后，调用 ExitPlanMode 提交计划。"
)

def reminder(text: str) -> str:
    return f"<system-reminder>\n{text}\n</system-reminder>"


# 修复循环刹车将以下工具视为修改代码和查看内容的工具。
EDIT_TOOLS = frozenset({"Edit", "Write", "NotebookEdit"})
LOOK_TOOLS = frozenset({"Read", "Grep", "Glob", "WebFetch", "WebSearch", "Task"})


class Session:
    def __init__(
        self,
        cwd: Path,
        model: ModelSpec,
        provider: Provider,
        settings: Settings | None = None,
        approver: ev.Approver | None = None,
        bus: ev.EventBus | None = None,
        hook_settings: list[Path] | None = None,
        resume_from: Path | None = None,
        sessions_dir: Path | None = None,
        tools: dict[str, Tool] | None = None,
        system_prompt: str | None = None,
        mcp: McpManager | None = None,
        skills: dict[str, Skill] | None = None,
        commands: dict[str, Command] | None = None,
        agents: dict[str, Agent] | None = None,
        models: dict[str, ModelSpec] | None = None,
        resume_execution: ExecutionStore | None = None,
        resume_session_id: str | None = None,
        registered_session: SessionRecord | None = None,
        execution_guard: Callable[[], None] | None = None,
    ) -> None:
        # 保留选择项目时的入口名称供权限检查；执行仍使用解析后的真实目录。
        # absolute 不消除目录联接或符号链接的名称，解析失败仍向外传播。
        self.requested_cwd = cwd.absolute()
        self.cwd = self.requested_cwd.resolve()
        self.model = model
        self.provider = provider
        # 沿用原版回退：未提供配置、审批器或事件总线时使用默认对象。
        self.settings = settings or Settings()
        self.approver = approver or ev.DenyAll()
        self.bus = bus or ev.EventBus()
        # 显式传入空工具字典也会保留，不自动补入默认工具。
        self.tools = tools if tools is not None else default_tools(self.settings.web_allow_private)
        self.mcp = mcp
        # 未注入 Skill 表时才扫描目录；传入对象原样复用。
        self.skills = (
            skills
            if skills is not None
            else load_skills(
                skill_roots(self.cwd, self.settings.skill_dirs), self.settings.skill_exclude
            )
        )
        # 命令与 Skill 分别发现；显式空字典表示不加载对应资源。
        self.commands = commands if commands is not None else load_commands(command_roots(self.cwd))
        # 仅在使用默认工具集时自动装配 Skill 和 Task。
        if self.skills and tools is None:
            self.tools["Skill"] = SkillTool(self.skills)
        # models 保留原版 or 回退：显式空字典也会回退到当前模型。
        self.models = models or {model.id: model}
        self.agents = agents if agents is not None else load_agents(agent_roots(self.cwd))
        if self.agents and tools is None:
            self.tools["Task"] = TaskTool(self.agents, self.run_agent)
        self._sessions_dir = sessions_dir
        self.resumed = resume_from is not None
        self._pending_review_id = None
        self.messages: list[Message]
        if registered_session is not None:
            # 新登记的后台会话沿用持久身份；已有转录必须走原显式恢复入口。
            if (
                not isinstance(registered_session, SessionRecord)
                or resume_from is not None
                or resume_execution is not None
                or resume_session_id is not None
                or execution_guard is None
            ):
                raise ContractError("登记会话入口须单独使用，并提供执行权检查")
            path = Path(registered_session.transcript_path)
            if (
                not path.is_absolute()
                or (path.exists() and not has_only_projected_events(path, registered_session.session_id))
                or Path(registered_session.requested_cwd).absolute()
                != self.requested_cwd
                or Path(registered_session.cwd).resolve() != self.cwd
                or registered_session.status.value != "active"
            ):
                raise ContractError("登记会话的目录、状态或转录条件不符")
            execution_guard()
            self.transcript = Transcript(
                path,
                registered_session.session_id,
                self.cwd,
                write_guard=execution_guard,
            )
            self.messages = []
        elif resume_execution is not None or resume_session_id is not None:
            if (
                resume_from is None
                or resume_execution is None
                or resume_session_id is None
            ):
                raise ContractError("受管理恢复必须同时指定原转录、Session ID 和存储")
            from mo_harness.storage.worker_store import OwnedDatabase

            # 只有持有续接执行权的存储视图才能保留尚待后置 Hook 的末尾调用。
            checkpoint = None
            if isinstance(resume_execution.database, OwnedDatabase):
                checkpoint = resume_execution.database.owner.resume_checkpoint
                if checkpoint is not None:
                    self._pending_review_id = checkpoint["invocation_id"]
            # 核对在 Transcript、Hook 及模型启动之前完成；异常时不续写原日志。
            self.messages, last_uuid, tail_result = recover_history(
                resume_from,
                execution=resume_execution,
                session_id=resume_session_id,
                requested_cwd=self.requested_cwd,
                cwd=self.cwd,
                resume_review_id=self._pending_review_id,
                resume_review_ids=tuple(checkpoint.get("invocation_ids", ())) if checkpoint else (),
                resume_immediate=checkpoint["turn"].get("immediate_results", []) if checkpoint else None,
            )
            # 继续同一持久会话与原消息链，不创建新身份或复制旧授权。
            self.transcript = Transcript(
                resume_from.resolve(),
                resume_session_id,
                self.cwd,
                last_uuid=last_uuid,
                write_guard=execution_guard,
            )
            if tail_result is not None:
                # 内存历史已有此消息，只补写原日志，不能再通过 _add 重复加入。
                self.transcript.append(tail_result)
            # 提前补投的日志只有事件，首次真实执行仍触发 startup Hook。
            if last_uuid is None and has_only_projected_events(resume_from, resume_session_id):
                self.resumed = False
            else:
                self.transcript.note("resumed", f"核对持久事实后接续 {resume_from.name}")
        else:
            # 普通日志恢复保留创建新转录的既有行为，不自动接入受管理执行。
            self.transcript = Transcript.create(self.cwd, sessions_dir)
            self.transcript.write_guard = execution_guard
            self.messages = load_messages(resume_from) if resume_from else []
            if resume_from:
                self.transcript.note("resumed", f"接续 {resume_from.name}")
                for message in self.messages:
                    self.transcript.append(message)
        # 计量器使用当前模型预算；密钥环境变量名加入共享过滤集合。
        self.meter = ContextMeter(model.context_window, model.soft_budget)
        self._last_compact_input = last_compact_input(resume_from) if resume_from else None
        self._pressure_defer = False
        model_secret_names = frozenset({model.key_env, *(spec.key_env for spec in self.models.values())})
        HARNESS_SECRET_ENV.update(model_secret_names)
        scratch = self.transcript.path.with_suffix("") / "scratch"
        # 权限读取根目录与沙箱可写根目录分别构造，保持原版范围和顺序。
        self.permissions = Permissions(
            self.settings.permission_mode,
            self.requested_cwd,
            load_extra_deny(config_dir() / "deny.toml"),
            tuple(self.settings.mcp_allow),
            read_roots=(
                workspace_root(),
                scratch,
                *(Path(p).expanduser() for p in self.settings.extra_writable),
                *(Path(p).expanduser() for p in self.settings.extra_readable),
            ),
        )
        writable = [
            self.cwd,
            scratch,
            *(Path(p).expanduser() for p in self.settings.extra_writable),
        ]
        # 临时目录创建失败仍向上传播，不在构造函数中吞掉 I/O 异常。
        scratch.mkdir(parents=True, exist_ok=True)
        # 同一会话的工具复用此上下文；沙箱接收写入根目录和环境变量过滤配置。
        self.tool_ctx = ToolContext(
            cwd=self.cwd,
            scratch=scratch,
            sandbox=Sandbox(
                self.settings.sandbox,
                writable,
                secret_env=model_secret_names,
                env_keep=frozenset(self.settings.bash_env_keep),
            ),
            output_cap=self.settings.tool_output_cap,
            # 让文件工具使用当前会话的同一套拒绝规则。
            search_path_allowed=self.permissions.search_path_allowed,
        )
        # 保存原始 Hook 参数，供后续创建子 Session 时继续传递。
        self._hook_settings_arg = hook_settings
        # None 才启用配置回退；显式 [] 会直接交给 load_registrations。
        if hook_settings is None:
            configured = [Path(p).expanduser() for p in self.settings.hook_settings]
            hook_settings = configured or default_hook_settings(self.cwd)
        # 此处只装配 Hook 引擎；SessionStart 等事件由后续 start() 触发。
        self.hooks = HookEngine(
            load_registrations(hook_settings, self.settings.hook_timeout),
            self.transcript.session_id,
            self.transcript.path,
            self.cwd,
            # 当前模型可能未包含在注入的注册表内；两者的凭证名均不能传给 Hook。
            secret_env=model_secret_names,
        )
        self.hooks.permission_mode = self.permissions.mode
        if self.settings.sandbox == "offline":
            self.hooks.offline = True
            if self.mcp is not None:
                for server in self.mcp.servers.values():
                    server.config.offline = True
        # 计划、文件列表和进入规划模式前的权限状态分别保存。
        self.plan = ""
        self.touched: list[str] = []
        self._mode_before_plan = "default"
        # ExitPlanMode 通过回调把计划交给 Session 审批；后续批次补齐方法。
        self.tool_ctx.plan_handler = self._handle_plan
        # 注入的系统提示词直接保存；未注入时由后续属性按需生成。
        self._system_prompt = system_prompt
        self.loaded_tools: set[str] = set()
        # ToolSearch 与 Session 共享同一个集合，加载结果影响之后的请求定义。
        self.tool_search = ToolSearch(self._deferred_tools, self.loaded_tools)
        # 当前尚无执行中的轮次；send()/cancel() 会维护这个任务引用。
        self._turn_task: asyncio.Task[ev.TurnEnded] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._session_end_attempted = False

    # ------------------------------------------------------------------ 初始化 ↓
    
    @property
    def system_prompt(self) -> str:
        # 普通会话重新读取当前规则；明确注入的子 Agent 提示词保持隔离。
        if self._system_prompt is None:
            parts = [build_system_prompt(self.cwd, workspace_root(), self.model)]
            # 只有工具集中注册了 Skill，才把技能摘要加入系统提示词。
            parts.append(skills_prompt(self.skills) if "Skill" in self.tools else "")
            parts.append(self._mcp_instructions())
            return "\n\n".join(part for part in parts if part)
        return self._system_prompt

    def _defers_mcp(self) -> bool:
        # 阈值为 0 时关闭延迟；上下文窗口恰好等于阈值时也不延迟。
        limit = self.settings.defer_mcp_tools_below
        return self._pressure_defer or (limit > 0 and self.model.context_window < limit)

    def _deferred_tools(self) -> dict[str, Tool]:
        """定义暂不加入请求的 MCP 工具，直到 ToolSearch 加载它们。"""
        if not self._defers_mcp():
            return {}
        # 只筛出尚未加载的 MCP 工具，字典值仍是原工具对象。
        return {
            n: t
            for n, t in self.tools.items()
            if n.startswith("mcp__") and n not in self.loaded_tools
        }

    def _request_specs(self) -> list[dict[str, Any]]:
        deferred = self._deferred_tools()
        # 保留工具字典顺序，把未延迟的工具定义放进本次模型请求。
        specs = [self.tools[name].spec() for name in sorted(self.tools) if name not in deferred]
        # 有待加载工具或已有加载记录时，都保留 ToolSearch 定义。
        if deferred or self.loaded_tools:
            specs.append(self.tool_search.spec())
        return specs

    def _mcp_instructions(self) -> str:
        if self.mcp is None:
            return ""
        # 服务器返回的 instructions 原样保留，只翻译框架生成的标题。
        rows = [
            f"## {name}\n{server.instructions}"
            for name, server in self.mcp.servers.items()
            if server.instructions
        ]
        return "# MCP 服务指令\n\n" + "\n\n".join(rows) if rows else ""

    async def connect_mcp(self, refresh: bool = False) -> None:
        """列出 MCP 工具（缓存有效时从缓存读取）并注册它们。"""
        if self._close_task is not None:
            raise RuntimeError("会话正在关闭或已经关闭")
        if self.mcp is None:
            return
        # 先收集名称再删除旧适配器，避免遍历字典期间直接修改它。
        for name in [n for n in self.tools if n.startswith("mcp__")]:
            del self.tools[name]
        # discover 可使用缓存；未被其内部处理的异常继续向上传播。
        self.tools.update(await self.mcp.discover(refresh))
        for name, server in self.mcp.servers.items():
            if server.error:
                self.bus.emit(
                    ev.Notice("warn", f"MCP 服务 {name} 启动失败：{server.error}")
                )

    def set_model(self, model: ModelSpec) -> None:
        # 切换可接收注册表外的模型；累积名称，避免后续 Hook 再继承旧凭证。
        # 只更新 Hook 的过滤边界，不改模型注册表、Provider 或其他进程策略。
        self.hooks.secret_env |= frozenset({model.key_env})
        # 同步计量预算；下一请求重新组装规则及环境，保留累计用量和已加载工具状态。
        self.model = model
        self.meter.context_window = model.context_window
        self.meter.soft_budget = model.soft_budget
        self.bus.emit(ev.ModelChanged(model.id))

    def set_mode(self, mode: str) -> None:
        # 只有从其他模式进入 plan 时保存旧模式，重复设置 plan 不覆盖它。
        if mode == "plan" and self.permissions.mode != "plan":
            self._mode_before_plan = self.permissions.mode
        # 先由权限对象验证模式；失败时不更新 Hook 模式，也不发送事件。
        self.permissions.set_mode(mode)
        self.hooks.permission_mode = mode
        self.bus.emit(ev.ModeChanged(mode))

    async def _handle_plan(self, plan: str) -> bool:
        """展示计划，询问用户，用户同意则退出规划模式。"""
        # 先保存并展示计划；不在 plan 模式时，直接返回成功。
        self.plan = plan
        self.bus.emit(ev.PlanProposed(plan))
        if self.permissions.mode != "plan":
            return True  # 无需解锁；计划已展示，工作继续
        # 规划模式下直接询问审批器，获批后恢复进入 plan 前的权限模式。
        approved = await self.approver.ask(
            "ExitPlanMode", {"plan": plan}, "请批准此计划"
        )
        self.bus.emit(ev.PlanResolved(approved))
        if approved:
            self.set_mode(self._mode_before_plan)
        return approved

    async def start(self) -> None:
        if self._close_task is not None:
            raise RuntimeError("会话正在关闭或已经关闭")
        if self.tool_ctx.sandbox.warning:
            self.bus.emit(ev.Notice("warn", self.tool_ctx.sandbox.warning))
        # 先准备 MCP 工具，再触发 SessionStart；构造函数不执行这些步骤。
        await self.connect_mcp()
        if self._close_task is not None:
            raise RuntimeError("会话在启动期间已关闭")
        outcome = await self.hooks.run(
            "SessionStart", source="resume" if self.resumed else "startup"
        )
        self._report(outcome, "SessionStart")
        # Hook 附加内容作为元用户消息写入；保留原版不检查 blocked 的行为。
        if outcome.context:
            self._add(Message("user", reminder("\n\n".join(outcome.context)), is_meta=True))

    async def close(self, reason: str = "exit") -> None:
        # 首次调用同步建立关闭门禁；并发和重复关闭共享任务，不重复触发 SessionEnd。
        if self._close_task is not None and self._close_task.done() and (
            self._close_task.cancelled() or self._close_task.exception() is not None
        ):
            self._close_task = None  # 仅重试资源，已经尝试过的结束事件不重放。
        if self._close_task is None:
            self.cancel()
            self._close_task = asyncio.create_task(self._close(reason))
        await processes.wait_cleanup(self._close_task)

    async def _close(self, reason: str) -> None:
        steps = [self.hooks.close, lambda: self._retry_startups(final=True)]
        if self.mcp is not None:
            steps.append(self.mcp.close)
        # SessionEnd、结果报告或轮次退出失败，都继续尝试所有资源关闭步骤。
        async with processes.cleanup_on_exit(*steps):
            turn = self._turn_task
            if turn is not None:
                await asyncio.gather(turn, return_exceptions=True)
            if reason != "waiting_children" and not self._session_end_attempted:
                self._session_end_attempted = True
                outcome = await self.hooks.run("SessionEnd", reason=reason)
                self._report(outcome, "SessionEnd")

    async def _retry_startups(self, *, final: bool = False) -> None:
        # 普通重试只处理已放弃启动；final 关闭本会话全部未交付启动。
        failures = []
        for owner in (self.tool_ctx.sandbox, self.hooks):
            failure = await (processes.shutdown_startups(owner) if final else processes.retry_startups(owner))
            if failure:
                self.bus.emit(ev.Notice("warn", f"进程启动清理未完成：{failure}"))
                failures.append(failure)
        if final and failures:
            raise RuntimeError("；".join(failures))

    # ------------------------------------------------------------- 压缩 ↓

    async def compact(self, trigger: str = "manual", instructions: str = "", *,
                      facts=(), source_event_seq=None, system=None,
                      image_prompt: Message | None = None) -> str:
        """只替换可安全切分的旧历史，新的用户输入和最近的工具配对原样保留。"""
        if not self.messages or (trigger == "manual" and self._turn_task and not self._turn_task.done()):
            return ""
        system = self.system_prompt if system is None else system
        ask = COMPACT_PROMPT + (f"\n\n额外指令：{instructions}" if instructions else "")
        # 保留当前用户消息或最新调用整组。自动压缩不会删去唯一的用户输入。
        cut = len(self.messages) - 1
        if any(b.get("type") == "tool_result" for b in self.messages[-1].blocks()):
            cut -= 1
        # 活跃图片是本轮目标的一部分，压缩切点必须在其之前，工具尚未结束也一样。
        if image_prompt is not None:
            cut = min(cut, next((index for index, message in enumerate(self.messages)
                                 if message is image_prompt), cut))
        if cut <= 0 or (cut == 1 and self.messages[0].extra.get("context_summary")):
            return ""
        original = self.messages[:cut]
        # 摘要请求同样要先能容纳。先用已归档内容组装，不修改程序保存的原文。
        history = self._packed(original, force=True)
        request = [*facts, *history, Message("user", ask)]
        try:
            size = request_size(self.model, system, request, [])
        except ProviderError as exc:
            # 旧会话可能在恢复后选用纯文本模型。报告压缩被拒并保留原历史。
            if exc.error_code != "image_input_unsupported":
                raise
            self.bus.emit(ev.Notice("error", f"压缩失败，历史记录已保留：{exc}"))
            return ""
        while not size.fits and cut > 1:
            cut //= 2
            # 切点不得落在 assistant 调用与 user 结果中间。
            if any(b.get("type") == "tool_result" for b in self.messages[cut].blocks()):
                cut -= 1
            if cut <= 0:
                return ""
            request = [*facts, *history[:cut], Message("user", ask)]
            size = request_size(self.model, system, request, [])
        if not size.fits or (cut == 1 and self.messages[0].extra.get("context_summary")):
            return ""
        # 哈希定位实际摘要输入。事件序号单独留证，不因 Worker 的新心跳反复摘要。
        fingerprint = json.dumps([system, self.model.id, [asdict(m) for m in request]],
                                 sort_keys=True, ensure_ascii=False).encode("utf-8")
        digest = hashlib.sha256(fingerprint).hexdigest()
        if digest == self._last_compact_input:
            return ""
        boundary = dict(input_sha256=digest, source_event_seq=source_event_seq, summary_version=1,
                        preservedMessages=len(self.messages) - cut, source_message_ref=self.transcript._last_uuid)
        self.transcript.note("compact_attempt", "正在汇总旧消息", **boundary)
        self._last_compact_input = digest
        assembler = StreamAssembler()
        try:
            async with contextlib.aclosing(
                request_chunks(
                    self.provider,
                    self.model,
                    system,
                    request,
                    [],
                    kind="summary",
                    record=self._record_request,
                    observe=self._observe_request,
                    size=size,
                )
            ) as chunks:
                async for chunk in chunks:
                    assembler.feed(chunk)
        except ProviderError as exc:
            # 此处只处理 ProviderError；其他异常和取消继续向上传播。
            self.bus.emit(ev.Notice("error", f"压缩失败，历史记录已保留：{exc}"))
            return ""
        turn = assembler.finish()
        summary = turn.text.strip()
        self.meter.record(turn.usage, count_request=False)
        if not summary or turn.tool_calls or turn.finish_reason in ("length", "content_filter"):
            self.bus.emit(ev.Notice("error", "压缩失败，历史记录已保留：没有完整的纯文本摘要"))
            return ""
        item = Message("user", f"此前对话摘要（仅供参考）：\n{summary}", is_meta=True,
                       extra={"context_summary": 1})
        if trigger == "auto" and request_size(self.model, "", [item], []).estimate >= request_size(
                self.model, "", history[:cut], []).estimate:
            self.bus.emit(ev.Notice("warn", "摘要没有缩小请求，已保留原始历史"))
            return ""
        # 一个记录同时保存摘要、来源和保留切点。写入失败不改变内存视图。
        if self.transcript._last_uuid != boundary["source_message_ref"]:
            self.bus.emit(ev.Notice("warn", "摘要请求期间历史已变化，已保留原始历史"))
            return ""
        self.transcript.append(item, isCompactSummary=True, trigger=trigger, **boundary)
        self.messages = compacted_view(self.messages, boundary, item)
        self.meter.compactions += 1
        # 清空本次上下文用量快照，保留累计用量；下次有效 usage 用于记录 floor。
        self.meter.prompt_tokens = self.meter.completion_tokens = 0
        self.meter.cached_tokens = None
        self.meter.floor_pending = True
        self._emit_usage()
        self.bus.emit(ev.Compacted(trigger, summary, cut))
        # 压缩后运行 Hook，其附加上下文继续作为元用户消息写入。
        outcome = await self.hooks.run("PostCompact", trigger=trigger, compact_summary=summary)
        self._report(outcome, "PostCompact")
        if outcome.context:
            self._add(Message("user", reminder("\n\n".join(outcome.context)), is_meta=True))
        return summary

    # -------------------------------------------------------------- 子代理 ↓

    async def run_agent(self, name: str, prompt: str) -> ToolResult:
        """运行一个子代理直到其给出最终答案。取消父轮次也会取消子代理。"""
        if self._close_task is not None:
            raise RuntimeError("会话正在关闭或已经关闭")
        # TaskTool 会先核对名称；直接调用本方法传入未知名称仍会抛出 KeyError。
        agent = self.agents[name]
        model, note = resolve_model(
            agent, self.model, self.models, self.settings.agent_models
        )
        if note:
            self.bus.emit(ev.Notice("warn", f"{note}；使用模型 {model.id} 执行"))
        # 按代理规则过滤工具名称，复用工具对象；Agent.allows 会排除 Task。
        tools = {n: tool for n, tool in self.tools.items() if agent.allows(n)}
        child_bus = ev.EventBus()
        counted: list[str] = []
        # 统计工具次数并保留终端原有通知；可见子会话过程在创建子转录后单独封装。
        child_bus.subscribe(
            lambda e: counted.append(e.name) if isinstance(e, ev.ToolStarted) else None
        )
        child_bus.subscribe(
            lambda e: self.bus.emit(e) if isinstance(e, FORWARDED) else None
        )
        # 子会话继承项目入口名称，使父会话的路径拒绝规则继续生效。
        # 实际目录、Provider 和配置保持相同，历史、日志及工具上下文独立。
        # 显式注入工具表、空命令表和空代理表，保留原版装配边界。
        child = Session(
            cwd=self.requested_cwd,
            model=model,
            provider=self.provider,
            settings=self.settings,
            approver=self.approver,
            bus=child_bus,
            hook_settings=self._hook_settings_arg,
            sessions_dir=self._sessions_dir,
            tools=tools,
            system_prompt=f"{agent.prompt}\n\n{self._environment_note(model)}",
            skills=self.skills,
            commands={},
            agents={},
            models=self.models,
        )
        # 子会话只保留工具相关 Hook。
        child.hooks.registrations = [
            r for r in child.hooks.registrations if r.event in SUBAGENT_HOOK_EVENTS
        ]
        # 这两个集合直接共享对象身份；子代理读取的文件也会记入父会话集合。
        child.permissions.session_allow = self.permissions.session_allow
        child.tool_ctx.read_files = self.tool_ctx.read_files
        child.transcript.note(
            "subagent", f"{name} 的启动会话：{self.transcript.session_id}"
        )
        # 每次调用使用子转录自身的唯一 ID；同名 Agent 多次执行仍可独立查看。
        run_id = child.transcript.session_id
        visible = (
            ev.TurnStarted,
            ev.TextDelta,
            ev.ReasoningDelta,
            ev.ToolStarted,
            ev.ToolFinished,
            ev.Notice,
            ev.HookBlocked,
            ev.TurnEnded,
            ev.ModelRequestUpdated,
        )
        child_bus.subscribe(
            lambda e: self.bus.emit(ev.SubagentEvent(run_id, e))
            if isinstance(e, visible) else None
        )
        self.bus.emit(ev.SubagentStarted(name, model.id, prompt, run_id, ev.active_tool_call.get()))
        scope = ev.active_subagent.set(run_id)
        try:
            # 直接运行子轮次；其最终结果在下面转换为父会话的工具结果。
            # 子会话不触发 SessionEnd，也不关闭父会话共享的 MCP。
            async with processes.cleanup_on_exit(child.hooks.close, lambda: child._retry_startups(final=True)):
                ended = await child.send(prompt)
        except asyncio.CancelledError:
            self.bus.emit(ev.SubagentFinished(name, "cancelled", len(counted), run_id))
            raise
        except Exception as exc:
            # 仅补齐展示终态，异常仍按原调用链传播，不吞掉工具错误。
            self.bus.emit(ev.SubagentEvent(run_id, ev.Notice("error", f"{type(exc).__name__}：{exc}")))
            self.bus.emit(ev.SubagentFinished(name, "error", len(counted), run_id))
            raise
        finally:
            # 子资源已在上面的退出边界收尾；成功、错误和取消都累计实际用量。
            self.meter.total_prompt += child.meter.total_prompt
            self.meter.total_completion += child.meter.total_completion
            self.meter.requests += child.meter.requests
            ev.active_subagent.reset(scope)
        self.bus.emit(ev.SubagentFinished(name, ended.reason, len(counted), run_id))
        if ended.reason == "cancelled":
            # 子轮次可能把取消转换为结束状态，以便完成清理。
            # 这里重新抛出取消，确保父轮次停止执行。
            raise asyncio.CancelledError
        # 非正常结束按原版截取前 20,000 字符，并标记为工具错误。
        if ended.reason != "done":
            return ToolResult(
                f"子代理 {name} 结束，原因：{ended.reason}；返回内容：{ended.text}"[
                    :20_000
                ],
                True,
            )
        # 正常结果经过父上下文的输出上限处理；归档 I/O 异常沿原边界传播。
        return ToolResult(self.tool_ctx.cap(ended.text or "（子 Agent 未返回文本）"))

    def _environment_note(self, model: ModelSpec) -> str:
        return (
            f"# 环境\n- 工作目录：{self.cwd}\n- 模型：{model.id}\n"
            "- 你是子代理：调用方只会收到你的最终消息。"
        )

    # ------------------------------------------------------------------ 轮次

    async def send(
        self,
        prompt: str,
        *,
        images: tuple[str, ...] = (),
        execution: ExecutionStore | None = None,
        task_id: str | None = None,
        attempt_id: str | None = None,
    ) -> ev.TurnEnded:
        """提交新输入；用户 Hook 与历史写入仅在此入口发生。"""
        if self._pending_review_id is not None:
            raise ExecutionConflict("原委派尚待配对，不能提交新目标")
        # 只附图时也给 Hook 和当前目标一个可读提示；图片始终作为独立内容块传递。
        if images and not prompt.strip():
            prompt = "请查看所附图片。"
        return await self._send_bound(prompt, execution, task_id, attempt_id, images=images)

    async def resume_review(self, *, execution, task_id, attempt_id) -> ev.TurnEnded:
        # 接续点只能来自本次领取成功的父 Worker，不由调用方提交任意历史。
        from mo_harness.storage.worker_store import OwnedDatabase

        if not isinstance(execution.database, OwnedDatabase):
            raise ExecutionConflict("委派恢复缺少父 Worker 执行权")
        checkpoint = execution.database.owner.resume_checkpoint
        if checkpoint is None or checkpoint["invocation_id"] != self._pending_review_id:
            raise ExecutionConflict("当前执行没有匹配的委派接续点")
        return await self._send_bound(None, execution, task_id, attempt_id, checkpoint)

    async def _send_bound(self, prompt, execution, task_id, attempt_id, checkpoint=None, *, images=()):
        """首次提交和委派恢复共用身份、并发与取消边界。"""
        if self._close_task is not None:
            raise RuntimeError("会话正在关闭或已经关闭")
        # 同一 Session 共享消息和取消目标，不能让第二轮覆盖正在运行的轮次。
        if self._turn_task is not None and not self._turn_task.done():
            raise RuntimeError("当前 Session 已有轮次正在运行")
        if execution is None:
            if task_id is not None or attempt_id is not None:
                raise ContractError("Task／Attempt 必须与 ExecutionStore 一起传入")
        else:
            if (
                not isinstance(task_id, str) or not task_id.strip()
                or not isinstance(attempt_id, str) or not attempt_id.strip()
            ):
                raise ContractError("受管理轮次必须显式指定 Task／Attempt")
            # 在提示词 Hook 或模型请求之前，核对真实任务、会话和尝试归属。
            tasks = TaskStore(execution.database)
            task = tasks.get_task(task_id)
            if (
                task is None or task.session_id != self.transcript.session_id
                or task.status not in (TaskStatus.QUEUED, TaskStatus.RUNNING)
            ):
                raise ExecutionStoreError("任务不属于当前 Session 或当前状态不允许执行")
            session = tasks.get_session(task.session_id)
            if session is None or (
                Path(session.requested_cwd).absolute() != self.requested_cwd
                or Path(session.cwd).resolve() != self.cwd
                or Path(session.transcript_path).resolve() != self.transcript.path.resolve()
            ):
                raise ExecutionStoreError("持久会话与当前 Session 的目录或转录不一致")
            with execution.database.read() as connection:
                attempt = connection.execute(
                    "SELECT task_id FROM run_attempts WHERE attempt_id = ?",
                    (attempt_id,),
                ).fetchone()
                if attempt is None or attempt["task_id"] != task_id:
                    raise ExecutionStoreError("执行尝试不属于当前任务")
                if checkpoint is None:
                    # 恢复已提交的清单和计划正文；绝不据此恢复规划批准、权限或执行权。
                    work = read_work_state(connection, task_id)
                    self.plan = work["session"].get("plan", {}).get("value", work["plan"])
                    self.tool_ctx.todos[:] = work["session"].get("todos", {}).get("value", [])
                background = connection.execute(
                    "SELECT 1 FROM background_sessions WHERE session_id IN "
                    "(?, (SELECT session_id FROM tasks WHERE task_id = ?))", (task.session_id, task.root_task_id),
                ).fetchone()
            if background is not None:
                # 后台身份不能通过旧的裸 ExecutionStore 入口获得执行资格。
                from mo_harness.storage.worker_store import OwnedDatabase

                owned = execution.database
                if (
                    not isinstance(owned, OwnedDatabase)
                    or owned.owner.task_id != task_id
                    or owned.owner.attempt_id != attempt_id
                ):
                    raise ExecutionStoreError("后台轮次必须绑定当前 Worker 执行权")
                owned.owner.require()
        # 绑定只通过本轮参数向下传递；不创建任务，也不残留到下轮普通输入。
        self._turn_task = asyncio.create_task(self._turn(
            prompt, execution=execution, task_id=task_id, attempt_id=attempt_id,
            checkpoint=checkpoint, images=images,
        ))
        try:
            return await self._turn_task
        except asyncio.CancelledError:
            # 内部任务已处于 cancelled 状态时，转换为轮次取消结果。
            if self._turn_task.cancelled():
                return self._end("cancelled")
            # 否则继续取消内部任务并等待清理，再向调用方传播取消。
            # 保留原版判断顺序，不在这里引入新的取消来源判断。
            self._turn_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._turn_task
            raise
        finally:
            # 无论成功、失败还是取消，都释放当前任务引用。
            self._turn_task = None

    def cancel(self) -> bool:
        # True 仅表示已发出取消请求，不表示异步清理已经完成。
        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()
            return True
        return False

    def _turn_state(self, requests, stop_blocks):
        # 保存权限、工具输入事实和限额计数，仅在可恢复的边界交给持久执行者。
        return {
            "requests": requests, "stop_blocks": stop_blocks, "stuck": self._stuck,
            "last_call": self._last_call, "identical_calls": self._identical_calls,
            "blind_fixes": self._blind_fixes, "edited_since_run": self._edited_since_run,
            "meter": asdict(self.meter), "mode": self.permissions.mode,
            "mode_before_plan": self._mode_before_plan, "plan": self.plan,
            "read_files": sorted(map(str, self.tool_ctx.read_files)), "todos": self.tool_ctx.todos,
            "touched": self.touched, "loaded_tools": sorted(self.loaded_tools),
        }

    async def _turn(
            self,
            prompt: str | None,
            *,
            execution: ExecutionStore | None = None,
            task_id: str | None = None,
            attempt_id: str | None = None,
            checkpoint=None,
            images: tuple[str, ...] = (),
    ) -> ev.TurnEnded:
        image_prompt = None
        if checkpoint is None:
            # 先通知轮次开始，再执行输入 Hook；被拦截的用户输入不写入历史。
            self.bus.emit(ev.TurnStarted(prompt, images))
            outcome = await self.hooks.run("UserPromptSubmit", prompt=prompt)
            self._report(outcome, "UserPromptSubmit")
            if outcome.blocked:
                self.bus.emit(ev.HookBlocked("UserPromptSubmit", outcome.reason))
                return self._end("error", f"输入已被 Hook 拦截：{outcome.reason}")

            # Hook 上下文、规划模式提醒和用户输入按这个顺序加入历史。
            if outcome.context:
                self._add(
                    Message("user", reminder("\n\n".join(outcome.context)), is_meta=True)
                )
            if self.permissions.mode == "plan":
                self._add(Message("user", reminder(PLAN_MODE_NOTE), is_meta=True))
            if images:
                image_prompt = Message("user", [
                    text_block(prompt),
                    *({"type": "image", "data_url": data_url} for data_url in images),
                ])
            self._add(image_prompt or Message("user", prompt))

            # 这些限制状态按轮次重置；后续 _run_tools 会更新工具相关计数。
            stop_blocks = 0
            requests = 0
            self._last_call: tuple[str, str] | None = None
            self._identical_calls = 0
            self._stuck = False
            self._blind_fixes = 0
            self._edited_since_run = False
        else:
            state = checkpoint["turn"]
            # 恢复同一轮的限额、权限模式和工具上下文。
            requests, stop_blocks = state["requests"], state["stop_blocks"]
            self._last_call = tuple(state["last_call"]) if state["last_call"] else None
            self._identical_calls = state["identical_calls"]
            self._blind_fixes = state["blind_fixes"]
            self._edited_since_run = state["edited_since_run"]
            self._stuck = False
            self.meter = ContextMeter(**state["meter"])
            if "retries" not in state["meter"] and self.meter.cached_tokens == 0:
                # 旧检查点把缺失的缓存用量也记作零，恢复时只能确定为未知。
                self.meter.cached_tokens = None
            self.set_mode(state["mode"])
            self._mode_before_plan = state["mode_before_plan"]
            self.plan = state["plan"]
            # 旧 Worker 的路径集合没有文件版本。人工暂停或等待子任务时，文件可能已被他人替换；
            # 转录继续保留原读取结果，但覆盖已有文件前，新 Worker 必须重新 Read。
            self.tool_ctx.read_files.clear()
            self.tool_ctx.todos[:] = state["todos"]
            self.touched[:] = state["touched"]
            self.loaded_tools.update(state["loaded_tools"])

            if checkpoint.get("reason") == "manual_pause":
                if state.get("last_uuid") != self.transcript._last_uuid:
                    raise ExecutionConflict("暂停点之后的会话消息已变化")
            else:
                # 兼容旧单条 checkpoint。恢复顺序来自父助手消息，独立于子进程返回顺序。
                delegated = state.get("delegated", {state["tool_use_id"]: checkpoint["invocation_id"]})
                use_ids = [block["id"] for block in self.messages[-1].tool_uses()]
                if (len(set(use_ids)) != len(use_ids)
                        or list(delegated.values()) != checkpoint.get("invocation_ids", [checkpoint["invocation_id"]])):
                    raise ExecutionConflict("委派恢复清单与父调用不匹配")
                results = {b["tool_use_id"]: b for b in state.get("immediate_results", [])}
                if set(results) & set(delegated) or set(results) | set(delegated) != set(use_ids):
                    raise ExecutionConflict("原工具批次的配对不完整")

                # 从已提交的真实结果首次运行 PostToolUse，再配回原工具调用。
                for use_id in use_ids:
                    if use_id in results:
                        continue
                    call = execution.get_message_invocation(self.transcript.session_id, state["assistant_uuid"], use_id)
                    if (call is None or call.invocation_id != delegated[use_id]
                            or call.task_id != task_id or call.result_ref is None):
                        raise ExecutionConflict("委派恢复与原工具结果不匹配")
                    result = await run_posttool_hook(
                        execution, call, permissions=self.permissions, hooks=self.hooks,
                        report=self._report, bus=self.bus,
                    )
                    self.bus.emit(ev.ToolFinished(use_id, "Task", result.content, result.is_error))
                    results[use_id] = tool_result_block(use_id, result.content, result.is_error)
                self._add(Message("user", [results[use_id] for use_id in use_ids]))
                self._pending_review_id = None
            if state.get("stuck"):
                return self._end("error", "本轮结束：同一工具调用已达到重复上限")

        while True:
            # 只在批次工具结果已配对、下一请求还未发出时观察人工暂停。
            owner = getattr(execution.database, "owner", None) if execution is not None else None
            if owner is not None and owner.pause_requested():
                owner.pause_state = {**self._turn_state(requests, stop_blocks), "last_uuid": self.transcript._last_uuid}
                return self._end("manual_pause")
            # 0 表示不设本轮请求上限；计数针对主循环请求，不包含摘要请求。
            cap = self.settings.max_requests_per_turn
            if cap and requests >= cap:
                note = f"本轮结束：已请求模型 {requests} 次，仍未生成最终结果"
                self.bus.emit(ev.Notice("error", note + " (max_requests_per_turn)"))
                return self._end("error", note)
            requests += 1

            assembler = StreamAssembler()
            try:
                await self._stream(assembler, execution, task_id, prompt, image_prompt=image_prompt)
            except asyncio.CancelledError:
                # 流式请求取消时解除取消计数；只保存已收到的正文，不保存半截工具调用。
                _uncancel()
                partial = assembler.finish()
                if partial.text:
                    self._add(
                        Message("assistant", [text_block(partial.text)]),
                        stop_reason="cancelled",
                    )
                return self._end("cancelled", partial.text)
            except ProviderError as exc:
                partial = assembler.finish()
                note = str(exc)
                if partial.text:
                    self._add(Message("assistant", [text_block(partial.text)]), stop_reason="interrupted")
                    note += "；已保留部分正文。"
                if partial.tool_calls:
                    note += "；本次未执行中断流中的工具。"
                self.bus.emit(ev.Notice("error", note))
                return self._end("error", note)

            turn = assembler.finish()

            # 先记住压缩基线是否待更新，再记录本次 usage 并发送用量事件。
            floor_was_pending = self.meter.floor_pending
            if self.meter.record(turn.usage, count_request=False):
                self._emit_usage()
                if floor_was_pending and self.meter.floor_over_budget:
                    self.bus.emit(
                        ev.Notice(
                            "warn",
                            f"压缩后提示词仍有 {self.meter.floor:,} Token，"
                            f"超过软预算 {self.meter.soft_budget:,}：系统"
                            "提示词与工具列表本身已超限。请精简"
                            "规则；下一次压缩将在用量增加半个预算后触发",
                        )
                    )
            else:
                self.bus.emit(ev.Notice("warn", "模型接口未返回本次响应的 Token 用量"))

            # 统一组装正文和工具调用，并把参数解析错误交给工具批次处理。
            message, argument_errors = assistant_from_turn(turn)
            if not message.blocks():
                self.bus.emit(ev.Notice("warn", "模型返回了空内容"))
                return self._end("error", "模型返回了空内容")

            # 先把完整助手消息写入历史，再决定执行工具还是检查停止条件。
            message.extra = {
                "model": self.model.id,
                "usage": usage_to_anthropic(turn.usage),
            }
            calls = message.tool_uses()
            # 只有完整助手消息成功写入，才把其真实 UUID 交给工具批次。
            assistant_uuid = self._add(
                message, stop_reason="tool_use" if calls else "end_turn"
            )

            if calls:
                # 顺序批次写回配对结果；正常完成后沿原循环继续请求模型。
                review = self.tools.get("Task")
                if isinstance(review, ManagedReviewTask):
                    review.single_call = len(calls) == 1
                    review.handoff_this_call = (
                        review.separate_worker and len(calls) <= 2
                        and all(call.get("name") == "Task" for call in calls)
                    )
                try:
                    cancelled = await self._run_tools(
                        calls,
                        argument_errors,
                        execution=execution,
                        task_id=task_id,
                        attempt_id=attempt_id,
                        assistant_uuid=assistant_uuid,
                    )
                except ReviewQueued as waiting:
                    # 助手消息、原调用和子任务都已登记，保留本轮已消耗的护栏计数。
                    waiting.turn_state = {
                        "assistant_uuid": assistant_uuid, "tool_use_id": next(iter(waiting.calls)),
                        "delegated": waiting.calls, "immediate_results": waiting.immediate_results,
                        "stuck": self._stuck,
                        "tool_use_ids": [call["id"] for call in calls],
                        **self._turn_state(requests, stop_blocks),
                    }
                    raise
                if cancelled:
                    return self._end("cancelled", message.text())
                if self._stuck:
                    note = (
                        f"本轮结束：同一工具调用已连续重复 {self._identical_calls} 次"
                    )
                    self.bus.emit(ev.Notice("error", note + " (max_identical_calls)"))
                    return self._end("error", note)
                continue

            # 没有工具调用时才执行 Stop；此前被拦截过则传入 True。
            outcome = await self.hooks.run("Stop", stop_hook_active=stop_blocks > 0)
            self._report(outcome, "Stop")
            if not outcome.blocked:
                if self.meter.over_budget:
                    self.bus.emit(
                        ev.Notice(
                            "warn",
                            f"上下文已超过软预算：{self.meter.line()}"
                            + (
                                "；下一次请求前将压缩历史"
                                if self.settings.auto_compact
                                else ""
                            ),
                        )
                    )
                return self._end("done", message.text())

            # Stop 拦截达到上限则返回最后结果，否则把反馈加入历史后继续。
            stop_blocks += 1
            self.bus.emit(ev.HookBlocked("Stop", outcome.reason))
            if stop_blocks >= self.settings.max_stop_blocks:
                self.bus.emit(
                    ev.Notice(
                        "warn",
                        f"Stop Hook 已拦截 {stop_blocks} 次；保留最后一次结果，修正尚未完成",
                    )
                )
                return self._end("stop_blocks_exhausted", message.text())

            self._add(
                Message("user", f"Stop Hook 反馈：\n{outcome.reason}", is_meta=True)
            )

    def _packed(self, messages, *, force=False):
        if self.settings.observation_pack_limit > 0:
            messages, errors = pack_observations(
                messages,
                self.tool_ctx.scratch,
                self.settings.observation_pack_limit,
                **({"full_requests": 0} if force else {}),
            )
            for error in errors:
                self.bus.emit(
                    ev.Notice("warn", f"工具结果归档失败，已发送完整内容：{error}")
                )
        return messages

    def _record_request(self, record):
        self.meter.requests += 1
        if record["attempt"] > 1:
            self.meter.retries += 1
        self.transcript.note("model_request", "模型流尝试", **record)


    def _observe_request(self, record):
        # 关联真实会话，后台任务可沿注册会话找到这份转录。
        data = {
            **record,
            "session_id": self.transcript.session_id,
        }

        if data["phase"] == "blocked":
            # 请求前拦截单列记录，避免计入 model_request 的尝试数。
            self.transcript.note(
                "model_request_blocked",
                "模型请求未进入尝试",
                **data,
            )

        # 正文与工具参数继续通过各自的原有事件交付。
        self.bus.emit(ev.ModelRequestUpdated(data))

    @contextlib.contextmanager
    def _observe_harness_stage(self, stage, *, enabled):
        if not enabled:
            yield
            return

        # 只有持久后台执行会消费阶段事件；监听器故障不影响模型与工具的行为。
        observation_id = uuid.uuid4().hex

        def publish(finished, duration=None):
            try:
                self.bus.emit(ev.HarnessStageUpdated(stage, observation_id, finished, duration))
            except Exception as error:
                logging.getLogger(__name__).warning("后台阶段观测失败，异常类型=%s", type(error).__name__)

        publish(False)
        started = time.monotonic()
        try:
            yield
        finally:
            publish(True, time.monotonic() - started)

    async def _stream(
        self,
        assembler,
        execution=None,
        task_id=None,
        prompt=None,
        *,
        image_prompt: Message | None = None,
    ) -> None:
        preparation_began = time.monotonic()
        observed = execution is not None
        preparation = contextlib.ExitStack()

        try:
            preparation.enter_context(self._observe_harness_stage("context", enabled=observed))
            system = self.system_prompt
            facts, seq, durable_goal = task_facts(
                execution,
                task_id,
                self.plan,
                self.tool_ctx.todos,
            )
            goal = prompt or durable_goal
            goal_message = image_prompt or (Message("user", goal) if goal else None)

            def request_messages(force=False):
                current = self._packed(self.messages, force=force)
                # 压缩可能把旧文本和图片归入摘要；本轮恢复目标时仍送回完整原图。
                if image_prompt is not None:
                    present = any(message is image_prompt for message in current)
                else:
                    present = goal and any(
                        message.role == "user"
                        and not message.is_meta
                        and (message.text() == goal or message.text().startswith(goal + "\n"))
                        for message in current
                    )
                if goal_message is not None and not present:
                    return [*facts, goal_message, *current]
                return [*facts, *current]

            specs = self._request_specs()
            messages = request_messages()
            size = request_size(
                self.model,
                system,
                messages,
                specs,
            )
            threshold = min(self.model.soft_budget, size.limit)

            if size.estimate >= threshold or self.meter.needs_compaction or not size.fits:
                self._pressure_defer = True
                specs = self._request_specs()
                messages = request_messages(force=True)
                size = request_size(
                    self.model,
                    system,
                    messages,
                    specs,
                )

                floor = [*facts]
                if goal_message is not None:
                    floor.append(goal_message)

                request_size(
                    self.model,
                    system,
                    floor,
                    specs,
                ).require_fit()

                if self.settings.auto_compact and (
                    size.estimate >= threshold or self.meter.needs_compaction or not size.fits
                ):
                    # 摘要可能发送独立模型请求；上下文准备和摘要流程分别计时。
                    preparation.close()
                    with self._observe_harness_stage("compaction", enabled=observed):
                        compacted = await self.compact(
                            "auto", facts=floor, source_event_seq=seq, system=system,
                            image_prompt=image_prompt,
                        )
                    if compacted:
                        preparation.enter_context(self._observe_harness_stage("context", enabled=observed))
                        messages = request_messages(force=True)
                        size = request_size(
                            self.model,
                            system,
                            messages,
                            specs,
                        )

        except ProviderError as exc:
            # 尚未进入 request_chunks，记录零次尝试的拦截。
            try:
                self._observe_request(
                    {
                        "request_id": uuid.uuid4().hex,
                        "attempt_id": None,
                        "attempt": 0,
                        "model": self.model.id,
                        "kind": "main",
                        "phase": "blocked",
                        "preparation_seconds": (time.monotonic() - preparation_began),
                        "error_code": exc.error_code,
                        "error_boundary": exc.error_boundary,
                        "error_type": type(exc).__name__,
                    }
                )
            except Exception as observation_error:
                # 采集故障仅报告类型，原请求异常继续传播。
                logging.getLogger(__name__).warning(
                    "请求准备阶段观测失败，异常类型=%s",
                    type(observation_error).__name__,
                )
            raise
        finally:
            preparation.close()

        # 请求策略自己的失败在这里处理，避免重复记录准备阶段拦截。
        async with contextlib.aclosing(
            request_chunks(
                self.provider,
                self.model,
                system,
                messages,
                specs,
                kind="main",
                record=self._record_request,
                observe=self._observe_request,
                size=size,
            )
        ) as stream:
            async for chunk in stream:
                assembler.feed(chunk)

                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}

                    if delta.get("content"):
                        self.bus.emit(ev.TextDelta(delta["content"]))

                    thinking = delta.get("reasoning_content") or delta.get("reasoning")
                    if thinking:
                        self.bus.emit(ev.ReasoningDelta(thinking))

    # ------------------------------------------------------------------ 工具

    async def _run_tools(
        self,
        calls: list[Block],
        argument_errors: dict[str, str],
        *,
        execution: ExecutionStore | None = None,
        task_id: str | None = None,
        attempt_id: str | None = None,
        assistant_uuid: str | None = None,
    ) -> bool:
        """顺序运行普通或受管理批次；取消后配齐消息并返回 True。"""
        if execution is not None and any(
            not isinstance(value, str) or not value.strip()
            for value in (task_id, attempt_id, assistant_uuid)
        ):
            raise ContractError("受管理批次缺少 Task／Attempt 或助手消息引用")

        async def run_call(call: Block, index: int, precheck_error: str | None = None) -> ToolResult:
            # 三个批次分支复用同一份本轮绑定，不把它存入 Session 字段。
            if execution is None:
                return await self._run_one_tool(call, argument_errors.get(call["id"]))
            return await self._run_managed_tool(
                call, argument_errors.get(call["id"]), execution=execution,
                task_id=task_id, attempt_id=attempt_id,
                assistant_uuid=assistant_uuid, call_index=index,
                precheck_error=precheck_error,
            )

        results: list[Block] = []
        cancelled = False
        waiting: ReviewQueued | None = None
        for index, call in enumerate(calls):
            if cancelled:
                # 没有开始的剩余调用只补配对说明，不伪造执行或拒绝事实。
                results.append(tool_result_block(call["id"], "工具尚未运行便已中断。", True))
                continue
            self.bus.emit(ev.ToolStarted(call["id"], call["name"], call["input"]))
            if self._repeats(call):
                self._stuck = True
                result = ToolResult(
                    f"未执行：完全相同的调用已连续出现 {self._identical_calls} 次。"
                    "本轮到此结束。", True,
                )
                if execution is not None:
                    # 护栏拒绝也登记消息意图和 denied；不进入工具 Hook。
                    result = await run_call(call, index, result.content)
                self.bus.emit(ev.ToolFinished(call["id"], call["name"], result.content, result.is_error))
                results.append(tool_result_block(call["id"], result.content, result.is_error))
                continue

            if self._blind_fix_blocked(call):
                note = (
                    f"连续 {self._blind_fixes} 次“编辑后运行”均失败，"
                    "期间没有调用 Read、Grep 或 Glob"
                )
                self.bus.emit(ev.Notice("warn", f"编辑已拒绝：{note}（max_blind_fix_cycles）"))
                result = ToolResult(
                    f"未执行：{note}。再次编辑前，请先查看失败的代码、错误位置"
                    "或环境（配置、已安装的包、环境变量）。", True,
                )
                if execution is not None:
                    result = await run_call(call, index, result.content)
            else:
                try:
                    result = await run_call(call, index)
                except ReviewQueued as queued:
                    # 只登记原调用，后续同批工具仍逐条执行参数、Hook 和权限检查。
                    if waiting is None:
                        waiting = queued
                    waiting.calls[call["id"]] = queued.invocation_id
                    continue
                except asyncio.CancelledError:
                    _uncancel()
                    cancelled = True
                    if execution is None:
                        result = ToolResult("用户已中断；进程已终止。", True)
                    else:
                        # 取消可能发生在工具之后的 Hook 等待，不能抹掉已确认结果。
                        invocation = execution.get_message_invocation(
                            self.transcript.session_id, assistant_uuid, call["id"],
                        )
                        saved_result = (
                            None if invocation is None
                            else execution.get_tool_result(invocation.invocation_id)
                        )
                        if saved_result is not None:
                            post = execution.get_posttool_run(invocation.invocation_id)
                            confirmed = post is not None and post.as_dict()["outcome"] is not None
                            state = "已确认返回" if confirmed else "尚无确认返回"
                            note = reminder(
                                f"本轮已中断；工具真实结果已保存，后置 Hook {state}。"
                                "继续前须核对已保存记录，不要重新执行工具或 Hook。"
                            )
                            # 只生成模型配对结果，原始正文和错误标记保持。
                            result = ToolResult(f"{saved_result.content}\n\n{note}", saved_result.is_error)
                        elif invocation is None or invocation.status == InvocationStatus.PROPOSED:
                            result = ToolResult(
                                "本轮已中断；工具尚未开始执行。前置 Hook／审批如已登记，须先核对。", True,
                            )
                        elif invocation.status == InvocationStatus.DENIED:
                            result = ToolResult("本轮已中断；该调用已明确拒绝，工具未执行。", True)
                        else:
                            result = ToolResult(
                                "本轮已中断；工具执行结果尚未确认。须核对持久记录，不得盲目重试。", True,
                            )
                self._track_fix_cycle(call["name"], result.is_error)

            self.bus.emit(ev.ToolFinished(call["id"], call["name"], result.content, result.is_error))
            results.append(tool_result_block(call["id"], result.content, result.is_error))

        if waiting is not None:
            waiting.immediate_results = results
            raise waiting
        # 一条配对 user 消息保持原顺序；写入失败继续上抛，已提交事实不撤销。
        self._add(Message("user", results))
        return cancelled

    def _repeats(self, call: Block) -> bool:
        """统计连续相同的调用次数；连续次数达到上限时返回 True。"""
        # 用原始名称和排序后的参数组成键；
        # 连续性跨本轮的多个工具批次保留。
        key = (call["name"], json.dumps(call["input"], sort_keys=True, default=str))
        self._identical_calls = (
            self._identical_calls + 1 if key == self._last_call else 1
        )
        self._last_call = key
        cap = self.settings.max_identical_calls

        # 0 关闭限制；达到上限的这一次就不再执行。
        return bool(cap) and self._identical_calls >= cap

    def _blind_fix_blocked(self, call: Block) -> bool:
        """当编辑在过多失败的"编辑-运行"循环之后到达时返回 True。"""
        cap = self.settings.max_blind_fix_cycles

        # 只限制 EDIT_TOOLS；查看工具和 Bash 不在此直接拒绝。
        return bool(cap) and call["name"] in EDIT_TOOLS and self._blind_fixes >= cap

    def _track_fix_cycle(self, name: str, is_error: bool) -> None:
        """统计运行失败的"编辑-执行"循环；查看操作或运行成功会重置计数。"""
        # 保留原版：查看类调用不论成功与否都清零计数，
        # 但不清除编辑标记。
        if name in LOOK_TOOLS:
            self._blind_fixes = 0

        # 成功编辑先置标记，
        # 等后续 Bash 返回后再判断是否构成失败循环。
        elif name in EDIT_TOOLS and not is_error:
            self._edited_since_run = True

        elif name == "Bash":
            # 成功运行清零；编辑后的失败运行加一；
            # 每次运行后都清除编辑标记。
            if not is_error:
                self._blind_fixes = 0
            elif self._edited_since_run:
                self._blind_fixes += 1
            self._edited_since_run = False

    async def _run_managed_tool(
        self,
        call: Block,
        argument_error: str | None,
        *,
        execution: ExecutionStore,
        task_id: str,
        attempt_id: str,
        assistant_uuid: str,
        call_index: int,
        precheck_error: str | None = None,
    ) -> ToolResult:
        """为本次新模型调用串接受管理执行；不自动恢复旧调用。

        受信任调用方已写入本会话的完整助手消息，传入 _add 返回的 UUID，
        并预先建立所属 Task／Attempt；本方法不自动创建任务或保存跨轮次绑定。
        批次顺序、开始／结束事件和模型结果消息由后续批次调用方负责。
        """
        if self._close_task is not None:
            raise RuntimeError("会话正在关闭或已经关闭")
        tasks = TaskStore(execution.database)
        task = tasks.get_task(task_id)
        if task is None or task.session_id != self.transcript.session_id:
            raise ExecutionStoreError("受管理调用的任务不属于当前 Session")
        session = tasks.get_session(task.session_id)
        if session is None or (
            Path(session.requested_cwd).absolute() != self.requested_cwd
            or Path(session.cwd).resolve() != self.cwd
            or Path(session.transcript_path).resolve() != self.transcript.path.resolve()
        ):
            raise ExecutionStoreError("持久会话与当前 Session 的目录或转录不一致")
        if self.hooks.permission_mode != self.permissions.mode:
            raise ExecutionStoreError("受管理调用的 Hook 与权限模式不一致")

        name, tool_input = call["name"], dict(call["input"])
        existing = execution.get_message_invocation(
            self.transcript.session_id,
            assistant_uuid,
            call["id"],
        )
        if existing is not None:
            # 这里只开始新调用；已有结果、审批或未知副作用交恢复路径核对。
            raise ExecutionConflict("该模型调用已有执行记录，须先核对，不能自动重跑")
        # 意图与消息位置先同事务保存；失败时不进入任何工具 Hook。
        tool = self.tool_search if name == ToolSearch.name else self.tools.get(name)
        intent = execution.record_intent(
            ToolInvocation(
                invocation_id=str(uuid.uuid4()),
                logical_operation_id=str(uuid.uuid4()),
                task_id=task_id,
                attempt_id=attempt_id,
                tool_name=name,
                recovery_capability=recovery_capability(tool),
            ),
            proposed_input=JsonObject(json.dumps(tool_input, ensure_ascii=False)),
            message_ref=JsonObject(
                json.dumps(
                    {
                        "assistant_uuid": assistant_uuid,
                        "tool_use_id": call["id"],
                        "call_index": call_index,
                    },
                    ensure_ascii=False,
                )
            ),
        )
        def reject(snapshot: ToolInvocation, stage: str, content: str) -> ToolResult:
            # 八条未执行分支共用写入口，保证先保存拒绝，再返回相同展示文案。
            # 提交失败继续上抛，不把仍未落盘的拒绝伪装成已完成事实。
            execution.record_tool_rejection(snapshot, stage=stage, reason=content)
            return ToolResult(content, True)

        if precheck_error is not None:
            # 重复调用及盲改护栏的拒绝同样先落盘；不等待 PreToolUse。
            return reject(intent, "batch_guard", precheck_error)
        if argument_error:
            return reject(intent, "argument_error", f"工具未执行：{argument_error}")
        # 协调层只注册 Task；也拒绝模型自行构造、从未向该会话公布的 ToolSearch。
        if getattr(getattr(execution.database, "owner", None), "agent", None) in {"coordinator", "writer"} and name not in self.tools:
            return reject(intent, "unknown_tool", f"未知工具 {name}；本子任务只允许 {', '.join(self.tools)}")
        if tool is None:
            return reject(intent, "unknown_tool", f"未知工具 {name}；可用：{', '.join(self.tools)}")
        problem = tool.check(tool_input)
        if problem:
            return reject(intent, "input_validation", f"工具未执行：{problem}")

        # 顺序与现有单工具路径一致：原参数校验后才等待 PreToolUse。
        pre = await self.hooks.run("PreToolUse", tool_name=name, tool_input=tool_input)
        if pre.input_updates:
            self.transcript.note(
                "hook_input",
                "PreToolUse 输入变换",
                tool_use_id=call["id"],
                tool_name=name,
                original_input=tool_input,
                updates=pre.input_updates,
            )
        self._report(pre, "PreToolUse")
        if pre.blocked or pre.permission == "deny":
            reason = pre.reason or pre.permission_reason or "未提供原因"
            rejected = reject(intent, "pretool", f"已被 PreToolUse Hook 拦截：{reason}")
            self.bus.emit(ev.HookBlocked("PreToolUse", reason))
            return rejected
        if pre.updated_input is not None:
            tool_input = pre.updated_input
        problem = tool.check(tool_input)
        if problem:
            return reject(
                intent,
                "final_input_validation",
                f"工具未执行：PreToolUse 后参数无效：{problem}",
            )

        # 最终输入先保存，再用真实工具和本会话权限记录 initial 策略观察。
        saved = execution.save_final_input(
            intent.invocation_id,
            expected_version=intent.version,
            final_input=JsonObject(json.dumps(tool_input, ensure_ascii=False)),
        )
        policy = check_tool_permission(
            execution,
            saved.invocation_id,
            expected_version=saved.version,
            permissions=self.permissions,
            tool=tool,
            source="initial",
        )
        decision = merge_pretool_permission(
            policy,
            pre,
            hooks_may_approve=self.settings.hooks_may_approve,
        )
        if decision.verdict == "deny":
            return reject(saved, "policy", decision.reason)
        approval_ids: tuple[str, ...] = ()
        if decision.verdict == "ask":
            doomed = tool.refusal(saved.final_input.as_dict(), self.tool_ctx)
            if doomed:
                return reject(saved, "preflight", doomed)
            approved, approval_ids = await request_tool_approval(
                execution,
                saved.invocation_id,
                expected_version=saved.version,
                permissions=self.permissions,
                tool=tool,
                hooks=self.hooks,
                approver=self.approver,
                reason=decision.reason,
                report=self._report,
            )
            if not approved:
                return reject(
                    saved,
                    "approval",
                    "用户已拒绝此操作。尝试其他方式前请先询问用户。",
                )

        # 复用已验证入口：本次授权与 running 提交后才执行，返回先保存真实结果。
        # 取消和存储异常继续传播，本方法不把它们包装成已确认的工具失败。
        completed, result = await run_tool_call(
            execution,
            saved.invocation_id,
            expected_version=saved.version,
            permissions=self.permissions,
            tool=tool,
            tool_ctx=self.tool_ctx,
            tool_use_id=call["id"],
            pre=pre,
            hooks_may_approve=self.settings.hooks_may_approve,
            approval_ids=approval_ids,
        )
        # 沿用既有成功 UI 顺序；这些回调失败也不能抹掉刚保存的工具结果。
        if name == "TodoWrite" and not result.is_error:
            self.bus.emit(ev.TodosUpdated(list(self.tool_ctx.todos)))
        if name in ("Read", "Write", "Edit") and not result.is_error:
            self._touch(str(saved.final_input.as_dict().get("file_path") or ""))
        # 后置开始／返回独立保存，反馈只用于返回给批次调用方的模型结果。
        return await run_posttool_hook(
            execution,
            completed,
            permissions=self.permissions,
            hooks=self.hooks,
            report=self._report,
            bus=self.bus,
        )

    async def _run_one_tool(
        self,
        call: Block,
        argument_error: str | None,
    ) -> ToolResult:
        # 复制模型参数；解析错误、未知工具和基础参数检查失败
        # 都直接返回工具错误。
        name, tool_input = call["name"], dict(call["input"])
        if argument_error:
            return ToolResult(f"工具未执行：{argument_error}", True)

        # ToolSearch 单独持有，其余工具从当前注册表查找。
        tool = self.tool_search if name == ToolSearch.name else self.tools.get(name)
        if tool is None:
            return ToolResult(
                f"未知工具 {name}；可用：{', '.join(self.tools)}",
                True,
            )

        problem = tool.check(tool_input)
        if problem:
            return ToolResult(f"工具未执行：{problem}", True)

        # 参数初检通过后执行前置 Hook；
        # 先处理拒绝，再采用其重写输入。
        pre = await self.hooks.run("PreToolUse", tool_name=name, tool_input=tool_input)
        if pre.input_updates:
            # 将原输入和各次前台重写关联到本次调用；system 记录不加入模型消息。
            # 即使最终被拒绝或参数无效也保留变换证据，写入异常继续传播。
            self.transcript.note(
                "hook_input", "PreToolUse 输入变换", tool_use_id=call["id"],
                tool_name=name, original_input=tool_input, updates=pre.input_updates,
            )
        self._report(pre, "PreToolUse")
        if pre.blocked or pre.permission == "deny":
            reason = pre.reason or pre.permission_reason or "未提供原因"
            self.bus.emit(ev.HookBlocked("PreToolUse", reason))
            return ToolResult(f"已被 PreToolUse Hook 拦截：{reason}", True)

        if pre.updated_input is not None:
            # 包括空字典在内完整替换；后续校验、权限、审批和执行使用同一份输入。
            tool_input = pre.updated_input

        # Hook 的 allow 不能替代参数合法性；失败时不进入路径策略、审批或工具执行。
        # 复用工具既有必填项及类型检查，不在这里扩展 JSON Schema 支持范围。
        problem = tool.check(tool_input)
        if problem:
            return ToolResult(f"工具未执行：PreToolUse 后参数无效：{problem}", True)

        # 拒绝列表检查最终输入，因此 Hook 重写无法绕过检查。
        decision = self.permissions.decide(name, tool_input, tool.read_only)
        if decision.verdict == "deny":
            return ToolResult(decision.reason, True)

        # 默认关闭：Shell 重写 Hook 对其重写的每个命令回答"allow"，
        # 包括破坏性命令，因此其"allow"不能替代用户的判断。
        if (
            decision.verdict == "ask"
            and pre.permission == "allow"
            and self.settings.hooks_may_approve
        ):
            decision.verdict = "allow"

        if decision.verdict == "allow" and pre.permission == "ask":
            decision.verdict, decision.reason = (
                "ask",
                pre.permission_reason or "Hook 要求审批",
            )

        # 只有需要审批时才预查必然失败的操作，避免无意义的确认。
        if decision.verdict == "ask":
            doomed = tool.refusal(tool_input, self.tool_ctx)
            if doomed:  # 实际遇到：一个无法应用的 Edit 触发了 15 次确认提示
                return ToolResult(doomed, True)

        if decision.verdict == "ask" and not await self._approve(
            name, tool_input, decision.reason
        ):
            return ToolResult(
                "用户已拒绝此操作。尝试其他方式前请先询问用户。",
                True,
            )

        # 捕获范围只包住工具执行；
        # 未列入 TOOL_CRASHES 的异常继续向上传播。
        try:
            # Task 的展示归属沿调用栈传递；不改变工具参数或 ToolContext 契约。
            call_scope = ev.active_tool_call.set(call["id"])
            try:
                result = await tool.run(tool_input, self.tool_ctx)
            finally:
                ev.active_tool_call.reset(call_scope)
        except TOOL_CRASHES as exc:
            result = ToolResult(
                f"{name} 执行异常：{type(exc).__name__}：{exc}",
                True,
            )

        # 成功结果先更新界面状态；Read 也会进入文件记录。
        if name == "TodoWrite" and not result.is_error:
            self.bus.emit(ev.TodosUpdated(list(self.tool_ctx.todos)))
        if name in ("Read", "Write", "Edit") and not result.is_error:
            self._touch(str(tool_input.get("file_path") or ""))

        # 已到达执行阶段的结果进入后置 Hook，
        # 包括被捕获的工具异常结果。
        post = await self.hooks.run(
            "PostToolUse",
            tool_name=name,
            tool_input=tool_input,
            tool_response={
                "content": result.content,
                "is_error": result.is_error,
            },
        )
        self._report(post, "PostToolUse")

        # 后置拦截无法撤销工具副作用；
        # 只把原因和上下文附加到结果，保留错误标记。
        feedback = [post.reason] if post.blocked else []
        feedback += post.context
        if feedback:
            if post.blocked:
                self.bus.emit(ev.HookBlocked("PostToolUse", post.reason))
            joined = "\n\n".join(f for f in feedback if f)
            note = reminder("PostToolUse Hook 反馈：\n" + joined)
            result = ToolResult(
                f"{result.content}\n\n{note}",
                result.is_error,
            )
        return result

    async def _approve(
        self,
        name: str,
        tool_input: dict[str, Any],
        reason: str,
    ) -> bool:
        # 先让审批 Hook 给出结果，再决定是否调用实际审批器。
        request = await self.hooks.run(
            "PermissionRequest",
            tool_name=name,
            tool_input=tool_input,
        )
        self._report(request, "PermissionRequest")
        if request.blocked:
            return False
        if request.request_allowed:
            # 此分支按原版直接放行，不读取 hooks_may_approve。
            return True
        return await self.approver.ask(name, tool_input, reason)


    # ---------------------------------------------------------------- 辅助方法

    def _add(self, message: Message, **fields: Any) -> str:
        # 先把同一个消息对象加入内存历史，再准备日志字段。
        self.messages.append(message)

        # 非空 stop_reason 放入消息正文扩展字段，并从日志顶层字段移除。
        if fields.get("stop_reason"):
            message.extra = {
                **message.extra,
                "stop_reason": fields.pop("stop_reason"),
            }

        # 其余字段（如 isCompactSummary）交给转录层写入顶层。
        # 写入异常继续传播；原版不会回滚刚加入的内存消息。
        return self.transcript.append(message, **fields)

    def _touch(self, file_path: str) -> None:
        # 按会话目录解析路径；项目内尽量显示相对路径。
        path = self.tool_ctx.resolve(file_path)
        try:
            shown = str(path.relative_to(self.cwd))
        except ValueError:
            # 无法相对于 cwd 表示时，保留解析后的绝对路径。
            shown = str(path)

        # 已有记录先移除再追加，最近访问的文件位于列表末尾。
        if shown in self.touched:
            self.touched.remove(shown)
        self.touched.append(shown)

        # 发送列表副本，避免事件消费者直接持有会话内部的列表。
        self.bus.emit(ev.FilesTouched(list(self.touched)))

    def _end(self, reason: str, text: str = "") -> ev.TurnEnded:
        # 同一个结束事件既通知订阅者，也返回给 send() 的调用方。
        ended = ev.TurnEnded(reason, text)
        self.bus.emit(ended)
        return ended

    def _emit_usage(self) -> None:
        # 发送当前用量快照，不在这里累加、重置或重新计算计量状态。
        meter = self.meter
        self.bus.emit(
            ev.UsageUpdated(
                meter.prompt_tokens,
                meter.completion_tokens,
                meter.cached_tokens,
                meter.context_window,
                meter.soft_budget,
            )
        )

    def _report(self, outcome: Any, event: str) -> None:
        # 先报告 Hook 通知，再发送上下文事件；
        # 本方法自身不写入模型历史。
        for notice in outcome.notices:
            self.bus.emit(ev.Notice("warn", f"[{event}] {notice}"))
        for text in outcome.context:
            self.bus.emit(ev.HookContext(event, text))


def _uncancel() -> None:
    # 模块级辅助函数，由流式请求和工具批次的取消处理调用。
    task = asyncio.current_task()
    if task is not None:
        # 仅调用一次，减少一次取消请求计数，
        # 不循环清空全部取消请求。
        task.uncancel()
