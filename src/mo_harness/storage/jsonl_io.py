"""消息和任务事件共用的 JSONL 串行追加入口。

锁只协调使用本入口的写入者，不负责数据库事务。
保留完整记录；末尾中断残片先独立保存，再从日志末尾移除。
无法解析的中间记录不自动修复，事件投递必须明确失败。
"""

from __future__ import annotations

import errno
import json
import math
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO


class JsonlWriteError(RuntimeError):
    """JSONL 写入协调或参数不符合约定。"""


class JsonlConflict(JsonlWriteError):
    """相同稳定身份已经对应不同记录。"""


def _set_lock(handle: BinaryIO, *, acquire: bool) -> None:
    # 锁定 sidecar 的固定位置，进程退出或句柄关闭后由系统释放。
    handle.seek(0)

    if os.name == "nt":
        import msvcrt

        mode = msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK
        msvcrt.locking(handle.fileno(), mode, 1)
    elif os.name == "posix":
        import fcntl

        mode = (
            fcntl.LOCK_EX | fcntl.LOCK_NB
            if acquire
            else fcntl.LOCK_UN
        )
        fcntl.flock(handle.fileno(), mode)
    else:
        raise JsonlWriteError("当前平台不支持约定的 JSONL 文件锁")


@contextmanager
def _locked(path: Path, timeout: float) -> Iterator[None]:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise JsonlWriteError("timeout 必须是正的有限秒数")
    try:
        seconds = float(timeout)
    except (ValueError, OverflowError) as error:
        raise JsonlWriteError("timeout 必须是正的有限秒数") from error
    if not math.isfinite(seconds) or seconds <= 0:
        raise JsonlWriteError("timeout 必须是正的有限秒数")

    lock_path = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + seconds

    with lock_path.open("a+b") as handle:
        # Windows 字节范围锁需要一个固定可用的位置。
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()

        while True:
            try:
                _set_lock(handle, acquire=True)
                break
            except OSError as error:
                if error.errno not in {
                    errno.EACCES,
                    errno.EAGAIN,
                    errno.EDEADLK,
                }:
                    raise
                if time.monotonic() >= deadline:
                    raise JsonlWriteError("等待 JSONL 写锁超时") from error
                time.sleep(0.05)

        original: BaseException | None = None
        try:
            yield
        except BaseException as error:
            original = error
            raise
        finally:
            try:
                _set_lock(handle, acquire=False)
            except OSError as error:
                if original is None:
                    raise
                original.add_note(f"释放 JSONL 写锁失败：{error}")


def _canonical(entry: dict[str, Any]) -> str:
    # 比较稳定事件时保留 JSON 类型差异，例如 true 与 1。
    return json.dumps(
        entry,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _finish_tail(target: Path, handle: BinaryIO) -> None:
    """在持有写锁时处理未以换行结束的尾部，保留原始残片。"""
    handle.seek(0, os.SEEK_END)
    end = handle.tell()
    if end == 0:
        return

    handle.seek(-1, os.SEEK_END)
    if handle.read(1) == b"\n":
        return

    # 从末尾向前寻找上一条记录边界，只处理最后一行。
    cursor = end
    start = 0
    while cursor:
        width = min(8192, cursor)
        cursor -= width
        handle.seek(cursor)
        block = handle.read(width)
        boundary = block.rfind(b"\n")
        if boundary >= 0:
            start = cursor + boundary + 1
            break

    handle.seek(start)
    tail = handle.read(end - start)

    try:
        complete = isinstance(json.loads(tail.decode("utf-8")), dict)
    except (UnicodeDecodeError, ValueError):
        complete = False

    if complete or not tail.strip():
        # 完整对象只是缺少行终止符；空白尾部也不需要删除。
        handle.seek(0, os.SEEK_END)
        handle.write(b"\n")
        return

    archive = target.with_name(
        f"{target.name}.interrupted-{uuid.uuid4().hex}.bin"
    )
    partial = archive.with_name(archive.name + ".partial")

    # 保存、同步并关闭残片后才发布完整存档。
    # 任一步失败都不截断原日志；失败的 .partial 保留供诊断。
    with partial.open("xb") as saved:
        saved.write(tail)
        saved.flush()
        os.fsync(saved.fileno())
    partial.rename(archive)

    # 完整存档已经存在，只移除原日志的这段无效尾部。
    # 已有完整记录的字节不变，异常继续交给外层投递入口处理。
    handle.seek(start)
    handle.truncate(start)
    handle.flush()
    os.fsync(handle.fileno())


def append_jsonl(
    path: Path,
    entry: dict[str, Any],
    *,
    identity: tuple[str, str] | None = None,
    timeout: float = 5.0,
) -> bool:
    """追加记录；相同身份且内容一致时返回 False，否则返回 True。"""
    key = None
    if identity is not None:
        key, value = identity
        if (not isinstance(key, str) or not key or not isinstance(value, str)
                or not value or entry.get(key) != value):
            raise JsonlWriteError("稳定身份必须与记录字段一致")
    return bool(append_jsonl_batch(path, (entry,), identity_key=key, timeout=timeout))


def _existing_ids(handle: BinaryIO, key: str, expected: dict[str, str]) -> set[str]:
    # 持锁扫描一次整份混合日志。仅解析到同一身份时比较完整内容，包括 JSON 类型。
    found = set()
    ordered = iter(expected)
    handle.seek(0)
    for raw in handle:
        if not raw.strip():
            continue
        try:
            saved = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise JsonlWriteError("日志中存在无效 JSON 行，不能确认事件投递") from error
        if not isinstance(saved, dict):
            raise JsonlWriteError("日志记录必须是 JSON 对象，不能确认事件投递")
        value = saved.get(key)
        if not isinstance(value, str) or value not in expected:
            continue
        try:
            matches = _canonical(saved) == expected[value]
        except (TypeError, ValueError) as error:
            raise JsonlConflict("稳定身份对应无效记录") from error
        if not matches:
            raise JsonlConflict("稳定身份已经对应不同记录")
        if value not in found:
            # 中断只会留下页的前缀；已有后项却缺少前项时不能在末尾倒序补写。
            if next(ordered) != value:
                raise JsonlConflict("日志中的事件顺序与待投递页不一致")
            found.add(value)
    return found


def append_jsonl_batch(
    path: Path, entries: tuple[dict[str, Any], ...], *,
    identity_key: str | None, timeout: float = 5.0,
) -> int:
    """按输入顺序追加一页记录，返回新增行数；全部同步后才允许确认。"""
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    # 先验证整页可按原格式编码，再取得写锁；坏输入不会改动日志尾部。
    encoded = [(json.dumps(entry, ensure_ascii=False) + os.linesep).encode("utf-8") for entry in entries]
    expected = {}
    if identity_key is not None:
        for entry in entries:
            value = entry.get(identity_key)
            if not isinstance(value, str) or not value or value in expected:
                raise JsonlWriteError("批内稳定身份必须是唯一的非空字符串")
            expected[value] = _canonical(entry)

    with _locked(target, timeout), target.open("a+b") as handle:
        _finish_tail(target, handle)
        found = _existing_ids(handle, identity_key, expected) if identity_key is not None else set()
        handle.seek(0, os.SEEK_END)
        for entry, line in zip(entries, encoded):
            if identity_key is None or entry[identity_key] not in found:
                handle.write(line)
        # 即使全部事件已由上次写入，也先同步文件，再交给 outbox 确认。
        handle.flush()
        os.fsync(handle.fileno())
    return len(entries) - len(found)
