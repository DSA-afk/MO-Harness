"""从同一任务库快照生成执行诊断；不执行工具，也不推断任务质量。"""

import math
import re
from collections import Counter, defaultdict
from datetime import datetime


_TERMINAL_EVENTS = {
    "background_turn_finished", "background_execution_stopped", "background_paused_at_boundary",
    "background_paused_before_claim", "background_cancel_completed", "background_needs_review",
    "background_supervisor_recovery_required", "background_review_closed", "task_succeeded",
}
_KNOWN_END_EVENTS = {
    "background_turn_finished", "background_execution_stopped", "background_paused_at_boundary",
    "background_paused_before_claim", "background_cancel_completed", "task_succeeded",
}
_TERMINAL_LABELS = {
    "completed": "正常交卷", "paused": "手动暂停", "cancelled": "执行已取消", "timeout": "任务执行超时",
    "needs_review": "结果需人工核对", "review_closed": "已人工结束待核对任务",
    "request_limit": "模型请求次数达到上限", "budget_rejected": "模型请求或 Token 预算不足",
    "transport_error": "模型连接或传输失败", "http_error": "模型服务返回 HTTP 错误",
    "request_timeout": "模型请求超时", "context_limit": "请求超出模型上下文上限",
    "output_limit": "模型输出达到长度上限", "circuit_open": "模型请求被熔断保护拦截",
    "reservation_rejected": "模型请求的预算预留被拒绝",
    "incomplete_stream": "模型响应流提前中断", "failed": "执行失败，具体原因未知",
}

_STAGE_PAIRS = {
    "task_submitted": ("queue", "wait", "start"),
    "managed_child_queued": ("queue", "wait", "start"),
    "background_child_ready": ("queue", "wait", "start"),
    "background_resume_queued": ("queue", "wait", "start"),
    "background_worker_claimed": ("queue", "wait", "end"),
    "background_continued": ("queue", "wait", "end"),
    "background_review_resumed": ("queue", "wait", "end"),
    "managed_child_started": ("queue", "wait", "end"),
    "background_waiting_children": ("child_wait", "handoff", "start"),
    "background_child_recovery_required": ("child_wait", "handoff", "end"),
}
_TOOL_STAGES = {"tool_running": "start", "tool_result_saved": "end"}
_APPROVAL_STAGES = {
    "tool_approval_requested": "start", "tool_approval_completed": "end", "tool_approval_invalidated": "end",
}
_HOOK_STAGES = {"background_hook_started": "start", "background_hook_returned": "end"}
_OBSERVED_STAGES = {
    "mcp_discover": ("mcp", "discover"), "mcp_close": ("mcp", "close"),
    "worker_cleanup": ("cleanup", "session"), "context": ("context", "prepare"),
    "compaction": ("compaction", "summary"),
}
_STAGES = ("queue", "context", "compaction", "model", "tool", "approval", "hook", "mcp", "child_wait", "cleanup")


def elapsed_seconds(start, end):
    """由有时区的持久时间计算非负区间；缺失和时钟倒退留为未知。"""
    if not isinstance(start, str) or not isinstance(end, str):
        return None
    try:
        before, after = datetime.fromisoformat(start), datetime.fromisoformat(end)
    except ValueError:
        return None
    if before.tzinfo is None or after.tzinfo is None or after < before:
        return None
    return (after - before).total_seconds()


def _nonnegative_duration(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else None


def _cancel_timing(events, root_id, state):
    # 取消请求归根任务；并行子 Worker 可能最先观察到同一根任务的取消。
    requested = next((row for row in events if row["task_id"] == root_id
                      and row["event_type"] == "background_cancel_requested"), None)
    if requested is None:
        return {"status": "unknown" if state == "cancelled" else "not_requested"}
    begin = requested.get("occurred_at")
    stopped = next((row for row in reversed(events) if state == "cancelled" and row["task_id"] == root_id
                    and row["event_type"] in {"background_execution_stopped", "background_cancel_completed"}
                    and row["seq"] > requested["seq"]), None)
    end = stopped.get("occurred_at") if stopped else None
    candidates = [row for row in events if row["event_type"] == "background_cancel_observed"
                  and elapsed_seconds(begin, row.get("occurred_at")) is not None
                  and (not stopped or elapsed_seconds(row.get("occurred_at"), end) is not None)]
    observed = min(candidates, key=lambda row: _timestamp(row["occurred_at"]), default=None)
    noticed = observed.get("occurred_at") if observed else None
    return {
        "status": "completed" if stopped else "observed" if observed else "requested",
        "requested_at": begin, "observed_at": noticed, "stopped_at": end,
        "request_to_observed_seconds": elapsed_seconds(begin, noticed),
        "observed_to_stopped_seconds": elapsed_seconds(noticed, end),
        "request_to_stopped_seconds": elapsed_seconds(begin, end),
        "evidence_event_ids": [row["event_id"] for row in (requested, observed, stopped) if row],
    }


def _stage_spans(events, tools):
    names = {row["invocation_id"]: row["tool_name"] for row in tools}
    grouped, pending, intervals = defaultdict(list), {}, []
    handed_off = {child for row in events if row["event_type"] == "background_waiting_children"
                  for child in row["payload"].get("child_task_ids", [row["payload"].get("child_task_id")])}
    inline_children = {row["payload"].get("invocation_id") for row in events
                       if row["event_type"] == "managed_agent_started"
                       and row["payload"].get("child_task_id") not in handed_off}

    def add(kind, phase, start, end):
        # 保留不完整观测及事件引用；有效区间才参与聚合。
        stamp = start or end
        before = start.get("occurred_at") if start else None
        after = end.get("occurred_at") if end else None
        seconds = elapsed_seconds(before, after)
        payload = end["payload"] if end else {}
        active = payload.get("duration_seconds", payload.get("execution_seconds"))
        intervals.append({
            "kind": kind, "phase": phase, "task_id": stamp["task_id"],
            "execution_attempt_id": stamp["attempt_id"], "started_at": before, "ended_at": after,
            "seconds": seconds, "status": "complete" if seconds is not None else "incomplete",
            # 单调钟原值用于查看阶段本身，不用于拼接跨进程墙钟覆盖。
            "activity_seconds": active if _nonnegative_duration(active) else None,
            "evidence_event_ids": [row["event_id"] for row in (start, end) if row],
        })

    def transition(kind, phase, direction, event):
        # 排队在领取时才有新的执行 ID；等待子任务以父任务的状态迁移界定。
        key = (event["task_id"], kind)
        earlier = pending.pop(key, None)
        if direction == "start":
            if earlier:
                add(kind, phase, earlier, None)
            pending[key] = event
        elif earlier:
            add(kind, phase, earlier, event)

    for event in events:
        event_type, data = event["event_type"], event["payload"]
        scope = (event["task_id"], event["attempt_id"])
        if event_type == "background_child_ready":
            transition("child_wait", "handoff", "end", event)
        if event_type in {"background_cancel_completed", "managed_child_cancelled_before_claim", "background_paused_before_claim"}:
            transition("queue", "wait", "end", event)
            transition("child_wait", "handoff", "end", event)
        if event_type in _STAGE_PAIRS:
            transition(*_STAGE_PAIRS[event_type], event)
        elif event_type == "background_model_request" and data.get("phase") in {"started", "finished"}:
            phase = "summary_request" if data.get("kind") == "summary" else "request"
            key = ("model", phase, *scope, data.get("attempt_id"))
            grouped[key].append(("start" if data["phase"] == "started" else "end", event))
        elif event_type in _TOOL_STAGES and data.get("invocation_id") in names:
            invocation = data["invocation_id"]
            name = names[invocation]
            kind = "mcp" if name.startswith("mcp__") else "tool"
            grouped[(kind, "call", *scope, invocation)].append((_TOOL_STAGES[event_type], event))
            if event_type == "tool_result_saved" and invocation in inline_children:
                grouped[("child_wait", "inline", *scope, invocation)].append(("end", event))
        elif event_type == "managed_agent_started" and data.get("invocation_id") in inline_children:
            grouped[("child_wait", "inline", *scope, data["invocation_id"])].append(("start", event))
        elif event_type in _APPROVAL_STAGES and data.get("approval_id"):
            grouped[("approval", "wait", *scope, data["approval_id"])].append((_APPROVAL_STAGES[event_type], event))
        elif event_type in _HOOK_STAGES and data.get("event"):
            grouped[("hook", data["event"], *scope, data.get("observation_id"))].append((_HOOK_STAGES[event_type], event))
        elif event_type in {"background_stage_started", "background_stage_finished"} and data.get("stage") in _OBSERVED_STAGES:
            if data.get("observation_id"):
                kind, phase = _OBSERVED_STAGES[data["stage"]]
                grouped[(kind, phase, *scope, data["observation_id"])].append((
                    "start" if event_type == "background_stage_started" else "end", event,
                ))

    for (_, kind), earlier in pending.items():
        add(kind, "wait" if kind == "queue" else "handoff", earlier, None)
    for (kind, phase, *_), tagged in grouped.items():
        # 旧 Hook 不带调用 ID，只能配对明确交替的序列。重叠时保留证据但不猜对应关系。
        if any(direction != ("start" if index % 2 == 0 else "end")
               for index, (direction, _) in enumerate(tagged)):
            for direction, event in tagged:
                add(kind, phase, event if direction == "start" else None, event if direction == "end" else None)
            continue
        for offset in range(0, len(tagged), 2):
            add(kind, phase, tagged[offset][1], tagged[offset + 1][1] if offset + 1 < len(tagged) else None)
    return intervals


def _interval_coverage(intervals):
    # 同类或跨类的并行区间只占一份墙钟，另记录同时发生的已知覆盖。
    edges = [(time, delta) for begin, end in intervals for time, delta in ((begin, 1), (end, -1))]
    depth, covered, overlap, previous = 0, 0.0, 0.0, None
    for stamp, delta in sorted(edges):
        if depth > 0:
            seconds = (stamp - previous).total_seconds()
            covered += seconds
            if depth > 1:
                overlap += seconds
        depth += delta
        previous = stamp
    return covered, overlap


def _harness_timing(events, tools, root_id, state, timing):
    ordered = sorted({row["event_id"]: row for row in events}.values(), key=lambda row: (row["task_id"], row["seq"]))
    spans = _stage_spans(ordered, tools)
    by_stage, missing = defaultdict(list), Counter()
    begin, end = _timestamp(timing["claimed_at"]), _timestamp(timing["execution_finished_at"])
    known = []
    for span in spans:
        if span["seconds"] is None:
            missing[span["kind"]] += 1
            continue
        left, right = _timestamp(span["started_at"]), _timestamp(span["ended_at"])
        by_stage[span["kind"]].append((left, right))
        if begin is not None and end is not None and left < end and right > begin:
            known.append((max(left, begin), min(right, end)))
    wall = timing["execution_seconds"]
    covered, overlap = _interval_coverage(known) if wall is not None else (None, None)
    # 未覆盖部分可含 Harness 工作或缺失事件，不能直接归为框架开销。
    stages = {
        kind: {"seconds": _interval_coverage(by_stage[kind])[0] if by_stage[kind] else None,
               "complete": len(by_stage[kind]), "incomplete": missing[kind]}
        for kind in _STAGES
    }
    def order(span):
        stamp = _timestamp(span["started_at"] or span["ended_at"])
        return (stamp is None, stamp)

    spans.sort(key=order)
    return {
        "cancel": _cancel_timing(ordered, root_id, state), "stages": stages,
        "execution": {"window_seconds": wall, "covered_seconds": covered, "overlap_seconds": overlap,
                      "unclassified_seconds": max(0.0, wall - covered) if wall is not None else None},
        "spans": spans[-200:], "span_count": len(spans),
    }


def _link_attempt_budgets(attempts, observations, reserved, settled, position):
    # 在同一执行尝试内，预留事件必须只落入一个已知模型区间；重叠或缺事件时不猜配对。
    windows = defaultdict(list)
    unknown_windows = set()
    for row in attempts:
        scope = (row["task_id"], row["execution_attempt_id"])
        identity = (*scope, row["model_attempt_id"])
        start = observations.get((*identity, "started"))
        end = observations.get((*identity, "finished"))
        before = position(start[1]).get("seq") if start else None
        after = position(end[1]).get("seq") if end else math.inf
        if type(before) is int and (type(after) is int or after == math.inf) and before < after:
            windows[scope].append((row, before, after))
        else:
            unknown_windows.add(scope)

    matches = defaultdict(list)
    for key, (reservation, event_id) in reserved.items():
        seq = position(event_id).get("seq")
        if type(seq) is not int or key[:2] in unknown_windows:
            continue
        owners = [(row, end) for row, start, end in windows[key[:2]] if start < seq < end]
        if len(owners) != 1:
            continue
        row, end = owners[0]
        usage = settled.get(key)
        used_at = position(usage[1]).get("seq") if usage else None
        if usage and (type(used_at) is not int or not seq < used_at < end):
            continue
        budget = {"request_number": key[2], "reserved_tokens": reservation["reserved_tokens"],
                  "settled_tokens": usage[0]["tokens"] if usage else None,
                  "reservation_event_id": event_id, "settlement_event_id": usage[1] if usage else None}
        matches[(*key[:2], row["model_attempt_id"])].append(budget)

    linked = 0
    for row in attempts:
        entries = matches[(row["task_id"], row["execution_attempt_id"], row["model_attempt_id"])]
        if len(entries) == 1:
            row["request_budget"] = entries[0]
            linked += 1
    return linked


def _execution_metadata(task_id, state, events, attempts, blocked):
    # 根任务的提交、领取和终态事件定义试验边界。子任务事件只用于明细。
    root_events = [event for event in events if event["task_id"] == task_id]
    submitted = next((event for event in root_events if event["event_type"] == "task_submitted"), {})
    claimed = next((event for event in root_events if event["event_type"] == "background_worker_claimed"), {})
    terminal = next((event for event in reversed(root_events) if event["event_type"] in _TERMINAL_EVENTS), {})
    if state not in {"paused", "succeeded", "failed", "cancelled", "needs_review"}:
        terminal = {}
    submitted_at, claimed_at = submitted.get("occurred_at"), claimed.get("occurred_at")
    # 待人工核对事件只证明发现了不确定状态，不能用作实际执行终点。
    finished_at = terminal.get("occurred_at") if terminal.get("event_type") in _KNOWN_END_EVENTS else None
    timing = {
        "submitted_at": submitted_at, "claimed_at": claimed_at, "execution_finished_at": finished_at,
        "queue_seconds": elapsed_seconds(submitted_at, claimed_at),
        "execution_seconds": elapsed_seconds(claimed_at, finished_at),
    }
    if not terminal and state not in {"succeeded", "failed", "cancelled", "needs_review"}:
        return None, timing

    payload = terminal.get("payload", {})
    raw = payload.get("text")
    code = payload.get("reason_code")
    evidence = [terminal["event_id"]] if terminal else []
    if state in {"cancelled", "needs_review"}:
        code = state
    elif terminal.get("event_type") == "background_review_closed":
        code = "review_closed"
    elif state == "succeeded" or payload.get("reason") == "done":
        code = "completed"
    elif state == "paused":
        code = "paused"
    elif payload.get("reason") == "timeout":
        code = "timeout"
    elif not isinstance(code, str) or code not in _TERMINAL_LABELS:
        # 兼容早期 Worker 的固定错误句式，原文可能包含模型回复或秘密，不能公开。
        if isinstance(raw, str) and re.fullmatch(r"本轮结束：已请求模型 [0-9]+ 次，仍未生成最终结果", raw):
            code = "request_limit"
        elif raw == "后台模型请求或 Token 额度不足":
            code = "budget_rejected"
        else:
            candidates = [row for row in [*attempts, *blocked] if row["task_id"] == task_id
                          and row["execution_attempt_id"] == terminal.get("attempt_id")
                          and type(row.get("seq")) is int and type(terminal.get("seq")) is int
                          and row["seq"] <= terminal["seq"]]
            last = max(candidates, key=lambda row: row["seq"], default={})
            code = last.get("error_code")
            if not isinstance(code, str) or code not in _TERMINAL_LABELS or payload.get("reason") != "error":
                code = "failed"
            elif last.get("source_event_id"):
                evidence.append(last["source_event_id"])
    return {"code": code, "label": _TERMINAL_LABELS[code], "evidence_event_ids": evidence}, timing


def build_report(tasks, runs, tools, events, *, task_id=None):
    # 输入均来自已核验归属的同一只读快照；只输出结构化指标和证据引用。
    model, blocked, reserved, settled, samples, tool_metrics = {}, {}, {}, {}, {}, {}
    event_positions, tool_boundaries, approvals = {}, {}, {}
    conflicts, findings = [], []

    def keep(index, key, data, event):
        # 相同身份的重复观测只计一次；冲突值排除出聚合，保留两条证据。
        if key not in index:
            index[key] = (data, event["event_id"])
        elif index[key] is not None and index[key][0] != data:
            conflicts.append([index[key][1], event["event_id"]])
            index[key] = None

    def number(value):
        return type(value) is int and value >= 0

    def position(event_id):
        return event_positions.get(event_id, {"seq": None, "occurred_at": None})

    def observation_order(row):
        # seq 是任务内游标；跨任务按持久事件的 UTC 时间排列。
        return (row["occurred_at"] is None, row["occurred_at"] or "",
                row["task_id"], row["seq"] or 0)

    for event in events:
        data = event["payload"]
        scope = (event["task_id"], event["attempt_id"])
        kind = event["event_type"]
        event_positions[event["event_id"]] = {
            "seq": event.get("seq"), "occurred_at": event.get("occurred_at"),
        }
        if kind == "background_model_request":
            if data["phase"] == "blocked":
                keep(blocked, (*scope, data["request_id"]), data, event)
            else:
                keep(model, (*scope, data["attempt_id"], data["phase"]), data, event)
        elif kind == "background_request_reserved":
            keep(reserved, (*scope, data["request_number"]), data, event)
        elif kind == "background_request_usage":
            keep(settled, (*scope, data["request_number"]), data, event)
        elif kind == "background_resource_sample":
            keep(samples, (*scope, data["worker_id"], data["sample_index"]), data, event)
        elif kind == "tool_result_saved":
            keep(tool_metrics, data["invocation_id"], data, event)
        elif kind in {"tool_running", "tool_rejected"} and "invocation_id" in data:
            tool_boundaries.setdefault(data["invocation_id"], event["event_id"])
        elif kind in {"tool_approval_requested", "tool_approval_completed"} and "approval_id" in data:
            keep(approvals, (event["task_id"], data["approval_id"], kind), data, event)

        if kind == "tool_rejected" or (
            kind == "background_model_request"
            and (data["phase"] == "blocked" or data.get("error_code")
                 or "length" in data.get("finish_reasons", []))
        ):
            findings.append({
                "task_id": scope[0], "execution_attempt_id": scope[1],
                "event_id": event["event_id"], "boundary": kind,
                **{key: data[key] for key in (
                    "invocation_id", "request_id", "stage", "error_code",
                    "error_boundary", "error_type", "finish_reasons",
                ) if key in data},
                "responsibility": "undetermined",
            })

    # 模型 attempt_id 与 V2 执行 attempt_id 分开命名；真实重试各自保留。
    attempts = []
    identities = sorted({key[:3] for key in model})
    configs = {task["task_id"]: task["config_version"] for task in tasks}
    usage_groups = defaultdict(list)
    for observed_task_id, execution_id, model_id in identities:
        identity = (observed_task_id, execution_id, model_id)
        start = model.get((*identity, "started"))
        finish = model.get((*identity, "finished"))
        first_delta = model.get((*identity, "first_delta"))
        first_content = model.get((*identity, "first_content"))

        # 终态优先；运行中保持起始事件位置，起始缺失时用已保存的阶段事件。
        record = finish or start or first_delta or first_content
        if record is None:
            continue
        data, event_id = record
        row = {key: value for key, value in data.items() if key != "attempt_id"}
        if finish is None:
            # 只补入确实观测到的阶段值，耗时及用量等待原有终态。
            for field, checkpoint in (
                ("first_delta_seconds", first_delta),
                ("first_content_seconds", first_content),
            ):
                if checkpoint is not None and field in checkpoint[0]:
                    row[field] = checkpoint[0][field]
        row.update(
            task_id=observed_task_id, execution_attempt_id=execution_id,
            model_attempt_id=model_id, source_event_id=event_id,
            observation_status="finished" if finish else "unfinished",
            **position(event_id),
        )
        attempts.append(row)
        usage_groups[(data["model"], configs[observed_task_id])].append(row)

    usage = []
    for (model_id, config), rows in sorted(usage_groups.items()):
        item = {"model": model_id, "config_version": config, "attempts": len(rows)}
        for field in ("prompt_tokens", "completion_tokens"):
            known = [row[field] for row in rows if number(row.get(field))]
            item[field] = {"known_sum": sum(known) if known else None,
                           "known_attempts": len(known), "total_attempts": len(rows)}
        pairs = [row for row in rows if number(row.get("prompt_tokens"))
                 and number(row.get("cached_tokens"))
                 and row["cached_tokens"] <= row["prompt_tokens"]]
        denominator = sum(row["prompt_tokens"] for row in pairs)
        numerator = sum(row["cached_tokens"] for row in pairs)
        item["cache"] = {
            "cached_tokens": numerator if pairs else None,
            "prompt_tokens": denominator if pairs else None,
            "known_attempts": len(pairs), "total_attempts": len(rows),
            "fraction": numerator / denominator if denominator else None,
        }
        usage.append(item)

    # 预算按每个执行自己的预留/结算事件配对，不相加根和子账本快照。
    valid_reserved = {key: value for key, value in reserved.items() if value}
    paired = {key: settled[key] for key in valid_reserved if settled.get(key)}
    pending = [value[0]["reserved_tokens"] for key, value in valid_reserved.items()
               if key not in paired]
    linked = _link_attempt_budgets(attempts, model, valid_reserved, paired, position)

    # CPU 汇总已知区间；RSS 峰值分别保留，不相加不同 Worker 的峰值。
    resource_groups = defaultdict(list)
    for key, record in samples.items():
        if record:
            resource_groups[key[:3]].append(record)
    resources = []
    for (observed_task_id, execution_id, worker_id), records in sorted(resource_groups.items()):
        values = [record[0] for record in records]
        cpu = [value["cpu_delta_seconds_known"] for value in values
               if value.get("cpu_delta_seconds_known") is not None]
        rss = [value["rss_bytes_sum"] for value in values
               if value.get("rss_bytes_sum") is not None]
        # 只用 CPU 和墙钟都观测到的区间进行加权，短末帧不会被等权放大。
        intervals = [(value["cpu_delta_seconds_known"], value["interval_seconds"]) for value in values
                     if _nonnegative_duration(value.get("cpu_delta_seconds_known"))
                     and _nonnegative_duration(value.get("interval_seconds")) and value["interval_seconds"] > 0]
        cpu_observed_seconds = sum(wall for _, wall in intervals)
        resources.append({
            "task_id": observed_task_id, "execution_attempt_id": execution_id,
            "worker_id": worker_id, "samples": len(values),
            "cpu_seconds_known": sum(cpu) if cpu else None,
            "cpu_percent_known": (100 * sum(delta for delta, _ in intervals) / cpu_observed_seconds
                                  if cpu_observed_seconds else None),
            "cpu_observed_seconds": cpu_observed_seconds if intervals else None,
            "cpu_known_intervals": len(intervals),
            "cpu_total_intervals": sum(value.get("interval_coverage") != "baseline" for value in values),
            "rss_bytes_sampled_peak": max(rss) if rss else None,
            "partial_intervals": sum(v["interval_coverage"] == "partial" for v in values),
            "unavailable_samples": sum(v["status"] == "unavailable" for v in values),
            "dropped_samples_reported": max(v["dropped_samples"] for v in values),
            "has_initial": any(v["phase"] == "initial" for v in values),
            "has_final": any(v["phase"] == "final" for v in values),
            "source_event_ids": [record[1] for record in records],
        })

    # 工具执行事实与工具使用正确性分开；没有题面证据时不自动判对错。
    for tool in tools:
        metric = tool_metrics.get(tool["invocation_id"])
        event_id = tool_boundaries.get(tool["invocation_id"])
        if metric:
            data, event_id = metric
            tool.update(source_event_id=event_id, **{
                key: data.get(key) for key in ("execution_seconds", "execution_error_type")
            })
        # 未进入工具执行的拒绝事件有顺序，但没有工具耗时。
        tool.update(position(event_id))
    counts = Counter(tool["status"] for tool in tools)
    returned = counts["succeeded"] + counts["failed"]
    approval_waits = []
    requested_approvals = 0
    # 审批可相互重叠。该值是已知审批区间之和，不作为任务墙钟时长。
    for (approval_task, approval_id, kind), request in approvals.items():
        if kind != "tool_approval_requested":
            continue
        requested_approvals += 1
        response = approvals.get((approval_task, approval_id, "tool_approval_completed"))
        if request and response:
            wait = elapsed_seconds(position(request[1])["occurred_at"], position(response[1])["occurred_at"])
            if wait is not None:
                approval_waits.append(wait)
    blocked_rows = [
        {"task_id": key[0], "execution_attempt_id": key[1],
         "source_event_id": value[1], "model_attempt_id": value[0].get("attempt_id"),
         **{name: data for name, data in value[0].items() if name != "attempt_id"},
         **position(value[1])}
        for key, value in sorted(blocked.items()) if value
    ]
    if task_id is None:
        ids = {task["task_id"] for task in tasks}
        task_id = next((task["task_id"] for task in tasks if task.get("parent_task_id") not in ids), None)
    state = next((task["status"] for task in tasks if task["task_id"] == task_id), None)
    termination, timing = _execution_metadata(task_id, state, events, attempts, blocked_rows)
    attempt_counts = Counter(row.get("status") if row["observation_status"] == "finished" else "unfinished"
                             for row in attempts)
    rejection_stages = Counter(row.get("stage") or "unknown" for row in findings
                               if row["boundary"] == "tool_rejected")
    return {
        "schema_version": 1, "scope": "selected_task_and_descendants",
        "tasks": tasks, "execution_ledgers": runs,
        "termination": termination,
        "timing": timing,
        "harness_timing": _harness_timing(events, tools, task_id, state, timing),
        "model": {
            "coverage": "observed_only" if attempts or blocked else "missing",
            "attempts": sorted(attempts, key=observation_order),
            "blocked": sorted(blocked_rows, key=observation_order),
            "usage_by_model_config": usage,
            "attempt_status_counts": dict(attempt_counts),
            "logical_requests_observed": len({row["request_id"] for row in [*attempts, *blocked_rows]
                                             if row.get("request_id")}),
            "retry_attempts_observed": sum(number(row.get("retry_count")) and row["retry_count"] > 0
                                           for row in attempts),
        },
        "budget": {
            "reserved_requests": len(valid_reserved), "settled_requests": len(paired),
            "settled_tokens_known": (
                sum(v[0]["tokens"] for v in paired.values()) if paired else None
            ),
            "unsettled_reserved_tokens": sum(pending),
            "unsettled_reserved_requests": len(pending),
            "unpaired_usage_records": sum(key not in valid_reserved for key in settled),
            "model_attempts_linked_to_reservation": linked,
            "reservations_without_attempt_link": len(valid_reserved) - linked,
        },
        "tools": {
            "calls": sorted(tools, key=observation_order), "status_counts": dict(counts),
            "returned": returned, "failed": counts["failed"],
            "execution_error_fraction": counts["failed"] / returned if returned else None,
            "rejection_stage_counts": dict(rejection_stages),
            "approvals": {"requested": requested_approvals, "wait_observed": len(approval_waits),
                          "known_wait_seconds_sum": sum(approval_waits) if approval_waits else None},
            "correctness": {"correct": 0, "incorrect": 0, "unknown": len(tools)},
        },
        "resources": resources,
        "findings": findings, "conflicting_event_ids": conflicts,
        "quality": {"status": "not_scored"}, "cost": {"status": "unknown"},
        "limitations": [
            "missing_model_observations_are_not_zero_requests",
            "provider_attempt_does_not_prove_http_was_sent",
            "ledger_charges_include_reservations_and_child_usage",
            "ambiguous_model_attempt_and_budget_boundaries_remain_unpaired",
            "cpu_is_known_intervals_only_and_rss_peaks_are_per_execution",
            "quality_and_responsibility_require_case_and_artifact_evidence",
        ],
    }
