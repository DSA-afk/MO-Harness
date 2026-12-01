"""显式独立 Worker；首版一次领取一个任务，不自动恢复未知执行。"""

from __future__ import annotations

from mo_harness.core import events as ev
import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from contextlib import aclosing, contextmanager
from pathlib import Path
from mo_harness.tasks.resource_usage import ResourceSampler
from mo_harness.config import (
    REPO_MODELS, api_key_for, config_dir, load_models, load_secrets, load_settings,
)
from mo_harness.extensions.mcp_client import (
    McpManager, default_mcp_files, load_server_configs,
)
from mo_harness.providers.client import OpenAICompatProvider, ProviderError
from mo_harness.runtime.background_config import capture_runtime
from mo_harness.runtime.loop import Session, default_hook_settings
from mo_harness.runtime.recovery import RecoveryRequired
from mo_harness.security import processes
from mo_harness.security.hooks import BEFORE_TASK_COMPLETE, HookEngine
from mo_harness.security.windows_job import (
    join_supervisor_job, supervisor_job_is_alone,
)
from mo_harness.storage.database import Database
from mo_harness.storage.diagnostics import observe_process
from mo_harness.storage.execution_store import ExecutionStore
from mo_harness.storage.jsonl_io import _locked
from mo_harness.storage.managed_child_store import writer_workspace
from mo_harness.storage.workflow_store import pairing
from mo_harness.tasks.workflow_tools import StageRead, StageWrite
from mo_harness.storage.worker_store import (
    dispatch_links, review_slot,
    ExecutionLost, OwnedDatabase, WorkerOwner, answer_human_approval,
    list_human_approvals, request_cancel,
)
from mo_harness.tasks.managed_agent import (
    COORDINATOR_SYSTEM, WRITER_SYSTEM, ChildArtifactWrite, ForkSnapshotRejected,
    ManagedReviewTask, ReviewQueued, structured_review,
)
from mo_harness.tasks.service import TaskService


class BudgetedProvider:
    def __init__(self, provider, owner):
        self.provider, self.owner = provider, owner

    async def stream(self, spec, system, messages, tools):
        # 每次主请求、压缩请求均走同一持久账本；中断保留整个窗口的预留。
        reserved = spec.context_window
        try:
            number = self.owner.reserve_request(reserved)
        except ExecutionLost:
            raise
        except RuntimeError as error:
            # 记录本地预留阶段拒绝，具体预算或状态原因由账本核对。
            raise ProviderError(
                str(error),
                error_code="reservation_rejected",
                error_boundary="execution_guard",
            ) from error
        usage = None
        async with aclosing(
            self.provider.stream(spec, system, messages, tools)
        ) as stream:
            async for chunk in stream:
                self.owner.action_check()
                value = chunk.get("usage")
                if isinstance(value, dict):
                    parts = (
                        value.get("prompt_tokens"),
                        value.get("completion_tokens"),
                    )
                    if all(type(n) is int and n >= 0 for n in parts):
                        usage = sum(parts)
                yield chunk
        # 只有流正常结束且返回合法用量才结算；缺失用量不退回预留。
        if usage is not None:
            self.owner.settle_request(number, reserved, usage)


class OwnedHooks(HookEngine):
    def __init__(self, original, owner):
        super().__init__(
            original.registrations, original.session_id,
            original.transcript_path, original.cwd,
            secret_env=original.secret_env,
        )
        self.permission_mode = original.permission_mode
        self.offline = original.offline
        self.owner = owner

    async def run(self, event, **fields):
        # 取消后仍允许受保护的 SessionEnd 清理；失效执行权不能启动新 Hook。
        self.owner.require() if event == "SessionEnd" else self.owner.action_check()
        return await super().run(event, **fields)

    async def _run_one(self, registration, payload):
        # 登记覆盖前台和 async Hook；超时、取消或存储失败保持未确认。
        event = payload["hook_event_name"]
        self.owner.require() if event == "SessionEnd" else self.owner.action_check()
        # 并行 Hook 可以使用同一事件名；调用身份使起止记录保持精确配对。
        observation_id = uuid.uuid4().hex
        self.owner.hook_started(event, observation_id=observation_id)
        result = await super()._run_one(registration, payload)
        # 只记录受信任注册项的命令摘要，验收声明不能传入可执行命令文本。
        digest = hashlib.sha256(registration.command.encode("utf-8")).hexdigest() if event == BEFORE_TASK_COMPLETE else None
        self.owner.hook_finished(event, result[1], command_sha256=digest, observation_id=observation_id)
        return result


@contextmanager
def _observe_stage(owner, stage):
    # 起点用于诊断尚未返回的阶段；只记录类型和耗时，不复制过程正文。
    observation_id = uuid.uuid4().hex
    owner.record_stage_observation(stage, observation_id)
    started = time.monotonic()
    try:
        yield
    finally:
        owner.record_stage_observation(stage, observation_id, finished=True, duration=time.monotonic() - started)


class ObservedMcpManager(McpManager):
    def __init__(self, configs, owner):
        super().__init__(configs, log_dir=config_dir() / "logs")
        self.owner = owner

    async def discover(self, refresh=False):
        with _observe_stage(self.owner, "mcp_discover"):
            return await super().discover(refresh)

    async def close(self):
        with _observe_stage(self.owner, "mcp_close"):
            await super().close()


class WaitingApprover:
    def __init__(self, owner):
        self.owner = owner

    async def ask(self, name, tool_input, reason):
        # 普通提问没有工具审批 ID，不能消费工具回答来批准提问或解除规划模式。
        # 保留等待；由外层心跳循环消费取消及总时限，不制造回答。
        self.owner.action_check()
        self.owner.attention(name, reason)
        await asyncio.Future()
        raise AssertionError("未收到明确审批回答")

    async def ask_registered(self, approval_id, name, tool_input, reason):
        # 只有受管理执行器传入的确切请求可以消费；读取也绑定本次执行权。
        execution = ExecutionStore(OwnedDatabase(self.owner))
        try:
            self.owner.action_check()
            self.owner.attention(name, reason)
            while True:
                # 无回答时继续等；每轮检查执行权、未知事实、取消和期限。
                self.owner.action_check()
                saved = execution.get_approval_request(approval_id)
                if saved is None:
                    raise ExecutionLost("工具审批记录缺失，须停止核对")
                request = saved.as_dict()
                invocation = execution.get_invocation(request["invocation_id"])
                if (
                    request["stage"] != "human_approval"
                    or invocation is None
                    or invocation.task_id != self.owner.task_id
                    or invocation.attempt_id != self.owner.attempt_id
                    or invocation.tool_name != name
                    or request["final_input"] != tool_input
                ):
                    raise ExecutionLost("工具审批不属于本次调用，须停止核对")
                if request["result"] is not None:
                    allowed = request["result"].get("allowed")
                    if type(allowed) is not bool:
                        raise ExecutionLost("工具审批回答不是明确布尔值，须停止核对")
                    # 回答不能越过刚发生的取消；授权仍由执行器复核当前权限。
                    self.owner.action_check()
                    return allowed
                # 连接已关闭，没有数据库事务跨越等待。
                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            # 本循环可能先于外层发现取消，先保存观察事实再继续资源清理。
            self.owner.observe_stop()
            raise

def _restore_environment(profile):
    # Worker 是独立进程，恢复目录型配置入口不会改变提交／观察进程的环境。
    if str(Path.home().resolve()) != profile["home"]:
        raise RuntimeError("Worker 与提交时的用户目录不一致")
    os.chdir(profile["process_cwd"])
    os.environ["AGENTFORGE_HARNESS_CONFIG"] = profile["config_dir"]
    os.environ["AGENTFORGE_WORKSPACE"] = profile["workspace_root"]
    os.environ["AGENTFORGE_SESSIONS_DIR"] = profile["sessions_root"]


async def run_one(database, args):

    # 实际 Python 进程先加入本次 Job，成功后才领取任务或装配扩展。
    # Supervisor 已退出、Job 不存在或加入失败时直接停止，不降级执行。
    if getattr(args, "supervised", False):
        join_supervisor_job(args.worker_id)
    
    service = TaskService(database)
    task = service.get_task(args.session, args.task_id)
    # 只读首条提交事实。旧任务无验收路径，继续沿用普通轮次结束语义。
    submitted = service.events.read_events(task.task_id, limit=1)
    declaration = submitted[0].payload.as_dict() if submitted and submitted[0].event_type == "task_submitted" else {}
    json_artifact_path = declaration.get("json_artifact_path")
    acceptance_spec = declaration.get("acceptance_spec")
    root_session = service.tasks.get_session(args.session)
    profile = service.get_profile(args.session)
    values = profile.as_dict()
    _restore_environment(values)

    def verify_profile():
        # 各进程领取前和装配完成后都复核，配置变化时尚未发出外部请求。
        if capture_runtime(Path(values["requested_cwd"]), values["model_id"]) != profile:
            raise RuntimeError("后台配置已变化，停止执行；未采用当前新配置")

    verify_profile()

    phase = getattr(args, "review_phase", None)
    owner = WorkerOwner.claim(
        database,
        args.session,
        args.task_id,
        args.max_requests,
        args.token_limit,
        args.timeout,
        # 只传递本次启动身份；直接调用的旧 Namespace 可以没有该字段。
        worker_id=getattr(args, "worker_id", None),
        phase=phase, invocation_id=getattr(args, "review_invocation", None),
    )
    execution = ExecutionStore(OwnedDatabase(owner))
    # 子执行始终使用根的固定配置，独立会话只继承本次明确委派的目标和工具。
    task = service.tasks.get_task(owner.task_id)
    if owner.depth:
        json_artifact_path = None
        acceptance_spec = None
    session = None
    session_started = False
    cleanup_attempted = False
    cleanup_ok = True
    result = {"reason": "error", "text": ""}
    completion_hook = None
    stopping = False
    waiting = None
    child_result = None
    original = None
    with database.read() as connection:
        remaining = max(0.0, owner.check(connection)["deadline"] - time.time())
    local_deadline = time.monotonic() + remaining

    async def cleanup():
        nonlocal cleanup_ok, cleanup_attempted
        cleanup_attempted = True
        try:
            with _observe_stage(owner, "worker_cleanup"):
                if session_started:
                    if waiting is None:
                        await session.close()
                    else:
                        await session.close("waiting_children")
                else:
                    # 配置尚未复核时只收资源，不启动 SessionEnd 等新外部活动。
                    steps = [
                        session.hooks.close,
                        lambda: session._retry_startups(final=True),
                    ]
                    if session.mcp is not None:
                        steps.append(session.mcp.close)
                    await processes.run_cleanup(*steps)
        except BaseException:
            cleanup_ok = False
            raise

    async def execute():
        nonlocal session, session_started, completion_hook, waiting, original, json_artifact_path
        settings = load_settings(config_dir() / "settings.toml")
        models = load_models([REPO_MODELS, config_dir() / "models.toml"])
        secrets = load_secrets()
        model = models[values["model_id"]]
        api_key_for(model, secrets)
        owner.action_check()
        provider = BudgetedProvider(OpenAICompatProvider(secrets), owner)
        registered = root_session
        if owner.review is not None:
            # 检查直接父会话的委派身份。中间层恢复也必须再次匹配根的原调用。
            link = owner.review
            parent = service.tasks.get_session(link["parent_session"])
            original = execution.get_invocation(link["invocation_id"])
            identity = json.loads(link["payload_json"])
            child_session = service.tasks.get_session(link["child_session"])
            ref = Path("managed-agents") / (link["child_session"] + ".jsonl")
            if (original is None or original.status.value != "running"
                    or original.task_id != link["parent_id"] or original.attempt_id != link["parent_attempt"]
                    or original.version != identity["running_version"] or original.input_hash != identity["input_hash"]
                    or identity["model_id"] != model.id or original.final_input is None
                    or identity["mode"] not in ("isolated", "fork")
                    or identity["mode"] != original.final_input.as_dict().get("mode", "isolated")
                    or owner.agent != original.final_input.as_dict()["subagent_type"]
                    or identity["subagent_type"] != owner.agent or parent is None
                    or identity["child_session_id"] != link["child_session"]
                    or identity["transcript_ref"] != ref.as_posix() or child_session is None
                    or child_session.parent_session_id != parent.session_id
                    or Path(child_session.transcript_path) != Path(parent.transcript_path).parent / ref):
                raise ExecutionLost("子复核与持久父调用、模型或转录身份不符")
            verify_profile()
            owner.action_check()
            if owner.agent == "review":
                review = ManagedReviewTask(owner, provider, model, parent)
                return await review.execute_claimed_review(
                    original, link["child_session"], ref,
                    fork_identity=identity if identity["mode"] == "fork" else None,
                )
            if owner.agent not in {"coordinator", "writer"} or identity["mode"] != "isolated":
                raise ExecutionLost("中间层角色或上下文模式不符")
            if owner.agent == "writer":
                # 工作目录源自父登记目录和程序分配的 UUID，独占创建防止接管既有同名目录。
                work = writer_workspace(Path(parent.cwd), child_session.session_id)
                if (not owner.allow_child_artifacts or Path(child_session.cwd) != work
                        or Path(child_session.requested_cwd) != work):
                    raise ExecutionLost("writer 工作区或根任务授权与登记信息不符")
                work.mkdir(mode=0o700, parents=True, exist_ok=False)
                json_artifact_path = "result.json"
            registered = child_session

        review = ManagedReviewTask(owner, provider, model, registered)
        coordinator = owner.agent == "coordinator"
        writer = owner.agent == "writer"
        stage_scope = owner.workflow_scope
        restricted = coordinator or writer or stage_scope is not None
        mcp = None
        if settings.mcp_enabled and not restricted:
            files = [Path(p).expanduser() for p in settings.mcp_files]
            configs = load_server_configs(
                files or default_mcp_files(Path(values["cwd"])),
            )
            if configs:
                mcp = ObservedMcpManager(configs, owner)

        transcript = Path(registered.transcript_path)
        if (phase == "resume" or owner.continuation is not None) and not transcript.is_file():
            raise ExecutionLost("原父会话转录缺失，停止委派恢复")
        resume = (
            {
                "resume_from": transcript,
                "resume_execution": execution,
                "resume_session_id": registered.session_id,
            }
            if transcript.exists()
            else {"registered_session": registered}
        )
        owner.action_check()
        session = Session(
            cwd=Path(registered.requested_cwd),
            model=review.model if restricted else model,
            provider=provider,
            settings=settings,
            approver=WaitingApprover(owner),
            mcp=mcp,
            models=models,
            agents={},
            tools={} if stage_scope is not None else (
                {"Write": ChildArtifactWrite()} if writer else ({"Task": review} if coordinator else None)),
            skills={} if restricted else None,
            commands={} if restricted else None,
            system_prompt=WRITER_SYSTEM if writer else (COORDINATOR_SYSTEM if coordinator else None),
            # writer 继承已经指纹校验的父项目 Hook 来源，工作目录仍是子目录。
            hook_settings=(default_hook_settings(Path(values["cwd"])) if writer and not settings.hook_settings else None),
            execution_guard=owner.require,
            **resume,
        )

        # 当前 Worker 固定持有本段任务身份，避免从整份会话转录反推归属。
        def observe_runtime(event):
            if isinstance(event, ev.ModelRequestUpdated):
                owner.record_model_observation(event.data)
            elif isinstance(event, ev.HarnessStageUpdated):
                owner.record_stage_observation(
                    event.stage, event.observation_id, finished=event.finished, duration=event.duration_seconds,
                )

        session.bus.subscribe(observe_runtime)

        # agents={} 关闭普通委派；一个纯 review 批次最多交给两个独立 Worker。
        # 替换的是尚未启动的引擎；新引擎自身仍是进程资源的真实 owner。
        session.hooks = OwnedHooks(session.hooks, owner)
        # 首批不开放未接入后台进程归属或独立模型额度的工具。
        session.tools.pop("Bash", None)
        session.tools.pop("Judge", None)
        review.separate_worker = getattr(args, "dispatch_reviews", False)
        if stage_scope is not None:
            # 同组双 Worker 不能运行具有任意外部副作用的扩展；原配置漂移仍由 verify_profile 拒绝。
            if settings.mcp_enabled or session.hooks.registrations:
                raise ExecutionLost("并行文件阶段的配置包含无法隔离的 MCP 或 Hook")
            session.tools.update(Read=StageRead(stage_scope["read"], session.permissions),
                                 Write=StageWrite(stage_scope["write"], session.permissions))
        elif not writer:
            review.parent_permissions = session.permissions
            session.tools["Task"] = review
        try:
            verify_profile()
            owner.action_check()
            session_started = True
            if owner.continuation is not None:
                # 已提交的目标及配对结果在原转录中，恢复时不再发送一遍。
                await session.connect_mcp()
                ended = await session._send_bound(None, execution, task.task_id, owner.attempt_id,
                                                  {"reason": "manual_pause", "turn": owner.continuation})
            elif phase == "resume":
                # 重建本进程的连接；逻辑会话仍是原来那一次。
                await session.connect_mcp()
                ended = await session.resume_review(
                    execution=execution, task_id=task.task_id, attempt_id=owner.attempt_id,
                )
            else:
                await session.start()
                goal = task.goal
                if json_artifact_path is not None:
                    # 告知模型用户声明的路径。验收仍读取持久快照并独立检查实际产物。
                    quoted_path = json.dumps(json_artifact_path, ensure_ascii=False)
                    goal += f"\n\n必需产物：在工作区的 {quoted_path} 生成 UTF-8 JSON 文件。"
                if acceptance_spec:
                    goal += "\n\n提交时声明的验收条件：" + json.dumps(acceptance_spec, ensure_ascii=False)
                ended = await session.send(
                    goal,
                    execution=execution,
                    task_id=task.task_id,
                    attempt_id=owner.attempt_id,
                )
            if ended.reason == "done" and (json_artifact_path is not None or acceptance_spec is not None):
                # 只有声明验收条件的正常轮次才检查业务完成。
                hooks = session.hooks
                if not hooks.for_event(BEFORE_TASK_COMPLETE):
                    completion_hook = {"status": "not_configured"}
                else:
                    # 先让此前已经启动的异步 Hook 收敛，再检查产物和执行事实。
                    await hooks.drain()
                    evidence = owner.preview_json_completion(
                        json_artifact_path, session.permissions, acceptance_spec=acceptance_spec,
                    )
                    if not evidence["passed"]:
                        completion_hook = {"status": "not_run", "reason": evidence["reason"]}
                    else:
                        # 使用原有执行权、进程归属、取消和超时。只传证据字段。
                        outcome = await hooks.run(
                            BEFORE_TASK_COMPLETE,
                            task_id=task.task_id,
                            attempt_id=owner.attempt_id,
                            artifact=evidence,
                        )
                        reason = ""
                        if outcome.blocked:
                            status = "blocked"
                            reason = outcome.reason or "任务完成 Hook 已拒绝"
                        elif outcome.failed:
                            status = "failed"
                            reason = outcome.notices[0]
                        else:
                            status = "passed"
                        completion_hook = {"status": status}
                        if reason:
                            # 只保存有界摘要，并以 UTF-8 替代不可编码字符。
                            completion_hook["reason"] = reason[:300].encode(
                                "utf-8", errors="replace",
                            ).decode("utf-8")
            return ended
        except ReviewQueued as handoff:
            waiting = handoff
            raise
        finally:
            await cleanup()

    # 在装配 Session、启动 Hook/MCP 和请求模型前保存本段执行的基线。
    resources = ResourceSampler(owner)
    resources.sample("initial")
    operation = asyncio.create_task(execute())
    try:
        while not operation.done():
            await asyncio.wait((operation,), timeout=1.0)
            # 复用原等待循环；实际间隔可能受执行和采样开销影响。
            resources.sample("periodic")
            if operation.done():
                break
            # 清理阶段也继续续租；仅发送一次取消，不反复打断同一资源收尾。
            owner.heartbeat()
            if not stopping:
                try:
                    owner.action_check()
                    if time.monotonic() >= local_deadline:
                        raise asyncio.CancelledError("后台任务达到本地总时限")
                except asyncio.CancelledError:
                    owner.observe_stop()
                    stopping = True
                    operation.cancel()
        ended = await operation
        if owner.agent == "review":
            child_result = ended
        elif owner.agent in {"coordinator", "writer"} and ended.reason not in {"cancelled", "timeout"} and not stopping:
            # 汇总文本归入根的原 Task；执行中断则交给下方的未知结果处理。
            child_result = structured_review(task.session_id, ended.text, error=(
                "" if ended.reason == "done" else (ended.text or ended.reason)
            ))
        else:
            reason = (
                "timeout"
                if stopping and time.monotonic() >= local_deadline
                else ended.reason
            )
            result = {"reason": reason, "text": ended.text}
    except ReviewQueued:
        result = {"reason": "waiting_children", "text": ""}
    except ForkSnapshotRejected as error:
        result = {"reason": "fork_snapshot_rejected", "text": str(error)}
    except asyncio.CancelledError:
        operation.cancel()
        try:
            await processes.wait_cleanup(operation)
        except BaseException:
            pass
        reason = "timeout" if time.monotonic() >= local_deadline else "cancelled"
        result = {"reason": reason, "text": ""}
    except Exception as error:
        # 异常不触发重试；恢复核对异常不得被普通失败释放执行槽。
        if isinstance(error, (ExecutionLost, RecoveryRequired)):
            cleanup_ok = False
        result = {"reason": "error", "text": f"{type(error).__name__}: {error}"}
    finally:
        if not operation.done():
            operation.cancel()
            try:
                await processes.wait_cleanup(operation)
            except BaseException:
                cleanup_ok = False
        # 构造后、start 前的失败也要关闭已经装配的会话资源。
        if session is not None and not cleanup_attempted:
            try:
                await cleanup()
            except BaseException:
                cleanup_ok = False

        # 清理结束后、提交任务终态或委派交接之前保存最后一帧。
        resources.sample("final")

    # 清理后若仍有 Job 内后代，不能以普通完成释放执行槽。
    # 查询失败也直接抛出，保持未完成记录，由 Supervisor 收敛后转核对。
    if getattr(args, "supervised", False):
        cleanup_ok = supervisor_job_is_alone(args.worker_id) and cleanup_ok

    # 失效执行者在这里也不能补写结果；持久旧实例保留给 Supervisor 核对。
    if waiting is not None and result["reason"] == "waiting_children" and owner.yield_review(waiting, cleanup_ok):
        return {"task_id": task.task_id, "task_status": "waiting_children", **result}
    if owner.review is not None:
        if child_result is not None and cleanup_ok:
            status = owner.finish_review_child(
                original, child_result, permissions=session.permissions if session else None,
                completion_hook=completion_hook,
            )
            return {"task_id": task.task_id, "task_status": status, "reason": "review_delivered"}
        # 只有快照校验的已知拒绝可沿用真实清理结论；其他无返回情形保留子槽。
        owner.observe_stop()
        if result["reason"] != "fork_snapshot_rejected":
            cleanup_ok = False

    status = owner.finish(
        result, cleanup_ok, json_artifact_path=json_artifact_path, acceptance_spec=acceptance_spec,
        completion_hook=completion_hook,
        permissions=(
            session.permissions if (json_artifact_path is not None or acceptance_spec is not None) and session is not None
            else None
        ),
    )
    return {"task_id": task.task_id, "task_status": status, **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description="MO-Harness 单任务后台 Worker")
    parser.add_argument("--db", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    cancel = commands.add_parser("cancel")
    approvals = commands.add_parser("approvals", help="查看本任务未回答的工具审批")
    answer = commands.add_parser("answer", help="明确回答一项已登记工具审批")
    for command in (run, cancel, approvals, answer):
        command.add_argument("task_id")
        command.add_argument("--session", required=True)
    # 可选参数由 Supervisor 生成；手动运行 Worker 仍可省略。
    run.add_argument("--worker-id")
    run.add_argument("--dispatch-reviews", action="store_true")
    run.add_argument("--review-phase", choices=("child", "resume"))
    run.add_argument("--review-invocation")
    # 仅由 Windows Supervisor 传入；普通直接 Worker 保留现有入口。
    run.add_argument(
        "--supervised",
        action="store_true",
        help="加入本次 Windows Supervisor 的 Job Object",
    )
    for name in ("max-requests", "token-limit", "timeout"):
        run.add_argument("--" + name, type=int, required=True)
    cancel.add_argument("--request-key", required=True)
    # 审批 ID 必须显式给出；两种回答互斥且必选，不能依靠默认值作答。
    answer.add_argument("approval_id")
    decision = answer.add_mutually_exclusive_group(required=True)
    decision.add_argument("--allow", dest="allowed", action="store_true")
    decision.add_argument("--deny", dest="allowed", action="store_false")
    args = parser.parse_args(argv)
    database = Database(args.db.expanduser().resolve())
    try:
        if args.command == "cancel":
            with observe_process(database.path, "cli", periodic=False):
                output = request_cancel(
                    database,
                    args.session,
                    args.task_id,
                    args.request_key,
                )
        elif args.command == "approvals":
            output = list_human_approvals(database, args.session, args.task_id)
        elif args.command == "answer":
            # 只保存回答事实；不抢执行锁，也不在观察进程中授权或执行工具。
            with observe_process(database.path, "cli", periodic=False):
                output = answer_human_approval(
                    database, args.session, args.task_id, args.approval_id, args.allowed,
                )
        else:
            # 复用已有跨进程锁原语；数据库真实路径使目录别名共用同一个锁。
            # 持锁覆盖执行与收尾，旧 Worker 仍活着时不能启动第二份执行。
            with observe_process(database.path, "worker") as observation:
                slot = 0
                if args.review_phase == "child":
                    with database.read() as connection:
                        slot = review_slot(dispatch_links(connection, args.task_id), args.review_invocation)
                elif args.review_phase is None:
                    with database.read() as connection:
                        stage_pair = pairing(connection, args.task_id)
                        slot = stage_pair["slot"] if stage_pair else 0
                with _locked(
                    database.path.with_name(database.path.name + (".worker.1" if slot else ".worker")),
                    0.1,
                ):
                    output = asyncio.run(run_one(database, args))
                if args.worker_id is None:
                    # 直接领取的 Worker 自行同步；由 Supervisor 启动的各段在整轮收尾后统一同步。
                    TaskService(database).sync_finished_log(args.session, args.task_id)
                returncode = 0 if output["task_status"] in {"paused", "succeeded", "cancelled", "waiting_children", "queued"} else 1
                observation.finish("exited" if returncode == 0 else "failed", returncode)
            print(json.dumps(output, ensure_ascii=False, indent=2))
            return returncode
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(f"mo-harness worker: {error}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
