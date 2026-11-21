"""后台 Task 的首个独立子 Agent，使用同一 Worker 的执行权和模型额度。"""

from __future__ import annotations

import json
import uuid
from contextlib import aclosing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mo_harness.config import ModelSpec
from mo_harness.core.messages import Message
from mo_harness.core.streaming import StreamAssembler
from mo_harness.extensions.agents import TaskTool
from mo_harness.providers.client import ProviderError
from mo_harness.storage.execution_store import ExecutionStore, ExecutionStoreError
from mo_harness.storage.managed_child_store import begin_queued_review, queue_review_child
from mo_harness.storage.transcript import Transcript
from mo_harness.tasks.models import (
    ContractError,
    InvocationStatus,
    JsonObject,
    SessionRecord,
    ToolInvocation,
)
from mo_harness.tools.base import Tool, ToolContext, ToolResult

if TYPE_CHECKING:
    from mo_harness.storage.worker_store import WorkerOwner
    from mo_harness.tasks.worker import BudgetedProvider


SYSTEM = (
    "你是独立复核子 Agent。只根据本次委派提供的信息复核，指出缺少的证据。"
    "只输出一个 JSON 对象，包含 summary（非空字符串）、findings（字符串数组）"
    "和 unresolved（字符串数组）。不用代码围栏，保持简短。"
)
# Provider 会最后合并 extra_body，保护子请求的消息、模型和工具边界。
REQUEST_FIELDS = frozenset({
    "model", "messages", "stream", "tools", "tool_choice", "parallel_tool_calls",
    "functions", "function_call", "n",
})


class ManagedReviewTask(Tool):
    name = "Task"
    input_schema = TaskTool.input_schema
    description = "委派给 review 子 Agent。请在 prompt 中附上待复核内容与证据。"
    # 沿用 Task 的权限判定类别。调用事实照常持久化，由恢复入口决定能否重放。
    read_only = True

    def __init__(
        self, owner: WorkerOwner, provider: BudgetedProvider, model: ModelSpec, parent: SessionRecord,
    ) -> None:
        self.owner, self.provider, self.parent = owner, provider, parent
        self.model = replace(
            model,
            thinking_field="" if model.thinking_field in REQUEST_FIELDS else model.thinking_field,
            extra_body={
                key: value for key, value in model.extra_body.items() if key not in REQUEST_FIELDS
            },
        )

    def check(self, tool_input: dict[str, Any]) -> str | None:
        # Session 对原始输入及 PreToolUse 重写后的输入均执行本检查。
        problem = super().check(tool_input)
        if problem:
            return problem
        if tool_input.keys() - self.input_schema["properties"].keys():
            return "后台 Task 仅接受 description、prompt 和 subagent_type"
        if tool_input["subagent_type"] != "review" or not tool_input["prompt"].strip():
            return "后台 Task 需要 subagent_type=review 及非空 prompt"
        return None

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        raise ExecutionStoreError("后台 Task 必须由受管理执行器启动")

    async def run_managed(self, execution: ExecutionStore, invocation: ToolInvocation) -> ToolResult:
        # 只有当前 owner 已持久提交 running 的最终调用才能发起子请求。
        if (
            getattr(execution.database, "owner", None) is not self.owner
            or invocation.task_id != self.owner.task_id
            or invocation.attempt_id != self.owner.attempt_id
            or invocation.tool_name != self.name
            or invocation.status != InvocationStatus.RUNNING
            or invocation.final_input is None
        ):
            raise ExecutionStoreError("后台 Task 缺少本次执行权或最终输入")

        self.owner.action_check()
        child_id = str(uuid.uuid4())
        transcript_ref = Path("managed-agents") / f"{child_id}.jsonl"

        # 先登记委派。即使此刻进程退出，也能找到尚未开始的子任务。
        queue_review_child(
            execution.database,
            invocation,
            self.parent,
            child_id,
            transcript_ref,
            self.model.id,
        )

        # 再次确认父执行可继续，领取成功后才写子转录并启动模型请求。
        self.owner.action_check()
        begin_queued_review(execution.database, invocation)
        # 子转录与父历史独立。关联信息取自程序，模型只收到本次委派文本。
        transcript = Transcript(
            Path(self.parent.transcript_path).parent / transcript_ref,
            child_id,
            Path(self.parent.cwd),
            write_guard=self.owner.require,
        )
        message = Message("user", invocation.final_input.as_dict()["prompt"].strip())
        transcript.append(message)

        result: dict[str, Any] = {
            "child_session_id": child_id,
            "status": "failed",
            "summary": "",
            "findings": [],
            "artifact_refs": [],
            "unresolved": [],
            "usage": None,
        }
        assembler = StreamAssembler()
        try:
            # 共用 BudgetedProvider。取消沿 await 传递，退出时关闭本地响应流。
            async with aclosing(self.provider.stream(self.model, SYSTEM, [message], [])) as stream:
                async for chunk in stream:
                    assembler.feed(chunk)
        except ProviderError:
            result["summary"] = "子 Agent 的模型请求失败或额度不足。"
        else:
            turn = assembler.finish()
            # 原文保存在子转录，父轮只接收通过程序校验的结果。
            raw = turn.text.encode("utf-8", errors="replace").decode("utf-8")
            transcript.append(Message("assistant", raw), finish_reason=turn.finish_reason)
            usage = turn.usage if isinstance(turn.usage, dict) else {}
            tokens = {key: usage.get(key) for key in ("prompt_tokens", "completion_tokens")}
            result["usage"] = {"requests": 1, "tokens": (
                tokens if all(type(value) is int and value >= 0 for value in tokens.values())
                else None
            )}

            try:
                if turn.tool_calls or turn.finish_reason != "stop" or len(turn.text) > 6_000:
                    raise ContractError("子响应包含工具调用、未正常结束或正文过长")
                review = JsonObject(turn.text).as_dict()
                if (
                    review.keys() != {"summary", "findings", "unresolved"}
                    or not isinstance(review["summary"], str)
                    or not review["summary"].strip()
                    or any(
                        not isinstance(review[key], list)
                        or any(not isinstance(item, str) or not item.strip() for item in review[key])
                        for key in ("findings", "unresolved")
                    )
                ):
                    raise ContractError("子响应字段不符合约定")
            except ContractError:
                result["summary"] = "子 Agent 返回无效复核结果，请查看对应子转录。"
            else:
                result.update(review, status="succeeded")

        # 执行器在有执行权的事务中保存本结果，然后才进入 PostToolUse 与父轮。
        # 取消、转录 I/O 和存储异常向上抛，缺少确认时沿现有规则进入待核对。
        return ToolResult(json.dumps(result, ensure_ascii=False), result["status"] != "succeeded")
