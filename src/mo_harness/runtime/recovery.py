"""受管理会话的只读事实核对；不重新执行工具、Hook 或旧授权。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from mo_harness.core.messages import Message, tool_result_block
from mo_harness.security.hooks import HookOutcome
from mo_harness.storage.execution_store import (
    ExecutionConflict, ExecutionStore, ExecutionStoreError, _invocation_from_row, tool_result_from_row,
)
from mo_harness.storage.jsonl_io import _locked
from mo_harness.storage.task_store import TaskStore
from mo_harness.storage.transcript import compacted_view, iter_message_records
from mo_harness.tasks.models import InvocationStatus, JsonObject, RecoveryCapability


_RECOVERY_HINTS = {
    RecoveryCapability.REREAD: "可在重新授权后发起一次新的读取，当前内容不能证明原读取结果",
    RecoveryCapability.FILE_CHECKPOINT: "核对本次调用的文件快照、写入哈希及当前文件",
    RecoveryCapability.CHILD_RESULT: "核对原委派的子任务和已登记结果，不能重复委派",
    RecoveryCapability.EXTERNAL_IDEMPOTENT: "仅使用已登记的幂等键和原逻辑操作核对外部结果",
    RecoveryCapability.MANUAL_REVIEW: "缺少可自动核对的能力，须人工确认原操作",
}

class RecoveryRequired(ExecutionStoreError):
    """保留可观察历史及核对依据，在构造 Session 时阻止继续执行。"""

    def __init__(self, messages: list[Message], issues: list[str]) -> None:
        self.messages = messages
        self.issues = tuple(issues)
        super().__init__("恢复需要人工核对：\n" + "\n".join(issues))


def recover_history(
    path: Path,
    *,
    execution: ExecutionStore,
    session_id: str,
    requested_cwd: Path,
    resume_review_id: str | None = None,
    resume_review_ids: tuple[str, ...] = (),
    resume_immediate: list[dict] | None = None,
    cwd: Path,
) -> tuple[list[Message], str | None, Message | None]:
    """返回模型历史、原末尾消息 UUID 和可追加的尾部配对消息。

    调用方须先确认旧执行者已停止；本函数不取得 Worker 执行权，
    不修改任务状态，也不在无法核对时补造成功、拒绝或真实工具结果。
    """
    session = TaskStore(execution.database).get_session(session_id)
    if session is None:
        raise ExecutionStoreError("原持久会话不存在")
    # 原 Session ID 由调用方明确提供；目录及转录须与持久登记一致。
    if (
        not all(Path(value).is_absolute() for value in (
            session.requested_cwd, session.cwd, session.transcript_path,
        ))
        or Path(session.requested_cwd).absolute() != requested_cwd
        or Path(session.cwd).resolve() != cwd
        or Path(session.transcript_path).resolve() != path.resolve()
    ):
        raise ExecutionConflict("恢复目录或转录不属于原持久会话")

    # 本入口将继续原转录；拒绝直接向未结束的行追加，避免损坏下一条记录。
    # 尾部抢救不在 P0 内，发现不完整行时保持原文件不变并停止。
    # 与并发追加 system 事件的投递器共用锁，不将正在写的一行误认成故障残片。
    with _locked(path, 5.0):
        with path.open("rb") as handle:
            handle.seek(0, 2)
            if handle.tell():
                handle.seek(-1, 2)
                if handle.read(1) != b"\n":
                    raise ExecutionStoreError("原转录尾行未结束，须先核对，不能直接续写")
        records = list(iter_message_records(path))
    # 文件已经读完。消息绑定、执行结果和后置事实在同一短读视图内核对。
    with execution.database.read() as connection:
        return _recover_records(connection, session_id, records, resume_review_id, resume_review_ids, resume_immediate)


def _recover_records(
    connection: sqlite3.Connection, session_id: str,
    records: list[tuple[dict, Message]], resume_review_id: str | None,
    resume_review_ids: tuple[str, ...],
    resume_immediate: list[dict] | None,
) -> tuple[list[Message], str | None, Message | None]:
    rows = connection.execute(
        "SELECT i.*, m.session_id, m.assistant_uuid, m.tool_use_id, m.call_index "
        "FROM tool_invocations AS i JOIN tasks AS t ON t.task_id = i.task_id "
        "LEFT JOIN tool_message_links AS m ON m.invocation_id = i.invocation_id "
        "WHERE t.session_id = ?",
        (session_id,),
    ).fetchall()

    if any(row["session_id"] != session_id for row in rows):
        raise ExecutionConflict("原会话存在缺少消息关联或跨会话绑定的调用，须先核对")
    links = {(row["assistant_uuid"], row["tool_use_id"]): row for row in rows}
    # 结果按调用记载的引用取得，绑定错误和丢失正文仍交给统一的结果校验。
    saved_results = {row["result_ref"]: row for row in connection.execute(
        "SELECT r.* FROM tool_results r JOIN tool_invocations i ON i.result_ref = r.result_ref "
        "JOIN tasks t ON t.task_id = i.task_id WHERE t.session_id = ?", (session_id,),
    )}
    post_runs = {row["invocation_id"]: row for row in connection.execute(
        "SELECT p.* FROM posttool_runs p JOIN tool_invocations i USING(invocation_id) "
        "JOIN tasks t ON t.task_id = i.task_id WHERE t.session_id = ?", (session_id,),
    )}
    rejections_by_task = {}
    seen: set[tuple[str, str]] = set()
    uuids: set[str] = set()
    messages: list[Message] = []
    boundaries = set()
    # 已有工具配对消息也不能掩盖尚未确认的文件写入或显式回退。
    pending_files = connection.execute(
        "SELECT f.invocation_id, f.state FROM file_checkpoints AS f "
        "JOIN tool_invocations AS i ON i.invocation_id = f.invocation_id "
        "JOIN tasks AS t ON t.task_id = i.task_id "
        "WHERE t.session_id = ? AND f.state IN ('prepared', 'restoring')",
        (session_id,),
    )
    issues: list[str] = [
        f"{row['invocation_id']}：文件操作 {row['state']}，须先核对，恢复未重做"
        for row in pending_files
    ]
    pending = set(resume_review_ids) if resume_review_ids else ({resume_review_id} if resume_review_id else set())
    held = set()
    last_uuid: str | None = None
    tail_result: Message | None = None

    for position, (entry, message) in enumerate(records):
        message_uuid = entry.get("uuid")
        if (
            entry.get("sessionId") != session_id
            or not isinstance(message_uuid, str)
            or not message_uuid.strip()
            or message_uuid in uuids
        ):
            raise ExecutionConflict("原转录的会话或消息身份缺失、重复或不匹配")
        uuids.add(message_uuid)
        last_uuid = message_uuid
        if entry.get("isCompactSummary"):
            # 摘要只裁剪模型视图；此前发现的未知操作仍阻止继续。
            messages = compacted_view(messages, entry, message, boundaries)
            continue
        messages.append(message)
        calls = message.tool_uses() if message.role == "assistant" else []
        if not calls:
            continue
        ids = [call.get("id") for call in calls]
        if any(not isinstance(value, str) or not value.strip() for value in ids):
            raise ExecutionConflict("原工具调用缺少模型调用 ID")
        if len(set(ids)) != len(ids):
            raise ExecutionConflict("原助手消息含重复模型调用 ID")

        following = records[position + 1][1] if position + 1 < len(records) else None
        following_blocks = (
            following.blocks() if following and following.role == "user" else []
        )
        old_results = [
            block for block in following_blocks if block.get("type") == "tool_result"
        ]
        old_ids = [block.get("tool_use_id") for block in old_results]
        if len(set(old_ids)) != len(old_ids) or any(
            value not in ids for value in old_ids
        ):
            raise ExecutionConflict("原结果消息存在重复或不匹配的调用 ID")
        answered = dict(zip(old_ids, old_results))
        results = []

        for call_index, call in enumerate(calls):
            key = (message_uuid, call["id"])
            link = links.get(key)
            if link is None:
                # 兼容同一转录中已有配对的普通调用；无记录不证明可以重跑。
                if call["id"] in answered:
                    results.append(answered[call["id"]])
                    continue
                issues.append(f"{message_uuid}/{call['id']}：缺少调用记录及确认结果")
                results.append(
                    tool_result_block(
                        call["id"],
                        "没有关联的持久调用结果；恢复未重新执行此操作。",
                        True,
                    )
                )
                continue

            seen.add(key)
            # 构造调用契约时已校验最终输入与持久哈希；原始参数仍须与转录比较。
            invocation = _invocation_from_row(link)
            proposed = JsonObject(link["proposed_input_json"])
            if (
                link["call_index"] != call_index
                or invocation.tool_name != call.get("name")
                or proposed
                != JsonObject(json.dumps(call.get("input"), ensure_ascii=False))
            ):
                raise ExecutionConflict("原模型调用与持久调用的位置、工具或输入不一致")
            label = invocation.invocation_id
            saved = None if invocation.result_ref is None else tool_result_from_row(
                invocation, saved_results.get(invocation.result_ref),
            )
            if invocation.status == InvocationStatus.DENIED:
                if saved is not None:
                    raise ExecutionConflict("拒绝调用不应存在真实工具结果")
                # denied 没有真实 ToolResult；从同事务保存的拒绝事件恢复原文。
                if invocation.task_id not in rejections_by_task:
                    rejections_by_task[invocation.task_id] = _rejections_by_call(
                        connection, invocation.task_id,
                    )
                rejected = rejections_by_task[invocation.task_id].get(label, [])
                if (
                    len(rejected) != 1
                    or rejected[0].get("invocation_version") != invocation.version
                    or rejected[0].get("input_hash") != invocation.input_hash
                    or not isinstance(rejected[0].get("reason"), str)
                    or not rejected[0]["reason"].strip()
                ):
                    raise ExecutionStoreError("拒绝调用缺少匹配的拒绝原因事实")
                results.append(
                    tool_result_block(
                        call["id"],
                        rejected[0]["reason"],
                        True,
                    )
                )
                continue
            if saved is None:
                if invocation.status == InvocationStatus.CANCELLED and invocation.tool_name == "Task":
                    # 子执行可能尚未领取，也可能已让槽等待叶子；只还原实际取消依据。
                    stopped = connection.execute(
                        "SELECT event_type FROM task_events WHERE task_id = ? AND attempt_id = ? "
                        "AND event_type IN ('tool_cancelled_before_child_claim', 'tool_cancelled_while_child_waiting') "
                        "AND json_extract(payload_json, '$.invocation_id') = ?",
                        (invocation.task_id, invocation.attempt_id, label),
                    ).fetchone()
                    if stopped:
                        note = ("委派已取消，子执行尚未领取。" if stopped[0] == "tool_cancelled_before_child_claim"
                                else "委派已取消，子执行在等待下级结果时终止。")
                        results.append(tool_result_block(call["id"], note, True))
                        continue
                if invocation.status in (
                    InvocationStatus.SUCCEEDED,
                    InvocationStatus.FAILED,
                ):
                    raise ExecutionStoreError("已完成调用缺少真实结果")
                issues.append(
                    f"{label}：状态 {invocation.status.value}，尚无确认工具结果；"
                    f"{_RECOVERY_HINTS[invocation.recovery_capability]}"
                )
                results.append(
                    tool_result_block(
                        call["id"],
                        f"调用尚待核对，恢复未执行工具或 Hook。调用记录：{label}",
                        True,
                    )
                )
                continue

            # 工具正文和错误标记由已核验的结果表恢复；后置反馈单独核对。
            content = saved.content
            post = post_runs.get(label)
            if post is not None and (
                post["invocation_version"] != invocation.version
                or post["input_hash"] != invocation.input_hash
                or post["result_ref"] != invocation.result_ref
            ):
                raise ExecutionConflict("后置记录与已确认工具结果不一致")
            if label in pending:
                # 只接回本次交接的末尾复核组；已开始的后置 Hook 仍须核对。
                if (position != len(records) - 1 or len(calls) > 2
                        or invocation.tool_name != "Task" or post is not None):
                    raise ExecutionConflict("委派已偏离可首次接回的位置")
                held.add(label)
                continue
            if post is None and invocation.tool_name == "Task":
                # 结果已保存后在两次领取之间取消：仅凭原结果引用确认 Hook 尚未启动。
                stopped = connection.execute(
                    "SELECT 1 FROM task_events WHERE task_id = ? AND attempt_id = ? "
                    "AND event_type = 'background_cancel_completed' "
                    "AND EXISTS (SELECT 1 FROM json_each(COALESCE(json_extract(payload_json, '$.results'), "
                    "json_array(json(payload_json)))) WHERE json_extract(value, '$.result_ref') = ? "
                    "AND json_extract(value, '$.invocation_id') = ?)",
                    (invocation.task_id, invocation.attempt_id, invocation.result_ref, label),
                ).fetchone()
                if stopped:
                    results.append(tool_result_block(call["id"], content, saved.is_error))
                    continue
            if post is None or post["outcome_json"] is None:
                state = "尚未登记" if post is None else "已登记但尚无确认返回"
                issues.append(f"{label}：工具结果已确认，后置 Hook {state}")
                content += f"\n\n后置 Hook {state}；恢复未重新运行工具或 Hook。"
            else:
                # 只解码已保存的聚合返回；不调用 HookEngine，也不重放 UI 事件。
                if post["completed_at"] is None:
                    raise ExecutionStoreError("后置返回缺少完成事实")
                outcome = HookOutcome(**JsonObject(post["outcome_json"]).as_dict())
                feedback = (
                    [outcome.reason] if outcome.blocked else []
                ) + outcome.context
                if feedback:
                    joined = "\n\n".join(value for value in feedback if value)
                    content += (
                        "\n\n<system-reminder>\nPostToolUse Hook 反馈：\n"
                        f"{joined}\n</system-reminder>"
                    )
            results.append(tool_result_block(call["id"], content, saved.is_error))

        if held:
            if results != (resume_immediate or []):
                raise ExecutionConflict("委派批次中已拒绝的调用与原始持久事实不符")
            continue  # 此末尾配对由 resume_review 在后置 Hook 返回后写入。
        if following and following.role == "user":
            # 权威结果按模型调用顺序配对，保留其余文本及元消息字段。
            following.content = results + [
                block
                for block in following_blocks
                if block.get("type") != "tool_result"
            ]
        else:
            paired = Message("user", results, is_meta=True)
            messages.append(paired)
            if position == len(records) - 1:
                tail_result = paired
        # 只允许在原转录尾部补写；历史中间的缺失不能靠末尾追加假装修复。
        if len(old_results) != len(calls) and position != len(records) - 1:
            issues.append(f"{message_uuid}：历史中间的工具结果配对不完整，须先核对转录")

    for key in links.keys() - seen:
        issues.append(f"{links[key]['invocation_id']}：原助手消息或工具调用已缺失")
    if pending != held:
        issues.append("没有找到与交接匹配的末尾工具调用")
    if issues:
        # 已确认正文仍在异常的 messages 中可查；没有 Session、Hook 或模型启动。
        raise RecoveryRequired(messages, issues)
    return messages, last_uuid, tail_result


def _rejections_by_call(connection: sqlite3.Connection, task_id: str) -> dict[str, list[dict]]:
    # 同一次恢复按任务只解码一次拒绝事实。保留同一调用的所有行，重复也要报错。
    grouped = {}
    for row in connection.execute(
        "SELECT payload_json FROM task_events WHERE task_id = ? AND event_type = 'tool_rejected'",
        (task_id,),
    ):
        item = JsonObject(row["payload_json"]).as_dict()
        invocation_id = item.get("invocation_id")
        if isinstance(invocation_id, str):
            grouped.setdefault(invocation_id, []).append(item)
    return grouped
