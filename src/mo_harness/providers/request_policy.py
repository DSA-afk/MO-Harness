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

from mo_harness.providers.client import ProviderError, build_request


@dataclass(frozen=True)
class RequestSize:
    estimate: int
    limit: int

    def require_fit(self):
        if self.estimate > self.limit:
            raise ProviderError(f"请求无法容纳：保守估算 {self.estimate:,} Token，"
                                f"扣除输出和误差预留后可用 {self.limit:,} Token")


def request_size(model, system, messages, tools):
    # 按实际协议体计量，包含 schema、转义参数与 extra_body。没有精确分词器时
    # 按 UTF-8 字节数做保守估算，额外为消息分隔、输出和估算误差留出容量。
    body = build_request(model, system, messages, tools)
    encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    output = body.get("max_completion_tokens", body.get("max_tokens", min(8192, model.context_window // 8)))
    if type(output) is not int or output < 0:
        raise ProviderError("模型输出预留必须是非负整数")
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
                raise ProviderError("该模型端点暂时熔断，请稍后再试")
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


async def request_chunks(provider, model, system, messages, tools, *, kind, record, size=None):
    """每次重试都重新进入下层 Provider，让后台持久账本独立预留和结算。"""
    size = size or request_size(model, system, messages, tools)
    size.require_fit()
    key = (model.base_url.rstrip("/"), model.id)
    start = time.monotonic()
    for attempt in range(1, 4):
        state, probe = _enter(key)
        began = time.monotonic()
        first = None
        stage = "empty"
        usage = {}
        status = "interrupted"
        failure = None
        attempt_id = uuid.uuid4().hex
        try:
            # 取消和耗时截止都会先关闭响应流；中途不将部分工具实参交给执行器。
            async with asyncio.timeout(max(0, REQUEST_TIMEOUT - (began - start))):
                async with aclosing(provider.stream(model, system, messages, tools)) as stream:
                    async for chunk in stream:
                        if isinstance(chunk.get("usage"), dict):
                            usage = chunk["usage"]
                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") or {}
                            if delta.get("tool_calls"):
                                stage = "tool_fragments"
                            elif stage == "empty" and any(delta.get(k) for k in ("content", "reasoning", "reasoning_content")):
                                stage = "text"
                            if first is None and stage != "empty":
                                first = time.monotonic() - began
                            if stage == "tool_fragments" and choice.get("finish_reason") in ("length", "content_filter"):
                                raise ProviderError("工具流被截断，已停止且未执行工具")
                        yield chunk
            status = "completed"
        except TimeoutError:
            failure = ProviderError("模型请求已超过总时限", transient=True)
        except ProviderError as exc:
            failure = exc
        finally:
            if failure is not None:
                status = "failed"
            _leave(key, state, probe, bool(failure and failure.transient), status == "interrupted")
            prompt = usage.get("prompt_tokens")
            cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            # 记录真实尝试标识、计时和估算误差；供应商未给缓存值时保留 null。
            record(dict(attempt_id=attempt_id, model=model.id, kind=kind, attempt=attempt,
                        circuit="half_open" if probe else "closed", status=status,
                        http_status=failure.status if failure else None, stream_stage=stage,
                        first_delta_seconds=first, duration_seconds=time.monotonic() - began,
                        retry_count=attempt-1, prompt_tokens=prompt, completion_tokens=usage.get("completion_tokens"),
                        cached_tokens=cached, estimated_prompt_tokens=size.estimate,
                        estimate_error=size.estimate-prompt if type(prompt) is int else None))
        if failure is None:
            return
        if not failure.transient or attempt == 3 or probe or stage != "empty":
            raise failure
        delay = _retry_delay(failure.retry_after, attempt)
        if time.monotonic() - start + delay >= RETRY_WINDOW:
            raise failure
        # 异步退避不持有网络连接或数据库事务，父任务取消可立即中断。
        await asyncio.sleep(delay)
