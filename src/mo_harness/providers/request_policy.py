"""主轮、摘要及受管理复核共用的实际请求预算、瞬态重试与端点熔断。"""

from __future__ import annotations

import asyncio
import json
import random
import threading
import time
import uuid
from contextlib import aclosing
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import logging

from mo_harness.providers.client import ProviderError, build_request


@dataclass(frozen=True)
class RequestSize:
    estimate: int
    limit: int

    def require_fit(self):
        # 容量检查发生在进入 Provider 之前，单列为请求前拦截。
        if self.estimate > self.limit:
            raise ProviderError(
                f"请求无法容纳：保守估算 {self.estimate:,} Token，"
                f"扣除输出和误差预留后可用 {self.limit:,} Token",
                error_code="context_limit",
                error_boundary="request_precheck",
            )


def request_size(model, system, messages, tools):
    # 按实际协议体计量，包含 schema、转义参数与 extra_body。没有精确分词器时
    # 按 UTF-8 字节数做保守估算，额外为消息分隔、输出和估算误差留出容量。
    body = build_request(model, system, messages, tools)
    encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    output = body.get("max_completion_tokens", body.get("max_tokens", min(8192, model.context_window // 8)))
    if type(output) is not int or output < 0:
        raise ProviderError(
            "模型输出预留必须是非负整数",
            error_code="invalid_output_budget",
            error_boundary="request_build",
        )
    return RequestSize(len(encoded) + 4 * len(body["messages"]),
                       model.context_window - output - max(16, model.context_window // 50))


@dataclass
class _Circuit:
    failures: int = 0
    reopen_at: float = 0
    probe: bool = False


_circuits: dict[tuple[str, str], _Circuit] = {}
_lock = threading.Lock()
RETRY_WINDOW = 12.0
REQUEST_TIMEOUT = 600.0
COOLDOWN = 30.0


def _enter(key):
    with _lock:
        state = _circuits.setdefault(key, _Circuit())
        if state.reopen_at:
            if state.reopen_at > time.monotonic() or state.probe:
                raise ProviderError(
                    "该模型端点暂时熔断，请稍后再试",
                    error_code="circuit_open",
                    error_boundary="request_precheck",
                )

            # 同一进程中的并发调用只能有一个半开探测。
            state.probe = True

        return state, state.probe


def _leave(key, state, probe, transient, cancelled):
    with _lock:
        # 在途旧请求不能覆盖另一代熔断或半开探测的结论。
        if _circuits.get(key) is not state or (state.reopen_at and not probe):
            return
        if cancelled and not probe:
            return
        if transient or (cancelled and probe):
            state.failures += 1
            if probe or state.failures >= 3:
                state.reopen_at = time.monotonic() + COOLDOWN
                state.probe = False
        elif probe:
            del _circuits[key]
        else:
            state.failures = 0


def _retry_delay(value, attempt):
    delay = random.uniform(0.1, 0.25) * 2 ** (attempt - 1)
    if value:
        try:
            seconds = int(value)
        except ValueError:
            try:
                seconds = parsedate_to_datetime(value).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError, OSError):
                return delay
        delay = max(delay, seconds)
    return delay


def _usage_metrics(usage):
    """仅接受供应商已返回的非负整数，缺失或格式错误保留为 None。"""
    values = {}
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None

    for name, value in (
        ("prompt_tokens", usage.get("prompt_tokens")),
        ("completion_tokens", usage.get("completion_tokens")),
        ("cached_tokens", cached),
    ):
        values[name] = value if type(value) is int and value >= 0 else None

    prompt = values["prompt_tokens"]
    cached = values["cached_tokens"]
    values["cached_input_fraction"] = None

    if (
        prompt is not None
        and prompt > 0
        and cached is not None
        and cached <= prompt
    ):
        values["cached_input_fraction"] = cached / prompt

    return values

async def request_chunks(
    provider, model, system, messages, tools, *,
    kind, record, size=None, observe=None,
):
    """实际尝试由 record 持久记录，轻量阶段事件交给可选 observe。"""
    request_id = uuid.uuid4().hex
    attempt_id = None
    attempt = 0
    logical_began = time.monotonic()
    observation_errors = 0

    def publish(phase, **fields):
        nonlocal observation_errors

        if observe is None:
            return

        event = {
            "request_id": request_id,
            "attempt_id": attempt_id,
            "attempt": attempt,
            "model": model.id,
            "kind": kind,
            "phase": phase,
            "request_elapsed_seconds": time.monotonic() - logical_began,
            **fields,
        }

        try:
            observe(event)
        except Exception as exc:
            # 可选观测异常有计数和告警，必需转录写入仍由 record 处理。
            observation_errors += 1
            logging.getLogger(__name__).warning(
                "模型请求观测失败，异常类型=%s",
                type(exc).__name__,
            )

    try:
        size = size or request_size(model, system, messages, tools)
        size.require_fit()
    except Exception as exc:
        # 尚未进入 Provider，单列拦截事件。
        publish(
            "blocked",
            error_code=getattr(
                exc, "error_code", "request_precheck_failed"
            ),
            error_boundary=getattr(
                exc, "error_boundary", "request_precheck"
            ),
            error_type=type(exc).__name__,
        )
        raise

    key = (model.base_url.rstrip("/"), model.id)
    start = time.monotonic()

    for attempt in range(1, 4):
        attempt_id = None

        try:
            state, probe = _enter(key)
        except ProviderError as exc:
            publish(
                "blocked",
                error_code=exc.error_code,
                error_boundary=exc.error_boundary,
                error_type=type(exc).__name__,
            )
            raise

        began = time.monotonic()
        first = None
        first_content = None
        stage = "empty"
        usage = {}
        status = "interrupted"
        failure = None
        observed_error = None
        finish_reasons = []
        chunks_received = 0
        attempt_id = uuid.uuid4().hex

        publish("started")

        try:
            # 截止时间、流关闭、重试和预算继续沿现有调用链执行。
            async with asyncio.timeout(
                max(0, REQUEST_TIMEOUT - (began - start))
            ):
                async with aclosing(
                    provider.stream(model, system, messages, tools)
                ) as stream:
                    async for chunk in stream:
                        chunks_received += 1

                        if isinstance(chunk.get("usage"), dict):
                            usage = chunk["usage"]
                            publish("usage", **_usage_metrics(usage))

                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") or {}

                            if delta.get("tool_calls"):
                                stage = "tool_fragments"
                            elif stage == "empty" and any(
                                delta.get(key)
                                for key in (
                                    "content",
                                    "reasoning",
                                    "reasoning_content",
                                )
                            ):
                                stage = "text"

                            # 同一帧先计算两个时间，避免回调拉大二者差值。
                            elapsed = time.monotonic() - began
                            new_delta = first is None and stage != "empty"
                            new_content = (
                                first_content is None
                                and bool(delta.get("content"))
                            )

                            if new_delta:
                                first = elapsed
                            if new_content:
                                first_content = elapsed

                            if new_delta:
                                publish(
                                    "first_delta",
                                    first_delta_seconds=first,
                                )
                            if new_content:
                                publish(
                                    "first_content",
                                    first_content_seconds=first_content,
                                )

                            reason = choice.get("finish_reason")
                            if (
                                isinstance(reason, str)
                                and reason not in finish_reasons
                            ):
                                finish_reasons.append(reason)

                            if (
                                stage == "tool_fragments"
                                and reason in ("length", "content_filter")
                            ):
                                raise ProviderError(
                                    "工具流被截断，已停止且未执行工具",
                                    error_code="tool_stream_truncated",
                                    error_boundary="response_finish",
                                )

                        yield chunk

            status = "completed"

        except TimeoutError:
            failure = ProviderError(
                "模型请求已超过总时限",
                transient=True,
                error_code="request_timeout",
                error_boundary="request_policy",
            )
            observed_error = failure

        except ProviderError as exc:
            failure = exc
            observed_error = exc

        except BaseException as exc:
            # 取消、执行权丢失和其他异常记录后原样传播。
            observed_error = exc
            raise

        finally:
            if failure is not None:
                status = "failed"

            _leave(
                key,
                state,
                probe,
                bool(failure and failure.transient),
                status == "interrupted",
            )

            metrics = _usage_metrics(usage)
            prompt = metrics["prompt_tokens"]
            error_code = None
            error_boundary = None

            if isinstance(observed_error, ProviderError):
                error_code = observed_error.error_code
                error_boundary = observed_error.error_boundary
            elif isinstance(observed_error, asyncio.CancelledError):
                error_code = "cancelled"
                error_boundary = "request_control"
            elif isinstance(observed_error, GeneratorExit):
                error_code = "consumer_closed"
                error_boundary = "consumer"
            elif observed_error is not None:
                error_code = "unhandled_exception"
                error_boundary = "provider_stream"

            row = dict(
                request_id=request_id,
                attempt_id=attempt_id,
                model=model.id,
                kind=kind,
                attempt=attempt,
                circuit="half_open" if probe else "closed",
                status=status,
                http_status=failure.status if failure else None,
                stream_stage=stage,
                first_delta_seconds=first,
                first_content_seconds=first_content,
                duration_seconds=time.monotonic() - began,
                request_elapsed_seconds=(
                    time.monotonic() - logical_began
                ),
                retry_count=attempt - 1,
                chunks_received=chunks_received,
                finish_reasons=finish_reasons,
                estimated_prompt_tokens=size.estimate,
                estimate_error=(
                    size.estimate - prompt
                    if prompt is not None else None
                ),
                error_code=error_code,
                error_boundary=error_boundary,
                error_type=(
                    type(observed_error).__name__
                    if observed_error is not None else None
                ),
                cause_type=(
                    type(observed_error.__cause__).__name__
                    if (
                        observed_error is not None
                        and observed_error.__cause__ is not None
                    )
                    else None
                ),
                observation_errors=observation_errors,
                **metrics,
            )

            # 每次 Provider 尝试只记一次终态，落盘后发布结束事件。
            record(row)
            publish("finished", **row)

        if failure is None:
            return

        if (
            not failure.transient
            or attempt == 3
            or probe
            or stage != "empty"
        ):
            raise failure

        delay = _retry_delay(failure.retry_after, attempt)
        if time.monotonic() - start + delay >= RETRY_WINDOW:
            raise failure

        publish("retry_scheduled", retry_delay_seconds=delay)

        # 退避时没有活动网络流或 SQLite 事务，取消继续向上传播。
        await asyncio.sleep(delay)