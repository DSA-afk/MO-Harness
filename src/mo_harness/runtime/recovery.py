"""受管理会话的只读事实核对；不重新执行工具、Hook 或旧授权。"""

from __future__ import annotations

import json
from pathlib import Path

from mo_harness.core.messages import Message, tool_result_block
from mo_harness.security.hooks import HookOutcome
from mo_harness.storage.execution_store import (
    ExecutionConflict, ExecutionStore, ExecutionStoreError,
)
from mo_harness.storage.task_store import TaskStore
from mo_harness.storage.transcript import iter_message_records
from mo_harness.tasks.models import InvocationStatus, JsonObject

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
    with path.open("rb") as handle:
        handle.seek(0, 2)
        if handle.tell():
            handle.seek(-1, 2)
            if handle.read(1) != b"\n":
                raise ExecutionStoreError("原转录尾行未结束，须先核对，不能直接续写")

    records = list(iter_message_records(path))
    with execution.database.read() as connection:
        rows = connection.execute(
            "SELECT i.invocation_id, m.session_id, m.assistant_uuid, m.tool_use_id, m.call_index "
            "FROM tool_invocations AS i JOIN tasks AS t ON t.task_id = i.task_id "
            "LEFT JOIN tool_message_links AS m ON m.invocation_id = i.invocation_id "
            "WHERE t.session_id = ?",
            (session_id,),
        ).fetchall()

    if any(row["session_id"] != session_id for row in rows):
        raise ExecutionConflict("原会话存在缺少消息关联或跨会话绑定的调用，须先核对")
    links = {(row["assistant_uuid"], row["tool_use_id"]): row for row in rows}
    seen: set[tuple[str, str]] = set()
    uuids: set[str] = set()
    messages: list[Message] = []
    # 已有工具配对消息也不能掩盖尚未确认的文件写入或显式回退。
    with execution.database.read() as connection:
        pending_files = connection.execute(
            "SELECT f.invocation_id, f.state FROM file_checkpoints AS f "
            "JOIN tool_invocations AS i ON i.invocation_id = f.invocation_id "
            "JOIN tasks AS t ON t.task_id = i.task_id "
            "WHERE t.session_id = ? AND f.state IN ('prepared', 'restoring')",
            (session_id,),
        ).fetchall()
    issues: list[str] = [
        f"{row['invocation_id']}：文件操作 {row['state']}，须先核对，恢复未重做"
        for row in pending_files
    ]
    last_uuid: str | None = None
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
            messages = []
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
            invocation = execution.get_message_invocation(session_id, *key)
            proposed = execution.get_proposed_input(link["invocation_id"])
            if (
                invocation is None
                or invocation.invocation_id != link["invocation_id"]
                or link["call_index"] != call_index
                or invocation.tool_name != call.get("name")
                or proposed
                != JsonObject(json.dumps(call.get("input"), ensure_ascii=False))
                or (
                    invocation.final_input is not None
                    and invocation.final_input.sha256 != invocation.input_hash
                )
            ):
                raise ExecutionConflict("原模型调用与持久调用的位置、工具或输入不一致")
            label = invocation.invocation_id
            saved = execution.get_tool_result(label)
            if invocation.status == InvocationStatus.DENIED:
                if saved is not None:
                    raise ExecutionConflict("拒绝调用不应存在真实工具结果")
                # denied 没有真实 ToolResult；从同事务保存的拒绝事件恢复原文。
                with execution.database.read() as connection:
                    rejected_rows = connection.execute(
                        "SELECT payload_json FROM task_events "
                        "WHERE task_id = ? AND event_type = 'tool_rejected'",
                        (invocation.task_id,),
                    ).fetchall()
                rejected = [
                    JsonObject(row["payload_json"]).as_dict() for row in rejected_rows
                ]
                rejected = [
                    item for item in rejected if item.get("invocation_id") == label
                ]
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
                if invocation.status in (
                    InvocationStatus.SUCCEEDED,
                    InvocationStatus.FAILED,
                ):
                    raise ExecutionStoreError("已完成调用缺少真实结果")
                issues.append(
                    f"{label}：状态 {invocation.status.value}，尚无确认工具结果"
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
            post_record = execution.get_posttool_run(label)
            post = None if post_record is None else post_record.as_dict()
            if post is not None and (
                post["invocation_version"] != invocation.version
                or post["input_hash"] != invocation.input_hash
                or post["result_ref"] != invocation.result_ref
            ):
                raise ExecutionConflict("后置记录与已确认工具结果不一致")
            if post is None or post["outcome"] is None:
                state = "尚未登记" if post is None else "已登记但尚无确认返回"
                issues.append(f"{label}：工具结果已确认，后置 Hook {state}")
                content += f"\n\n后置 Hook {state}；恢复未重新运行工具或 Hook。"
            else:
                # 只解码已保存的聚合返回；不调用 HookEngine，也不重放 UI 事件。
                if post["completed_at"] is None:
                    raise ExecutionStoreError("后置返回缺少完成事实")
                outcome = HookOutcome(**post["outcome"])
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
    if issues:
        # 已确认正文仍在异常的 messages 中可查；没有 Session、Hook 或模型启动。
        raise RecoveryRequired(messages, issues)
    return messages, last_uuid, tail_result