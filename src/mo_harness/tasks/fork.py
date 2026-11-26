"""从后台父会话的已完成历史构造并核对单条 review 的取证快照。"""

from __future__ import annotations

import json
from pathlib import Path

from mo_harness.core.messages import Message
from mo_harness.storage.execution_store import ExecutionStore, ExecutionStoreError
from mo_harness.storage.jsonl_io import _locked
from mo_harness.storage.transcript import compacted_view, is_projected_event, iter_message_records
from mo_harness.tasks.models import JsonObject, SessionRecord, ToolInvocation


def _completed_prefix(parent: SessionRecord, assistant_uuid: str, tool_use_id: str, call_index: int):
    # 父模型已经写入本次委派。沿原会话 UUID 链读取，到该消息立即停止。
    records = []
    boundaries = set()
    previous = None
    seen = set()
    for entry, message in iter_message_records(Path(parent.transcript_path)):
        ref = entry.get("uuid")
        if (entry.get("sessionId") != parent.session_id or not isinstance(ref, str)
                or not ref or ref in seen or entry.get("parentUuid") != previous):
            raise ExecutionStoreError("Fork 来源会话或消息链不一致")
        if ref == assistant_uuid:
            calls = message.tool_uses()
            # 同批两条委派共用排他上界，按各自的调用位置及 ID 核验。
            if (message.role != "assistant" or not 1 <= len(calls) <= 2
                    or not 0 <= call_index < len(calls) or any(c.get("name") != "Task" for c in calls)
                    or calls[call_index].get("id") != tool_use_id):
                raise ExecutionStoreError("Fork 历史边界与本次 Task 不匹配")
            return records, previous
        seen.add(ref)
        previous = ref
        if entry.get("isCompactSummary"):
            # 摘要重设父历史起点；其中可能混合不同来源，不导出摘要原文。
            records = compacted_view(records, entry, (ref, Message("user", "", is_meta=True)), boundaries)
        else:
            records.append((ref, message))
    raise ExecutionStoreError("父转录缺少本次 Fork 的委派消息")


def capture_review_fork(
    execution: ExecutionStore, parent: SessionRecord, running: ToolInvocation,
) -> JsonObject:
    # 边界由原工具调用定位，共享范围取自用户提交事实。委派参数不能覆盖两者。
    with execution.database.read() as connection:
        link = connection.execute(
            "SELECT assistant_uuid, tool_use_id, call_index FROM tool_message_links "
            "WHERE invocation_id = ? AND session_id = ?",
            (running.invocation_id, parent.session_id),
        ).fetchone()
        submitted = connection.execute(
            "SELECT payload_json FROM task_events WHERE task_id = "
            "(SELECT root_task_id FROM tasks WHERE task_id = ?) AND seq = 1 "
            "AND event_type = 'task_submitted'", (running.task_id,),
        ).fetchone()
    if link is None or submitted is None:
        raise ExecutionStoreError("Fork 缺少委派绑定或根任务提交事实")
    sources = set(JsonObject(submitted["payload_json"]).as_dict().get("review_sources", []))
    records, last_ref = _completed_prefix(parent, link["assistant_uuid"], link["tool_use_id"], link["call_index"])

    evidence = []
    for index, (ref, message) in enumerate(records):
        calls = message.tool_uses() if message.role == "assistant" else []
        if calls:
            # 只有父转录中紧邻且完整配对的工具组才属于已完成历史。
            if index + 1 >= len(records):
                continue
            reply_ref, reply = records[index + 1]
            ids = [call.get("id") for call in calls]
            answered = [b.get("tool_use_id") for b in reply.blocks() if b.get("type") == "tool_result"]
            if (reply.role != "user" or any(not isinstance(i, str) or not i for i in ids)
                    or len(set(ids)) != len(ids) or answered != ids):
                continue
            for call in calls:
                invoked = execution.get_message_invocation(parent.session_id, ref, call["id"])
                if invoked is None or invoked.tool_name != call.get("name") or not invoked.result_ref:
                    continue
                post = execution.get_posttool_run(invoked.invocation_id)
                if post is None:
                    continue
                completed = post.as_dict()
                if not completed["completed_at"] or completed["result_ref"] != invoked.result_ref:
                    continue
                # 从持久结果取得错误位和正文，排除 Hook 附加反馈或恢复说明。
                saved = execution.get_tool_result(invoked.invocation_id)
                if saved is None:
                    continue
                item = {
                    "assistant_ref": ref, "message_ref": reply_ref, "tool_use_id": call["id"],
                    "tool": invoked.tool_name, "status": invoked.status.value,
                    "result_ref": invoked.result_ref,
                }
                if invoked.tool_name == "Read" and not saved.is_error and invoked.final_input:
                    path = invoked.final_input.as_dict().get("file_path")
                    if isinstance(path, str) and f"Read:{path}" in sources:
                        item["content"] = saved.content
                evidence.append(item)

        # 对话授权只涵盖可见文本块；tool_result、thinking、元消息均不作为对话原文。
        if ("dialogue" in sources and not message.is_meta
                and message.extra.get("stop_reason") not in {"cancelled", "interrupted"} and message.text()):
            evidence.append({"message_ref": ref, "role": message.role, "text": message.text()})

    return JsonObject(json.dumps({
        "source_session_id": parent.session_id, "source_message_ref": last_ref,
        "before_assistant_uuid": link["assistant_uuid"], "parent_task_id": running.task_id,
        "invocation_id": running.invocation_id, "parent_status_at_capture": "running",
        "evidence": evidence,
    }, ensure_ascii=False))


def load_review_fork(path: Path, child_id: str, parent_id: str, call: ToolInvocation, identity: dict):
    # 投影可以先于领取写入。只提取唯一的种子消息，审计内容不会进入子请求。
    entry = None
    with _locked(path, 5.0), path.open(encoding="utf-8") as handle:
        for raw in handle:
            if not raw.strip():
                continue
            record = json.loads(raw)
            if is_projected_event(record, child_id):
                continue
            if entry is not None or not isinstance(record, dict):
                raise ExecutionStoreError("Fork 子转录含额外记录")
            entry = record
    if entry is None:
        raise ExecutionStoreError("Fork 子转录缺少取证快照")
    packet = JsonObject(entry["message"]["content"])
    source = packet.as_dict()
    ref = entry["uuid"]
    if (entry.get("type") != "user" or entry["message"].get("role") != "user"
            or entry.get("sessionId") != child_id or entry.get("parentUuid") is not None
            or not isinstance(ref, str) or not ref or packet.sha256 != identity["fork_sha256"]
            or source["source_session_id"] != parent_id or source["parent_task_id"] != call.task_id
            or source["invocation_id"] != call.invocation_id
            or source["source_message_ref"] != identity["source_message_ref"]
            or source["before_assistant_uuid"] != identity["before_assistant_uuid"]):
        raise ExecutionStoreError("Fork 快照与已登记的来源或摘要不一致")
    # 保留子转录自己的消息链。历史块作为引用资料，不会被当作可执行工具调用。
    return Message("user", packet.text), ref
