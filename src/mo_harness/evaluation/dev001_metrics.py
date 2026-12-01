"""给 DEV-001 的执行事实补上 Web 边界、额度和可信费用口径。"""

import json
from collections import Counter
from decimal import Decimal, InvalidOperation
from math import isfinite

from mo_harness.security.paths import resolve_path
from mo_harness.tasks.execution_report import elapsed_seconds
from mo_harness.tools.files import MAX_READ_LINES


_DEV001_SOURCE_LINES = {
    "src/mo_harness/interfaces/tasks.py": ((25, 34), (104, 106), (151, 153), (176, 183)),
    "src/mo_harness/tasks/service.py": ((196, 203),),
    "src/mo_harness/storage/task_store.py": ((404, 412),),
    "src/mo_harness/storage/database.py": ((124, 129), (260, 266)),
    "src/mo_harness/storage/work_state.py": ((7, 56),),
}


def assess_dev001_tools(connection, task_id, input_root, report, allowed):
    """仅在工具和参数有可核验题面依据时判定对错。"""
    tools = report["tools"]
    if not tools["calls"]:
        return
    final_inputs = dict(connection.execute(
        "SELECT invocation_id, final_input_json FROM tool_invocations WHERE task_id=? AND tool_name='Read'",
        (task_id,),
    ).fetchall())
    assessments = []
    for call in tools["calls"]:
        invocation = call["invocation_id"]
        result = {"invocation_id": invocation, "status": "unknown", "reason_code": "insufficient_task_evidence"}
        if call["tool_name"] not in allowed:
            result.update(status="incorrect", reason_code="tool_outside_case_allowlist")
        elif call["tool_name"] == "Read" and call["status"] == "succeeded" and final_inputs.get(invocation):
            # 只投影经授权的冻结源码相对路径及命中的题卡行，不公开原始工具参数。
            arguments = json.loads(final_inputs[invocation])
            path = arguments.get("file_path")
            try:
                relative = resolve_path(path, input_root).relative_to(input_root).as_posix() if isinstance(path, str) else None
            except (OSError, RuntimeError, ValueError):
                relative = None
            start, count = arguments.get("offset") or 1, arguments.get("limit") or MAX_READ_LINES
            if type(start) is int and type(count) is int and count > 0:
                start = max(1, start)
                hit = next((bounds for bounds in _DEV001_SOURCE_LINES.get(relative, ())
                            if start <= bounds[0] and start + count - 1 >= bounds[1]), None)
                if hit:
                    result.update(status="correct", reason_code="read_case_source", source=relative,
                                  start_line=hit[0], end_line=hit[1])
        assessments.append(result)
    counts = Counter(row["status"] for row in assessments)
    tools["assessments"] = assessments
    tools["correctness"] = {state: counts[state] for state in ("correct", "incorrect", "unknown")}


def _token_count(value):
    return type(value) is int and value >= 0


def _decimal(value):
    if type(value) not in (int, float, str):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 and isfinite(float(amount)) else None


def _currency(value):
    return isinstance(value, str) and len(value) == 3 and value.isascii() and value.isalpha() and value.isupper()


def _cost(report, pricing, actual_cost):
    # 只有完整、已归属本轮的账单才算实际费用。价格表不足时保留未知。
    if actual_cost and actual_cost.get("complete") is True and _currency(actual_cost.get("currency")):
        amount, source = _decimal(actual_cost.get("amount")), actual_cost.get("source")
        if amount is not None and isinstance(source, str) and source.strip():
            return {"status": "actual", "amount": float(amount), "currency": actual_cost["currency"],
                    "source": source}
    if not pricing:
        return {"status": "unknown", "reason": "pricing_unavailable"}
    if not all(isinstance(pricing.get(key), str) and pricing[key].strip() for key in ("revision", "source", "model")):
        return {"status": "unknown", "reason": "pricing_incomplete"}
    currency = pricing.get("currency")
    input_price = _decimal(pricing.get("input_per_million"))
    cached_price = _decimal(pricing.get("cached_input_per_million"))
    output_price = _decimal(pricing.get("output_per_million"))
    lower = pricing.get("min_prompt_tokens", 0)
    upper = pricing.get("max_prompt_tokens")
    if (not _currency(currency) or None in (input_price, cached_price, output_price)
            or not _token_count(lower) or (upper is not None and (not _token_count(upper) or upper < lower))):
        return {"status": "unknown", "reason": "pricing_incomplete"}

    # 此口径仅适用于缓存读取包含在输入 Token、阶梯已由该价格版本确定的模型。
    # 没有已观测 usage 的尝试保留未知；预留不是实际入账 Token。
    budget = report.get("budget", {})
    attempts = report.get("model", {}).get("attempts", [])
    amount = Decimal(0)
    priced = billed_tokens = 0
    for attempt in attempts:
        if attempt.get("model") != pricing["model"]:
            continue
        prompt, output, cached = (attempt.get(field) for field in ("prompt_tokens", "completion_tokens", "cached_tokens"))
        if not (_token_count(prompt) and _token_count(output)):
            continue
        if prompt < lower or (upper is not None and prompt > upper):
            continue
        if cached_price == input_price and cached is None:
            cached = 0  # 两种输入同价时，缓存分类不影响费用。
        if not _token_count(cached) or cached > prompt:
            continue
        amount += ((prompt - cached) * input_price + cached * cached_price + output * output_price) / 1_000_000
        priced += 1
        billed_tokens += prompt + output
    if not priced or not isfinite(float(amount)):
        return {"status": "unknown", "reason": "usage_unavailable"}
    details = {"currency": currency, "source": pricing["source"], "price_revision": pricing["revision"],
               "priced_attempts": priced, "observed_attempts": len(attempts)}
    if (priced != len(attempts) or priced != budget.get("reserved_requests")
            or priced != budget.get("settled_requests") or billed_tokens != budget.get("settled_tokens_known")
            or budget.get("unsettled_reserved_tokens") != 0 or budget.get("unpaired_usage_records") != 0):
        return {"status": "unknown", "reason": "usage_incomplete", "known_subtotal": float(amount), **details}
    return {"status": "estimated", "amount": float(amount), **details}


def _scoring_cost(usage, pricing):
    requests = usage.get("requests") if usage else None
    if type(requests) is int and requests == 0:
        # 无模型评分请求就没有评分模型费，独立于执行阶段费用。
        return {"status": "actual", "amount": 0, "reason": "no_scoring_model_requests"}
    if type(requests) is not int or requests != 1:
        # DEV-001 评分器最多一次请求。聚合用量不能反推出多次调用、单次阶梯及失败成本。
        return {"status": "unknown", "reason": "scoring_usage_unavailable"}
    total = usage.get("total_tokens")
    # 重用执行费用的严格口径；模型没报告缓存且缓存有单独价格时仍是未知。
    return _cost({"model": {"attempts": [usage]}, "budget": {
        "reserved_requests": 1,
        "settled_requests": 1 if _token_count(total) else 0,
        "settled_tokens_known": total,
        "unsettled_reserved_tokens": 0 if _token_count(total) else None,
        "unpaired_usage_records": 0,
    }}, pricing, None)


def _termination(report, outcome, launcher_error_type):
    observed = report.get("termination")
    # 真实的取消和执行失败优先。运行器、报告等外围异常仍有固定分类。
    if observed and observed.get("code") not in {"completed", "paused"}:
        return observed
    if launcher_error_type:
        return {"code": "launcher_failed", "label": "试验启动或收尾失败"}
    if outcome.get("execution_error_type"):
        return {"code": "execution_error", "label": "任务启动或监督执行失败"}
    if outcome.get("report_error_type"):
        return {"code": "report_error", "label": "执行报告未能收集"}
    if outcome.get("input_unchanged") is False:
        return {"code": "input_changed", "label": "冻结输入发生变化"}
    if outcome.get("runtime_unchanged") is False:
        return {"code": "runtime_changed", "label": "运行器源码发生变化"}
    execution = outcome.get("execution") or {}
    completed = (observed and observed.get("code") == "completed") or (
        execution.get("worker_returncode") == 0 and execution.get("task_status") in {"succeeded", "paused"}
    )
    if completed and outcome.get("answer_present") is False:
        return {"code": "missing_answer", "label": "执行结束但未产生答卷"}
    if observed:
        return observed
    # 历史原始报告没有新增终态字段，尽可能利用既有收尾标记。
    if completed and outcome.get("answer_present") is True:
        return {"code": "completed", "label": "正常交卷"}
    terminal_codes = {"cancelled": "执行已取消", "needs_review": "结果需人工核对", "failed": "执行失败，具体原因未知"}
    state = execution.get("task_status")
    return {"code": state, "label": terminal_codes[state]} if state in terminal_codes else None


def _budget(report, limits):
    budget = {**report.get("budget", {})}
    budget.update({name: limits.get(name) for name in ("max_requests", "token_limit", "timeout")})
    # 根任务的最后一段账本是额度余额的权威来源，不能把子账本累计相加。
    ledgers = report.get("execution_ledgers", [])
    root = next((task["task_id"] for task in report.get("tasks", []) if task.get("parent_task_id") is None), None)
    ledger = next((row for row in reversed(ledgers) if row.get("task_id") == root), {})
    charged = ledger.get("tokens_charged_including_reservations")
    used = ledger.get("requests_used")
    limit = budget["token_limit"]
    budget["requests_used"] = used
    budget["tokens_accounted_for"] = charged
    budget["remaining_tokens"] = max(0, limit - charged) if _token_count(limit) and _token_count(charged) else None
    budget["tokens_over_limit"] = max(0, charged - limit) if _token_count(limit) and _token_count(charged) else None
    return budget


def _allowlist(calls, allowed):
    # 只判断名称是否在试验工具白名单中。工具参数和用途正确性仍由证据判定。
    if not isinstance(allowed, (list, tuple)):
        return None
    outside = [row for row in calls if row.get("tool_name") not in allowed]
    return {
        "within": len(calls) - len(outside), "outside": len(outside),
        "outside_denied": sum(row.get("status") == "denied" for row in outside),
        "outside_executed": sum(row.get("status") in {"succeeded", "failed", "running"} for row in outside),
        "outside_unconfirmed": sum(row.get("status") == "unknown" for row in outside),
    }


def build_dev001_metrics(
    report, *, limits=None, requested_at=None, collected_at=None, scoring_started_at=None,
    scoring_finished_at=None, completed_at=None, outcome=None, launcher_error_type=None,
    pricing=None, actual_cost=None, tools_allowed=None, score_usage=None, score_pricing=None,
):
    """将执行报告和启动器时间合成为详情指标，不写入或重新执行历史试验。"""
    report = report or {}
    timing = report.get("timing", {})
    tools = report.get("tools")
    cost = _cost(report, pricing, actual_cost)
    return {
        "termination": _termination(report, outcome or {}, launcher_error_type),
        "timing": {
            "queue_seconds": timing.get("queue_seconds"),
            "execution_seconds": timing.get("execution_seconds"),
            "collection_seconds": elapsed_seconds(timing.get("execution_finished_at"), collected_at),
            "scoring_seconds": elapsed_seconds(scoring_started_at, scoring_finished_at),
            "execution_end_to_end_seconds": elapsed_seconds(requested_at, collected_at),
            "end_to_end_seconds": elapsed_seconds(requested_at, completed_at),
        },
        "budget": _budget(report, limits or {}),
        "tools": ({"allowlist": _allowlist(tools.get("calls", []), tools_allowed),
                   "correctness": tools.get("correctness")} if tools is not None else None),
        "cost": {**cost, "scope": "whole_run" if cost["status"] == "actual" else "execution"},
        "scoring_cost": _scoring_cost(score_usage, score_pricing),
    }
