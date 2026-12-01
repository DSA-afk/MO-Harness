"""从同一任务库快照生成执行诊断；不执行工具，也不推断任务质量。"""

from collections import Counter, defaultdict


def build_report(tasks, runs, tools, events):
    # 输入均来自已核验归属的同一只读快照；只输出结构化指标和证据引用。
    model, blocked, reserved, settled, samples, tool_metrics = {}, {}, {}, {}, {}, {}
    event_positions, tool_boundaries = {}, {}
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
    for task_id, execution_id, model_id in identities:
        identity = (task_id, execution_id, model_id)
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
            task_id=task_id, execution_attempt_id=execution_id,
            model_attempt_id=model_id, source_event_id=event_id,
            observation_status="finished" if finish else "unfinished",
            **position(event_id),
        )
        attempts.append(row)
        usage_groups[(data["model"], configs[task_id])].append(row)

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

    # CPU 汇总已知区间；RSS 峰值分别保留，不相加不同 Worker 的峰值。
    resource_groups = defaultdict(list)
    for key, record in samples.items():
        if record:
            resource_groups[key[:3]].append(record)
    resources = []
    for (task_id, execution_id, worker_id), records in sorted(resource_groups.items()):
        values = [record[0] for record in records]
        cpu = [value["cpu_delta_seconds_known"] for value in values
               if value.get("cpu_delta_seconds_known") is not None]
        rss = [value["rss_bytes_sum"] for value in values
               if value.get("rss_bytes_sum") is not None]
        resources.append({
            "task_id": task_id, "execution_attempt_id": execution_id,
            "worker_id": worker_id, "samples": len(values),
            "cpu_seconds_known": sum(cpu) if cpu else None,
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
    blocked_rows = [
        {"task_id": key[0], "execution_attempt_id": key[1],
         "source_event_id": value[1], "model_attempt_id": value[0].get("attempt_id"),
         **{name: data for name, data in value[0].items() if name != "attempt_id"},
         **position(value[1])}
        for key, value in sorted(blocked.items()) if value
    ]
    return {
        "schema_version": 1, "scope": "selected_task_and_descendants",
        "tasks": tasks, "execution_ledgers": runs,
        "model": {
            "coverage": "observed_only" if attempts or blocked else "missing",
            "attempts": sorted(attempts, key=observation_order),
            "blocked": sorted(blocked_rows, key=observation_order),
            "usage_by_model_config": usage,
        },
        "budget": {
            "reserved_requests": len(valid_reserved), "settled_requests": len(paired),
            "settled_tokens_known": (
                sum(v[0]["tokens"] for v in paired.values()) if paired else None
            ),
            "unsettled_reserved_tokens": sum(pending),
            "unpaired_usage_records": sum(key not in valid_reserved for key in settled),
        },
        "tools": {
            "calls": sorted(tools, key=observation_order), "status_counts": dict(counts),
            "returned": returned, "failed": counts["failed"],
            "execution_error_fraction": counts["failed"] / returned if returned else None,
            "correctness": {"correct": 0, "incorrect": 0, "unknown": len(tools)},
        },
        "resources": resources,
        "findings": findings, "conflicting_event_ids": conflicts,
        "quality": {"status": "not_scored"}, "cost": {"status": "unknown"},
        "limitations": [
            "missing_model_observations_are_not_zero_requests",
            "provider_attempt_does_not_prove_http_was_sent",
            "ledger_charges_include_reservations_and_child_usage",
            "model_attempts_and_budget_numbers_are_not_individually_paired",
            "cpu_is_known_intervals_only_and_rss_peaks_are_per_execution",
            "quality_and_responsibility_require_case_and_artifact_evidence",
        ],
    }
