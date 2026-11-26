"""受控 Write／Edit 的文件事实、逐项回退与人工核对。"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

from mo_harness.security.permissions import Permissions
from mo_harness.storage.event_store import append_event
from mo_harness.storage.execution_store import ExecutionStore, ExecutionStoreError
from mo_harness.storage.task_store import TaskStore
from mo_harness.tasks.models import InvocationStatus, JsonObject, ToolInvocation

# 小文件直接保存在本机任务库，避免再维护一套备份目录及悬空引用。
MAX_FILE_BYTES = 8 * 1024 * 1024


class FileCheckpointError(ExecutionStoreError):
    """文件保障失败；必须停止，不能包装成已确认的工具结果。"""


class _WriteSizeRefused(OSError):
    """写前已确定超限，内置 Write／Edit 可以返回明确的工具错误。"""


def _digest(data: bytes | None) -> str | None:
    # None 表示原文件不存在；空文件仍有自己的 SHA-256。
    return None if data is None else hashlib.sha256(data).hexdigest()


def _path(raw: str, permissions: Permissions) -> Path:
    candidate = permissions.requested_project / Path(raw).expanduser()
    # 在 resolve 丢失链接入口之前，检查目标和所有父路径。
    for part in (candidate, *candidate.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        reparse = getattr(info, "st_file_attributes", 0) & 0x400
        if stat.S_ISLNK(info.st_mode) or reparse:
            raise FileCheckpointError("本批不支持符号链接、junction 或其他重解析点")
    target = candidate.resolve()
    if not target.is_relative_to(permissions.project):
        raise FileCheckpointError("受控文件闭环暂只支持当前工作区内的文件")
    if os.name == "nt" and any(":" in part for part in target.parts[1:]):
        raise FileCheckpointError("本批不支持 NTFS 备用数据流")
    return target


def _read(
    path: Path, permissions: Permissions, *, size_error: type[Exception] = FileCheckpointError,
) -> bytes | None:
    _path(str(path), permissions)
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise FileCheckpointError("本批只支持没有硬链接的普通文件")
    if info.st_size > MAX_FILE_BYTES:
        raise size_error("文件超过 8 MiB，受控写入或回退已停止")
    with path.open("rb") as handle:
        data = handle.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise size_error("读取期间文件超过 8 MiB")
    return data


def _reject_artifact_constant(value: str) -> None:
    # json.loads 默认接受 NaN 和 Infinity，验收按 JSON 语法拒绝这些常量。
    raise ValueError(f"非法 JSON 常量 {value}")


def verify_json_artifact(
    connection, task_id: str, attempt_id: str, relative_path: str,
    permissions: Permissions | None,
) -> dict:
    return verify_artifact(connection, task_id, attempt_id, {"kind": "json", "path": relative_path}, permissions)


def verify_artifact(connection, task_id, attempt_id, check, permissions) -> dict:
    """核对本次执行已确认的文件写入，返回可入库的验收证据。"""
    relative_path = check["path"]
    evidence = {"path": relative_path, "passed": False}
    if permissions is None:
        return {**evidence, "reason": "缺少后台会话权限"}

    try:
        # 复用受控文件的工作区、链接限制及现有 Read 权限。
        path = _path(str(permissions.requested_project / relative_path), permissions)
        if permissions.decide("Read", {"file_path": str(path)}, True).verdict != "allow":
            return {**evidence, "reason": "当前权限不允许读取产物"}
    except (FileCheckpointError, OSError):
        return {**evidence, "reason": "产物路径不可访问或超出受控边界"}

    # 先核对最新文件事实再读内容，避免读取无本次写入凭证的同名旧文件。
    row = connection.execute(
        """
        WITH RECURSIVE parent_attempts(id) AS (
            SELECT ?
            UNION
            SELECT json_extract(e.payload_json, '$.parent_attempt_id')
            FROM task_events e JOIN parent_attempts a ON e.attempt_id = a.id
            WHERE e.task_id = ? AND e.event_type IN ('background_review_resumed','background_continued')
        )
        SELECT i.attempt_id IN (SELECT id FROM parent_attempts) AS in_this_turn,
               f.written_hash, f.state, i.invocation_id, i.task_id,
               i.attempt_id, i.status, r.is_error
        FROM file_checkpoints f
        JOIN tool_invocations i USING (invocation_id)
        LEFT JOIN tool_results r
          ON r.invocation_id = i.invocation_id AND r.result_ref = i.result_ref
        WHERE f.path = ?
        ORDER BY f.seq DESC LIMIT 1
        """,
        (attempt_id, task_id, str(path)),
    ).fetchone()
    if (
        row is None
        or row["task_id"] != task_id
        or not row["in_this_turn"]
        or row["state"] != "written"
        or row["status"] != "succeeded"
        or row["is_error"] != 0
    ):
        return {**evidence, "reason": "没有本次执行已确认的产物写入"}

    try:
        data = _read(path, permissions)
    except (FileCheckpointError, OSError):
        return {**evidence, "reason": "读取产物失败或文件不符合受控限制"}
    if data is None:
        return {**evidence, "reason": "产物文件不存在"}
    digest = _digest(data)
    if digest != row["written_hash"]:
        return {**evidence, "reason": "产物内容与确认写入的内容不一致"}
    # 存在性、编码、内容与哈希验证使用同一次读取的字节，不把原文复制到验收事件。
    if check["kind"] == "json":
        try:
            parsed = json.loads(data.decode("utf-8"), parse_constant=_reject_artifact_constant)
        except (ValueError, RecursionError):
            return {**evidence, "reason": "产物不是可解析的 UTF-8 JSON"}
        if check.get("fields") and (not isinstance(parsed, dict) or not set(check["fields"]).issubset(parsed)):
            return {**evidence, "reason": "JSON 产物缺少必需字段"}
    elif check["kind"] == "text":
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            return {**evidence, "reason": "产物不是 UTF-8 文本"}
        if check.get("contains", "") not in content:
            return {**evidence, "reason": "文本缺少声明内容"}

    # 只持久化引用和摘要，文件正文及解析出的值留在验收进程内。
    return {
        **evidence, "passed": True, "sha256": digest,
        "artifact_ref": f"file:{row['invocation_id']}",
    }


def _bound(execution: ExecutionStore, invocation_id: str, permissions: Permissions):
    invocation = execution.get_invocation(invocation_id)
    if invocation is None or invocation.tool_name not in {"Write", "Edit"}:
        raise FileCheckpointError("调用不存在或不是受控文件工具")
    if (
        invocation.final_input is None
        or invocation.input_hash != invocation.final_input.sha256
    ):
        raise FileCheckpointError("调用缺少有效的最终输入")
    tasks = TaskStore(execution.database)
    task = tasks.get_task(invocation.task_id)
    session = None if task is None else tasks.get_session(task.session_id)
    if (
        session is None
        or not Path(session.requested_cwd).is_absolute()
        or not Path(session.cwd).is_absolute()
        or Path(session.requested_cwd).absolute() != permissions.requested_project
        or Path(session.cwd).resolve() != permissions.project
    ):
        raise FileCheckpointError("文件调用不属于当前权限工作区")
    values = invocation.final_input.as_dict()
    target = _path(values["file_path"], permissions)
    protected = {
        execution.database.path,
        *(Path(str(execution.database.path) + suffix)
          for suffix in ("-wal", "-shm", "-journal")),
        Path(session.transcript_path).resolve(),
    }
    if target in protected:
        raise FileCheckpointError("不能通过受控文件工具覆盖当前任务库或转录")
    # 快照包含原始正文，读取权限不能因为获得写入许可而被扩大。
    if permissions.decide("Read", {"file_path": values["file_path"]}, True).verdict != "allow":
        raise FileCheckpointError("当前权限不允许读取目标及其快照")
    if permissions.denied(invocation.tool_name, values) is not None:
        raise FileCheckpointError("目标已被当前强制拒绝规则拦截")
    return invocation, task, target


def _event(connection, invocation: ToolInvocation, kind: str, **details) -> None:
    # 事件只保留引用和身份；备份字节不进入 outbox 或模型转录。
    append_event(
        connection,
        event_id=str(uuid.uuid4()),
        task_id=invocation.task_id,
        attempt_id=invocation.attempt_id,
        occurred_at=datetime.now(UTC),
        event_type=kind,
        payload=JsonObject(json.dumps(
            {"invocation_id": invocation.invocation_id,
             "input_hash": invocation.input_hash, **details},
            ensure_ascii=False,
        )),
    )


def _running(connection, running: ToolInvocation) -> None:
    row = connection.execute(
        "SELECT version, status, input_hash FROM tool_invocations WHERE invocation_id = ?",
        (running.invocation_id,),
    ).fetchone()
    if row is None or tuple(row) != (
        running.version, InvocationStatus.RUNNING.value, running.input_hash,
    ):
        raise FileCheckpointError("写入对应的运行身份已经变化")


def _replace(
    path: Path, expected: str | None, data: bytes | None, permissions: Permissions,
) -> None:
    # 检查与替换间没有 await；外部并发编辑须由调用方先停止。
    if _digest(_read(path, permissions)) != expected:
        raise FileCheckpointError("文件内容已变化，拒绝覆盖")
    if data is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".mo-write-", dir=path.parent)
    staging = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            os.chmod(staging, stat.S_IMODE(path.stat().st_mode))
        # 临时文件准备期间的变化也必须拒绝；不把新内容当成旧前置条件。
        if _digest(_read(path, permissions)) != expected:
            raise FileCheckpointError("文件内容已变化，拒绝替换")
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


def file_writer(execution: ExecutionStore, running: ToolInvocation, permissions: Permissions):
    """返回仅供本次内置工具调用使用的同步写入器。"""
    mode = permissions.mode

    def write(
        path: Path, text: str, create_parents: bool, source_text: str | None,
    ) -> None:
        try:
            current, task, target = _bound(execution, running.invocation_id, permissions)
            if (
                current != running or running.status != InvocationStatus.RUNNING
                or permissions.mode != mode or target != path
                or task.status.value not in {"queued", "running"}
            ):
                raise FileCheckpointError("文件写入的调用、权限或任务条件已经变化")
            # 仅首读时的超限可以直接拒绝；准备快照后的复读仍须保留核对事实。
            before = _read(target, permissions, size_error=_WriteSizeRefused)
            if source_text is not None:
                # Edit 的替换基于刚读取的文本；快照不能悄悄绑定另一版源内容。
                current_text = (
                    None if before is None else before.decode("utf-8")
                    .replace("\r\n", "\n").replace("\r", "\n")
                )
                if current_text != source_text:
                    raise FileCheckpointError("Edit 源文本在读取后已变化，拒绝写入")
            # 与原 write_text(newline=None) 的 UTF-8／平台换行行为保持一致。
            after = text.replace("\n", os.linesep).encode("utf-8")
            if len(after) > MAX_FILE_BYTES:
                raise _WriteSizeRefused("拟写内容超过 8 MiB，未写入")
            if not create_parents and not target.parent.is_dir():
                raise FileCheckpointError("编辑目标的父目录不存在")
            with execution.database.transaction() as connection:
                _running(connection, running)
                blocked = connection.execute(
                    "SELECT invocation_id FROM file_checkpoints "
                    "WHERE path = ? AND state IN ('prepared', 'restoring') LIMIT 1",
                    (str(target),),
                ).fetchone()
                if blocked:
                    raise FileCheckpointError(f"该文件存在未确认操作：{blocked[0]}")
                connection.execute(
                    "INSERT INTO file_checkpoints "
                    "(invocation_id, running_version, input_hash, path, before_bytes, "
                    "before_hash, expected_hash, size_bytes, state) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'prepared')",
                    (running.invocation_id, running.version, running.input_hash,
                     str(target), before, _digest(before), _digest(after), len(after)),
                )
                # 在提交清单前回读，确认保存的原始字节没有变化。
                saved = connection.execute(
                    "SELECT before_bytes FROM file_checkpoints WHERE invocation_id = ?",
                    (running.invocation_id,),
                ).fetchone()[0]
                if saved != before:
                    raise FileCheckpointError("原始字节未能完整保存")
                _event(connection, running, "file_checkpoint_prepared", path=str(target))
            # 快照和事件提交成功之后，才允许目录创建与文件替换。
            _replace(target, _digest(before), after, permissions)
            if _digest(_read(target, permissions)) != _digest(after):
                raise FileCheckpointError("实际写后内容与本次输出不一致")
            with execution.database.transaction() as connection:
                _running(connection, running)
                changed = connection.execute(
                    "UPDATE file_checkpoints SET state = 'written', written_hash = expected_hash, "
                    "written_at = ? WHERE invocation_id = ? AND state = 'prepared'",
                    (datetime.now(UTC).isoformat(), running.invocation_id),
                )
                if changed.rowcount != 1:
                    raise FileCheckpointError("写后身份提交条件已变化")
                _event(connection, running, "file_checkpoint_written")
        except _WriteSizeRefused:
            # 此时尚未登记快照或修改文件，交还内置工具按普通失败返回并落库。
            raise
        except Exception as error:
            # 包括文件／SQLite 失败：不返回虚假 ToolResult，不自动重跑或回退。
            raise FileCheckpointError(
                f"受控文件写入停止，须核对调用 {running.invocation_id}：{error}"
            ) from error

    return write


def _load(execution, invocation_id, session_id, task_id, permissions):
    invocation, task, path = _bound(execution, invocation_id, permissions)
    if task.task_id != task_id or task.session_id != session_id:
        raise FileCheckpointError("文件快照不属于指定任务及会话")
    values = invocation.final_input.as_dict()
    # 显式操作重新检查当前写权限；ask 必须先通过已有审批流程。
    for name, args in (
        (invocation.tool_name, values),
        ("Write", {"file_path": str(path)}),
    ):
        if permissions.decide(name, args, False).verdict != "allow":
            raise FileCheckpointError("当前权限未允许文件预览／回退，须先完成审批")
    with execution.database.read() as connection:
        row = connection.execute(
            "SELECT * FROM file_checkpoints WHERE invocation_id = ?", (invocation_id,),
        ).fetchone()
    if row is None or row["path"] != str(path) or row["input_hash"] != invocation.input_hash:
        raise FileCheckpointError("快照与调用的路径或输入身份不一致")
    result = execution.get_tool_result(invocation_id)
    version = row["running_version"] + int(result is not None)
    if invocation.version != version or _digest(row["before_bytes"]) != row["before_hash"]:
        raise FileCheckpointError("快照版本或原始字节身份损坏")
    if row["written_hash"] is not None and row["written_hash"] != row["expected_hash"]:
        raise FileCheckpointError("写后身份与预期输出不一致")
    return invocation, path, row, result


def preview_file_checkpoint(
    execution, invocation_id, *, session_id, task_id, permissions,
) -> dict:
    """只返回受权元数据；不把备份正文或任意备份路径交给模型。"""
    invocation, path, row, result = _load(
        execution, invocation_id, session_id, task_id, permissions,
    )
    with execution.database.read() as connection:
        later = connection.execute(
            "SELECT invocation_id FROM file_checkpoints "
            "WHERE path = ? AND seq > ? AND state != 'restored' ORDER BY seq DESC LIMIT 1",
            (str(path), row["seq"]),
        ).fetchone()
        start = connection.execute("SELECT MAX(seq) FROM task_events WHERE task_id=? AND "
            "event_type='file_restore_started' AND json_extract(payload_json,'$.invocation_id')=?",
            (task_id, invocation_id)).fetchone()[0]
    current_hash = _digest(_read(path, permissions))
    matches = row["written_hash"] is not None and current_hash == row["written_hash"]
    return {
        "invocation_id": invocation_id, "state": row["state"],
        "relative_path": path.relative_to(permissions.project).as_posix(),
        "existed_before": row["before_bytes"] is not None,
        "sha256": row["written_hash"], "size_bytes": row["size_bytes"],
        "result_ref": invocation.result_ref,
        "artifact_ref": (
            f"file:{invocation_id}" if result is not None
            and invocation.status == InvocationStatus.SUCCEEDED
            and row["written_hash"] is not None else None
        ),
        "generated_at": row["written_at"],
        "matches_current": matches,
        "matches_before": current_hash == row["before_hash"], "restore_started_seq": start,
        "can_restore": (
            row["state"] == "written" and result is not None
            and invocation.status == InvocationStatus.SUCCEEDED and matches and later is None
        ),
        "blocked_by": None if later is None else later[0],
    }


def reconcile_file_restore(execution, invocation_id, *, session_id, task_id, permissions,
                           started_seq, observed, note, actor, source):
    """显式人工判定中断的一次回退。只记录状态和依据，绝不触碰文件内容。"""
    if type(started_seq) is not int or started_seq <= 0 or observed not in {"written", "restored"} or not note.strip():
        raise FileCheckpointError("核对需要回退开始序号、人工确认的状态和现场依据")
    args = dict(session_id=session_id, task_id=task_id, permissions=permissions)
    invocation, path, row, result = _load(execution, invocation_id, session_id, task_id, permissions)
    if result is None or invocation.status != InvocationStatus.SUCCEEDED:
        raise FileCheckpointError("原写入没有确认结果，不能使用回退核对入口")
    with execution.database.transaction() as db:
        start = db.execute("SELECT MAX(seq) FROM task_events WHERE task_id=? AND "
            "event_type='file_restore_started' AND json_extract(payload_json,'$.invocation_id')=?",
            (task_id, invocation_id)).fetchone()[0]
        if start != started_seq:
            raise FileCheckpointError("回退尝试身份已变化，请重新预览")
        prior = db.execute("SELECT payload_json FROM task_events WHERE task_id=? AND event_type='file_restore_reconciled' "
            "AND json_extract(payload_json,'$.invocation_id')=? AND json_extract(payload_json,'$.started_seq')=?",
            (task_id, invocation_id, start)).fetchone()
        if prior is not None:
            saved = json.loads(prior[0])
            if (saved["observed"], saved["note"]) != (observed, note):
                raise FileCheckpointError("这次人工核对已经有另一结论")
        else:
            if row["state"] != "restoring" or db.execute(
                    "SELECT 1 FROM file_checkpoints WHERE path=? AND seq>? AND state!='restored'",
                    (str(path), row["seq"])).fetchone():
                raise FileCheckpointError("仅能核对最新且仍待确认的回退")
            expected = row["before_hash"] if observed == "restored" else row["written_hash"]
            if _digest(_read(path, permissions)) != expected:
                raise FileCheckpointError("文件当前内容与人工结论不符，保留待核对状态")
            if db.execute("UPDATE file_checkpoints SET state=? WHERE invocation_id=? AND state='restoring'",
                          (observed, invocation_id)).rowcount != 1:
                raise FileCheckpointError("文件回退状态已变化")
            _event(db, invocation, "file_restore_reconciled", observed=observed, note=note, actor=actor,
                   source=source, started_seq=started_seq)
    return preview_file_checkpoint(execution, invocation_id, **args)


def rewind_file_selection(execution, invocation_ids, *, session_id, task_id, permissions, restore=False):
    """同一任务的显式选择按写入逆序逐个提交；重试跳过已完成项。"""
    if not invocation_ids or len(set(invocation_ids)) != len(invocation_ids):
        raise FileCheckpointError("请选择不重复的受控写入调用")
    args = dict(session_id=session_id, task_id=task_id, permissions=permissions)
    with execution.database.read() as db:
        order = [r[0] for r in db.execute("SELECT f.invocation_id FROM file_checkpoints f "
            "JOIN tool_invocations i USING(invocation_id) WHERE i.task_id=? ORDER BY f.seq DESC", (task_id,))
                 if r[0] in invocation_ids]
    if len(order) != len(invocation_ids):
        raise FileCheckpointError("所选快照不完整或不属于此任务")
    # 写入前核验每一项归属和权限。更晚的同路径操作也在清单时，旧项会在实际轮到时再核验哈希。
    items = [preview_file_checkpoint(execution, i, **args) for i in order]
    if not restore:
        return items
    for item in items:
        if item["state"] == "restored":
            continue
        if item["state"] != "written" or (not item["can_restore"] and item["blocked_by"] not in order):
            raise FileCheckpointError(f"所选文件存在冲突或未确认状态：{item['invocation_id']}，请预览核对")
    return [item if item["state"] == "restored" else rewind_file_checkpoint(execution, item["invocation_id"], **args)
            for item in items]


def rewind_file_checkpoint(
    execution, invocation_id, *, session_id, task_id, permissions,
) -> dict:
    """调用方确认原执行者已停后显式调用；一次处理一个文件操作。"""
    invocation, path, row, result = _load(
        execution, invocation_id, session_id, task_id, permissions,
    )
    try:
        if row["state"] == "restored":
            return preview_file_checkpoint(
                execution, invocation_id, session_id=session_id,
                task_id=task_id, permissions=permissions,
            )
        if (
            row["state"] != "written" or result is None
            or invocation.status != InvocationStatus.SUCCEEDED
            or row["written_hash"] is None
        ):
            raise FileCheckpointError("文件或工具结果未确认，不能回退")
        if _digest(_read(path, permissions)) != row["written_hash"]:
            raise FileCheckpointError("文件后来已被修改，拒绝回退")
        with execution.database.transaction() as connection:
            latest = connection.execute(
                "SELECT invocation_id FROM file_checkpoints "
                "WHERE path = ? AND state != 'restored' ORDER BY seq DESC LIMIT 1",
                (str(path),),
            ).fetchone()
            if latest is None or latest[0] != invocation_id:
                raise FileCheckpointError("同一文件必须先回退后来的操作")
            changed = connection.execute(
                "UPDATE file_checkpoints SET state = 'restoring' "
                "WHERE invocation_id = ? AND state = 'written'",
                (invocation_id,),
            )
            if changed.rowcount != 1:
                raise FileCheckpointError("该回退已开始或状态已经变化")
            _event(connection, invocation, "file_restore_started")
        # 不存在用 None 表示；只删除仍匹配本次写后哈希的生成文件。
        _replace(path, row["written_hash"], row["before_bytes"], permissions)
        if _digest(_read(path, permissions)) != row["before_hash"]:
            raise FileCheckpointError("回退后的实际字节未能确认")
        with execution.database.transaction() as connection:
            changed = connection.execute(
                "UPDATE file_checkpoints SET state = 'restored' "
                "WHERE invocation_id = ? AND state = 'restoring'", (invocation_id,),
            )
            if changed.rowcount != 1:
                raise FileCheckpointError("回退完成记录未提交")
            _event(connection, invocation, "file_restore_completed")
    except Exception as error:
        # 冲突保留 written；已开始但未确认则保留 restoring，均保留原字节。
        try:
            with execution.database.transaction() as connection:
                _event(connection, invocation, "file_restore_failed", error=str(error))
        except Exception as audit_error:
            error.add_note(f"回退失败记录也未提交：{audit_error}")
        raise FileCheckpointError(
            f"文件回退停止，须核对调用 {invocation_id}：{error}"
        ) from error
    return preview_file_checkpoint(
        execution, invocation_id, session_id=session_id,
        task_id=task_id, permissions=permissions,
    )
