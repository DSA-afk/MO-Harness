"""受管理工具调用的策略与审批入口。

策略观察和审批回答保持 proposed，不表示已授权或已执行。
外部等待前保存请求，回答返回后先保存事实，再复核适用条件。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from mo_harness.core import events as ev
from mo_harness.core.events import Approver
from mo_harness.extensions.mcp_client import McpTool
from mo_harness.security.hooks import HookEngine, HookOutcome
from mo_harness.security.permissions import Decision, Permissions
from mo_harness.storage.execution_store import ExecutionStore, ExecutionStoreError
from mo_harness.storage.task_store import TaskStore, VersionConflict
from mo_harness.tasks.managed_agent import ChildArtifactWrite, ManagedReviewTask
from mo_harness.tasks.workflow_tools import StageRead, StageWrite
from mo_harness.tasks.models import (
    ContractError,
    InvocationStatus,
    JsonObject,
    RecoveryCapability,
    TaskStatus,
    ToolInvocation,
)
from mo_harness.tools.base import Tool, ToolContext, ToolResult
from dataclasses import asdict, replace
from mo_harness.tools.files import Edit, Glob, Grep, Read, Write
from mo_harness.runtime.file_checkpoints import FileCheckpointError, file_writer


# 受信任的实际实现声明能力；同名自定义工具和 MCP 的 readOnlyHint 均不能借用内置实现的恢复契约。
_RECOVERY_CAPABILITIES = {
    Read: RecoveryCapability.REREAD, StageRead: RecoveryCapability.REREAD,
    Glob: RecoveryCapability.REREAD, Grep: RecoveryCapability.REREAD,
    Write: RecoveryCapability.FILE_CHECKPOINT, Edit: RecoveryCapability.FILE_CHECKPOINT,
    ChildArtifactWrite: RecoveryCapability.FILE_CHECKPOINT, StageWrite: RecoveryCapability.FILE_CHECKPOINT,
    ManagedReviewTask: RecoveryCapability.CHILD_RESULT,
}


def recovery_capability(tool: Tool | None) -> RecoveryCapability:
    # 该属性只来自本机受信任配置中的按操作键查单契约，服务端自己的注解不能开启它。
    if type(tool) is McpTool and getattr(tool, "recovery_query", None):
        return RecoveryCapability.EXTERNAL_IDEMPOTENT
    return _RECOVERY_CAPABILITIES.get(type(tool), RecoveryCapability.MANUAL_REVIEW)


def merge_pretool_permission(
    policy: Decision,
    pre: HookOutcome,
    *,
    hooks_may_approve: bool,
) -> Decision:
    """合并前置 Hook 与原始策略，返回新判定，不修改输入对象。"""
    # 当前 Session 先处理前置 Hook 的阻断／拒绝，保留相同原因优先级。
    if pre.blocked or pre.permission == "deny":
        return Decision(
            "deny",
            pre.reason or pre.permission_reason or "未提供原因",
        )

    # 原始策略拒绝时立即返回；Hook 的 allow 不能覆盖强制拒绝。
    if policy.verdict == "deny":
        return Decision("deny", policy.reason)

    # 保留原始策略对象，用独立对象承载合并结果。
    result = Decision(policy.verdict, policy.reason)
    if (
        result.verdict == "ask"
        and pre.permission == "allow"
        and hooks_may_approve
    ):
        # 复用已有配置开关；只调整合并结果，保留当前 Session 的原因语义。
        result.verdict = "allow"

    if result.verdict == "allow" and pre.permission == "ask":
        # Hook 要求审批时收紧原始 allow，交给后续审批流程处理。
        result.verdict = "ask"
        result.reason = pre.permission_reason or "Hook 要求审批"

    # 无意见或不满足覆盖条件时，保留原始判定值；不迁移调用状态或执行工具。
    return result


def check_tool_permission(
    execution: ExecutionStore,
    invocation_id: str,
    *,
    expected_version: int,
    permissions: Permissions,
    tool: Tool,
    source: str = "unspecified",
) -> Decision:
    """用真实工具及会话权限检查持久输入，保存观察后返回原始判定。"""
    if type(expected_version) is not int or expected_version < 1:
        raise ContractError("expected_version 必须是大于等于 1 的整数")
    invocation = execution.get_invocation(invocation_id)
    if invocation is None:
        raise ExecutionStoreError("调用不存在")
    if invocation.version != expected_version:
        raise VersionConflict("调用版本已经变化")
    if invocation.status != InvocationStatus.PROPOSED:
        raise ExecutionStoreError("只允许检查 proposed 调用的原始策略")
    if invocation.final_input is None or invocation.input_hash is None:
        raise ExecutionStoreError("调用尚未保存最终输入")
    if tool.name != invocation.tool_name:
        raise ExecutionStoreError("实际工具与调用记录不一致")

    # 使用现有任务／会话记录绑定目录，防止拿其他项目的权限上下文检查。
    tasks = TaskStore(execution.database)
    task = tasks.get_task(invocation.task_id)
    if task is None or task.status not in (TaskStatus.QUEUED, TaskStatus.RUNNING):
        raise ExecutionStoreError("当前任务状态不允许检查执行策略")
    session = tasks.get_session(task.session_id)
    if session is None:
        raise ExecutionStoreError("任务所属会话不存在")
    requested = Path(session.requested_cwd)
    actual = Path(session.cwd)
    if not requested.is_absolute() or not actual.is_absolute():
        raise ExecutionStoreError("会话目录必须是绝对路径")
    if (
        permissions.requested_project != requested.absolute()
        or permissions.project != actual.resolve()
    ):
        raise ExecutionStoreError("权限上下文不属于调用所在会话")

    # 参数校验与策略计算均在数据库事务外；两次读取使用独立参数副本。
    problem = tool.check(invocation.final_input.as_dict())
    if problem:
        raise ExecutionStoreError(f"最终参数无效：{problem}")
    mode = permissions.mode
    decision = permissions.decide(
        tool.name,
        invocation.final_input.as_dict(),
        tool.read_only,
    )
    if permissions.mode != mode:
        raise ExecutionStoreError("策略检查期间权限模式已变化")

    # 存储层在短事务内重验版本、哈希和状态，拒绝计算期间产生的陈旧判定。
    # 审计失败或版本冲突继续抛出；本函数不吞错后返回 allow。
    execution.record_policy_check(
        invocation_id,
        expected_version=expected_version,
        expected_input_hash=invocation.input_hash,
        permission_mode=mode,
        decision=decision,
        source=source,
    )
    return decision


async def request_tool_approval(
    execution: ExecutionStore,
    invocation_id: str,
    *,
    expected_version: int,
    permissions: Permissions,
    tool: Tool,
    hooks: HookEngine,
    approver: Approver,
    reason: str,
    report: Callable[[HookOutcome, str], None],
) -> tuple[bool, tuple[str, ...]]:
    """为已需要审批的调用等待回答，返回结果及关联的审批 ID。

    受信任调用方已完成 PreToolUse 合并及预拒绝检查。
    reason 只用于展示；返回 True 仍须经过后续完整授权写入口。
    """
    snapshot = execution.get_invocation(invocation_id)
    if snapshot is None:
        raise ExecutionStoreError("调用不存在")
    if snapshot.version != expected_version:
        raise VersionConflict("审批对应的调用版本已经变化")
    if snapshot.final_input is None or snapshot.input_hash is None:
        raise ExecutionStoreError("审批调用尚未保存最终输入")
    mode = permissions.mode

    # Hook 必须属于同一会话及执行目录；审批器由该会话的运行时传入。
    task = TaskStore(execution.database).get_task(snapshot.task_id)
    if (
        task is None
        or hooks.session_id != task.session_id
        or hooks.cwd.resolve() != permissions.project
    ):
        raise ExecutionStoreError("审批 Hook 不属于调用所在会话")

    def recheck(source: str) -> None:
        # 每次等待前后都使用当前权限；不沿用过去的 allow。
        if permissions.mode != mode or hooks.permission_mode != mode:
            raise ExecutionStoreError("审批期间权限模式已变化，须重新核对")
        policy = check_tool_permission(
            execution,
            invocation_id,
            expected_version=expected_version,
            permissions=permissions,
            tool=tool,
            source=source,
        )
        # 复用入口会检查版本、最终输入、proposed、任务状态及会话目录，
        # 并在短事务中保存这次真实策略观察；拒绝不能被旧回答覆盖。
        if policy.verdict == "deny":
            raise ExecutionStoreError(f"审批适用条件已失效：{policy.reason}")

    # 调用方已确认最终合并判定为 ask；这里保留等待前的当前条件复核。
    recheck("permission_request_before")

    request_id = execution.begin_approval_request(
        invocation_id,
        expected_version=expected_version,
        expected_input_hash=snapshot.input_hash,
        permission_mode=mode,
        stage="permission_request",
    )
    # 请求及事件已提交，此时没有数据库事务跨越 await。
    # 不捕获取消或 Hook 异常：未正常返回时，不伪造同意或拒绝回答。
    request = await hooks.run(
        "PermissionRequest",
        tool_name=tool.name,
        tool_input=snapshot.final_input.as_dict(),
    )
    blocked = request.blocked
    hook_allowed = request.request_allowed
    # 先保存旧请求真正得到的回答；即使输入已改版，也不能抹掉旧事实。
    # 完成提交失败直接抛出，不返回许可，也不重跑刚才的外部 Hook。
    execution.complete_approval_request(
        request_id,
        result=JsonObject(json.dumps(
            {
                "blocked": blocked,
                "request_allowed": hook_allowed,
                "reason": request.reason,
            },
            ensure_ascii=False,
        )),
    )
    report(request, "PermissionRequest")
    recheck("permission_request_after")

    # 保留当前 Session 的顺序：拒绝优先；PermissionRequest 明确允许时
    # 跳过人工审批，此处仍不读取 PreToolUse 的 hooks_may_approve 开关。
    if blocked:
        return False, (request_id,)
    if hook_allowed:
        return True, (request_id,)

    human_id = execution.begin_approval_request(
        invocation_id,
        expected_version=expected_version,
        expected_input_hash=snapshot.input_hash,
        permission_mode=mode,
        stage="human_approval",
    )
    # 使用本次登记的审批 ID；后台审批器不按工具名或“最新请求”猜测归属。
    # 普通审批器保留原 ask 接口，取消或异常直接传播，不降级重问。
    ask_registered = getattr(approver, "ask_registered", None)
    if ask_registered is None:
        allowed = await approver.ask(
            tool.name,
            snapshot.final_input.as_dict(),
            reason,
        )
    else:
        allowed = await ask_registered(
            human_id,
            tool.name,
            snapshot.final_input.as_dict(),
            reason,
        )
    if type(allowed) is not bool:
        raise ExecutionStoreError("审批器必须返回明确的布尔回答")
    execution.complete_approval_request(
        human_id,
        result=JsonObject(json.dumps({"allowed": allowed})),
    )
    # 回答落盘后才检查它现在是否仍适用；陈旧回答保留，但不能继续执行。
    recheck("human_approval_after")
    return allowed, (request_id, human_id)


def authorize_tool_call(
    execution: ExecutionStore,
    invocation_id: str,
    *,
    expected_version: int,
    permissions: Permissions,
    tool: Tool,
    pre: HookOutcome,
    hooks_may_approve: bool,
    approval_ids: tuple[str, ...] = (),
) -> ToolInvocation:
    """由受信任运行时提交本次授权；不接收“已经批准”的布尔证明。

    pre 必须来自本次最终输入对应的 PreToolUse；需要审批时，调用方
    已完成 request_tool_approval，传回其审批 ID，而不是仅传返回布尔值。
    """
    snapshot = execution.get_invocation(invocation_id)
    if snapshot is None:
        raise ExecutionStoreError("调用不存在")
    if snapshot.version != expected_version:
        raise VersionConflict("授权对应的调用版本已经变化")
    if snapshot.final_input is None or snapshot.input_hash is None:
        raise ExecutionStoreError("授权调用尚未保存最终输入")
    mode = permissions.mode

    # 这里没有 await：使用当前真实权限重查，不沿用审批开始前的策略。
    policy = check_tool_permission(
        execution,
        invocation_id,
        expected_version=expected_version,
        permissions=permissions,
        tool=tool,
        source="authorization",
    )
    decision = merge_pretool_permission(
        policy, pre, hooks_may_approve=hooks_may_approve,
    )
    if permissions.mode != mode:
        raise ExecutionStoreError("授权检查期间权限模式已变化")
    if decision.verdict == "deny":
        raise ExecutionStoreError(f"调用未获授权：{decision.reason}")

    # 只保存参与合并的前置结论及开关；参数正文仍留在调用／审批表。
    pretool = JsonObject(json.dumps(
        {
            "blocked": pre.blocked,
            "permission": pre.permission,
            "reason": pre.reason,
            "permission_reason": pre.permission_reason,
            "hooks_may_approve": hooks_may_approve,
        },
        ensure_ascii=False,
    ))
    # 存储入口会读取实际审批回答、拒绝遗漏请求，并按版本提交状态及事件。
    # 当前策略为 ask 时，只有匹配的已保存肯定回答才能完成这次授权。
    return execution.commit_authorization(
        invocation_id,
        expected_version=expected_version,
        expected_input_hash=snapshot.input_hash,
        permission_mode=mode,
        policy=policy,
        decision=decision,
        pretool=pretool,
        approval_ids=approval_ids,
    )

def prepare_tool_run(
    execution: ExecutionStore,
    invocation_id: str,
    *,
    expected_version: int,
    permissions: Permissions,
    tool: Tool,
    pre: HookOutcome,
    hooks_may_approve: bool,
    approval_ids: tuple[str, ...] = (),
) -> ToolInvocation:
    """复核本次授权并提交 running；返回后才允许调用实际工具。

    调用方已完成本次最终输入的 PreToolUse、预拒绝及必要异步审批。
    expected_version 是 proposed 输入版本；此入口不恢复历史 authorized。
    """
    mode = permissions.mode
    # 复用完整授权入口：重算真实策略、合并前置判定，并核对全部审批。
    # 不接受客户端 approved 布尔值，也不靠读取旧 authorized 自动续跑。
    authorized = authorize_tool_call(
        execution,
        invocation_id,
        expected_version=expected_version,
        permissions=permissions,
        tool=tool,
        pre=pre,
        hooks_may_approve=hooks_may_approve,
        approval_ids=approval_ids,
    )
    # 整段没有 await；不在授权与 running 之间安排新的外部等待。
    # 若检测到模式变化，保留已提交的授权事实并停止，不执行工具。
    if permissions.mode != mode:
        raise ExecutionStoreError("运行登记前权限模式已变化，须重新核对")
    # 存储再次检查完整快照及任务状态；事务失败直接传播给调用方。
    # 本函数只返回 running 记录，不执行 tool.run 或 PostToolUse。
    return execution.begin_tool_run(authorized)

async def run_tool_call(
    execution: ExecutionStore,
    invocation_id: str,
    *,
    expected_version: int,
    permissions: Permissions,
    tool: Tool,
    tool_ctx: ToolContext,
    tool_use_id: str,
    pre: HookOutcome,
    hooks_may_approve: bool,
    approval_ids: tuple[str, ...] = (),
) -> tuple[ToolInvocation, ToolResult]:
    """执行本次已准备的调用，先保存真实结果，再返回完成快照及结果。

    调用方已完成最终输入的 PreToolUse、预拒绝和必要审批，只有最终
    ask 才进入审批等待。本入口只开始新的 proposed 调用，不恢复历史
    running；已保存结果由后续核对路径通过 get_tool_result 读取。
    """
    if not isinstance(tool_use_id, str) or not tool_use_id.strip():
        raise ContractError("tool_use_id 必须是非空字符串")
    # 相对工具路径会按 ToolContext.cwd 解释，必须与本次权限项目一致。
    # 沙箱与会话状态仍由所属 Session 提供，不从模型输入构造上下文。
    if (
        not tool_ctx.cwd.is_absolute()
        or tool_ctx.cwd.resolve() != permissions.project
    ):
        raise ExecutionStoreError("工具上下文不属于当前权限项目")

    # 使用真实权限完成本次授权并提交 running；失败时不进入工具执行。
    # 这里到 tool.run 之前没有 await，也不额外检查一次 authorized 策略。
    running = prepare_tool_run(
        execution,
        invocation_id,
        expected_version=expected_version,
        permissions=permissions,
        tool=tool,
        pre=pre,
        hooks_may_approve=hooks_may_approve,
        approval_ids=approval_ids,
    )

    # 仅接入真实内置实现；同名自定义工具不冒充受控文件能力。
    # replace 保留共享的 read_files 等集合，调用绑定不写回 Session.tool_ctx。
    call_ctx = tool_ctx
    if recovery_capability(tool) == RecoveryCapability.FILE_CHECKPOINT:
        call_ctx = replace(tool_ctx, file_writer=file_writer(execution, running, permissions))

    try:
        # 沿用 Session 的展示归属；子代理仍能关联到模型工具调用 ID。
        # 执行输入直接取自刚登记的运行快照，避免另传一份不同参数。
        call_scope = ev.active_tool_call.set(tool_use_id)
        try:
            if isinstance(tool, ManagedReviewTask):
                result = await tool.run_managed(execution, running)
            elif type(tool) is McpTool:
                from mo_harness.runtime.mcp_operations import run_managed_mcp
                result = await run_managed_mcp(execution, running, tool, call_ctx)
            else:
                result = await tool.run(running.final_input.as_dict(), call_ctx)
        finally:
            # 成功、异常和取消均恢复原上下文，不污染下一次工具调用。
            ev.active_tool_call.reset(call_scope)
    except FileCheckpointError:
        # 文件事实未确认时保留 running；不能转换成已确认的工具失败。
        raise
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, UnicodeError) as exc:
        if isinstance(tool, ManagedReviewTask) or type(tool) is McpTool:
            # 子执行含转录和持久化。未确认的异常须保留 running 供收尾核对。
            raise
        # 捕获集合与当前 Session.TOOL_CRASHES 相同，仅包住实际工具执行。
        # 取消及未列入的异常继续传播，调用保留 running 且无伪造结果。
        result = ToolResult(
            f"{tool.name} 执行异常：{type(exc).__name__}：{exc}",
            True,
        )

    # 必须在上面的异常捕获范围之外提交；数据库错误不能冒充工具返回。
    # 提交失败直接上抛，不重跑 tool.run；缺少持久结果时交恢复路径核对。
    completed = execution.record_tool_result(running, result=result)
    # UI、PostToolUse 和模型消息由后续接入层处理，真实结果已先行提交。
    return completed, result


async def run_posttool_hook(
    execution: ExecutionStore,
    completed: ToolInvocation,
    *,
    permissions: Permissions,
    hooks: HookEngine,
    report: Callable[[HookOutcome, str], None],
    bus: ev.EventBus,
) -> ToolResult:
    """登记并等待一次后置 Hook，保存返回后生成供模型使用的结果。

    completed 来自已提交的工具完成快照；本入口不执行或重跑工具。
    调用方负责先同步 Hook 所需转录，并保持原有成功 UI 更新顺序；
    本函数不写模型历史，也不自动恢复已登记但尚无确认返回的 Hook。
    """
    if not isinstance(completed, ToolInvocation):
        raise ContractError("后置 Hook 必须接收工具完成快照")
    tasks = TaskStore(execution.database)
    task = tasks.get_task(completed.task_id)
    if task is None:
        raise ExecutionStoreError("后置 Hook 对应任务不存在")
    session = tasks.get_session(task.session_id)
    if session is None:
        raise ExecutionStoreError("后置 Hook 所属会话不存在")
    requested = Path(session.requested_cwd)
    actual = Path(session.cwd)
    transcript = Path(session.transcript_path)
    if not requested.is_absolute() or not actual.is_absolute() or not transcript.is_absolute():
        raise ExecutionStoreError("后置 Hook 所属会话路径必须为绝对路径")
    # 后置 Hook 也能产生外部副作用，不能借其他会话的引擎或目录启动。
    # 这里只核对归属与当前模式，不重新授予已完成工具执行权限。
    if (
        permissions.requested_project != requested.absolute()
        or permissions.project != actual.resolve()
        or hooks.session_id != task.session_id
        or not hooks.cwd.is_absolute()
        or hooks.cwd.resolve() != actual.resolve()
        or not hooks.transcript_path.is_absolute()
        or hooks.transcript_path.resolve() != transcript.resolve()
    ):
        raise ExecutionStoreError("后置 Hook 上下文不属于调用所在会话")
    mode = permissions.mode
    if hooks.permission_mode != mode:
        raise ExecutionStoreError("后置 Hook 与当前权限模式不一致")

    # 正文必须从已保存的真实结果读取，不能传入已拼接反馈的展示结果。
    result = execution.get_tool_result(completed.invocation_id)
    if result is None:
        raise ExecutionStoreError("后置 Hook 对应的真实工具结果尚未保存")
    # 短事务核对完整完成快照、结果绑定和任务状态，拒绝重复登记。
    # 开始记录及事件提交失败时，下面的外部 await 不会发生。
    posttool_id = execution.begin_posttool_run(completed, permission_mode=mode)
    # 从登记到调用引擎之间没有其他 await；取消或异常直接传播，
    # 保留已登记但尚无确认返回的记录，不伪造 Hook 回答或重跑工具。
    post = await hooks.run(
        "PostToolUse",
        tool_name=completed.tool_name,
        tool_input=completed.final_input.as_dict(),
        tool_response={"content": result.content, "is_error": result.is_error},
    )
    # 先保存完整聚合返回，再调用报告回调或向模型结果附加反馈。
    # 等待期间任务或模式变化不抹掉旧返回；本步骤不授予后续执行权。
    # 序列化或提交失败继续抛出，已有工具结果仍保持原样。
    execution.complete_posttool_run(
        posttool_id,
        outcome=JsonObject(json.dumps(asdict(post), ensure_ascii=False)),
    )
    report(post, "PostToolUse")

    # 沿用 Session 的反馈规则：阻断只附加说明，无法撤销工具副作用。
    # 返回新 ToolResult 供调用方配对模型消息，绝不覆盖持久真实结果。
    feedback = [post.reason] if post.blocked else []
    feedback += post.context
    if feedback:
        if post.blocked:
            bus.emit(ev.HookBlocked("PostToolUse", post.reason))
        joined = "\n\n".join(f for f in feedback if f)
        note = f"<system-reminder>\nPostToolUse Hook 反馈：\n{joined}\n</system-reminder>"
        result = ToolResult(f"{result.content}\n\n{note}", result.is_error)
    return result
