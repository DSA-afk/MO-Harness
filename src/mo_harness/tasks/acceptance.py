"""用户提交的验收条件与逐项核验。不从模型回复中取得执行许可。"""

from __future__ import annotations

import json
from pathlib import PurePosixPath, PureWindowsPath
import re

from mo_harness.runtime.file_checkpoints import verify_artifact, verify_json_artifact
from mo_harness.tasks.models import ContractError, JsonObject


def normalize_spec(spec: dict) -> JsonObject:
    # 限制检查数量、字符串及字段；相同请求键的规范化结果参与同一个提交签名。
    if not isinstance(spec, dict) or spec.keys() != {"checks"} or not isinstance(spec["checks"], list):
        raise ContractError("acceptance_spec 必须包含 checks 数组")
    if not 1 <= len(spec["checks"]) <= 32:
        raise ContractError("验收项数量须在 1 到 32 之间")
    checks = []
    seen = set()
    fields = {"file": {"path"}, "json": {"path", "fields"}, "text": {"path", "contains"},
              "child": {"goal"}, "command": {"sha256"}}
    for item in spec["checks"]:
        if not isinstance(item, dict):
            raise ContractError("验收项必须是对象")
        name, kind, required = item.get("id"), item.get("kind"), item.get("required", True)
        if (not isinstance(name, str) or not re.fullmatch(r"[\w.-]{1,64}", name) or name in seen
                or not isinstance(kind, str) or kind not in fields or type(required) is not bool
                or item.keys() - ({"id", "kind", "required"} | fields[kind])):
            raise ContractError("验收项的 ID、类型、必需标志或参数无效")
        seen.add(name)
        check = {**item, "required": required}
        if "path" in fields[kind]:
            raw = item.get("path")
            if not isinstance(raw, str) or not 0 < len(raw) <= 512:
                raise ContractError("产物路径不能为空或过长")
            path = PurePosixPath(raw.replace("\\", "/"))
            windows = PureWindowsPath(raw)
            if (not path.parts or path.is_absolute() or windows.drive or ".." in path.parts or ":" in raw
                    or any(ord(ch) < 32 for ch in raw) or windows.is_reserved()):
                raise ContractError("验收路径须为工作区内的相对文件路径")
            check["path"] = path.as_posix()
        if "fields" in item and (not isinstance(item["fields"], list) or len(item["fields"]) > 32
                or any(not isinstance(f, str) or not 0 < len(f) <= 128 for f in item["fields"])):
            raise ContractError("JSON 字段列表无效")
        if "contains" in item and (not isinstance(item["contains"], str) or not 0 < len(item["contains"]) <= 1024):
            raise ContractError("文本验收内容不能为空或过长")
        if kind == "child" and (not isinstance(item.get("goal"), str) or not 0 < len(item["goal"].strip()) <= 1024):
            raise ContractError("子任务验收需要明确的直接子目标")
        if kind == "command" and (not isinstance(item.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", item["sha256"])):
            raise ContractError("验证命令只接受已配置完成 Hook 命令的 SHA-256")
        checks.append(check)
    if not any(check["required"] for check in checks):
        raise ContractError("至少需要一项必需验收条件")
    return JsonObject(json.dumps({"checks": checks}, ensure_ascii=False))


def verify_acceptance(connection, task_id, attempt_id, legacy_path, spec, permissions, *, preview=False):
    if spec is None:
        return verify_json_artifact(connection, task_id, attempt_id, legacy_path, permissions)
    results = []
    for check in spec["checks"]:
        kind = check["kind"]
        if kind in {"file", "text", "json"}:
            evidence = verify_artifact(connection, task_id, attempt_id, check, permissions)
        elif kind == "child":
            # 明确目标匹配直属子任务及已配对的原 Task 结果。重复的同名子任务须全部通过。
            rows = connection.execute(
                "SELECT c.task_id, c.session_id, c.status, r.content, end.attempt_id FROM tasks c LEFT JOIN tool_invocations i "
                "ON c.task_id = 'review-' || i.invocation_id AND i.task_id = c.parent_task_id "
                "LEFT JOIN tool_results r ON r.invocation_id = i.invocation_id AND r.result_ref = i.result_ref "
                "LEFT JOIN task_events end ON end.task_id = c.task_id AND end.event_type = 'managed_child_result_saved' "
                "AND json_extract(end.payload_json,'$.result_ref') = r.result_ref "
                "WHERE c.parent_task_id = ? AND c.goal = ? ORDER BY c.task_id", (task_id, check["goal"]),
            ).fetchall()
            evidence = {"passed": bool(rows), "task_ids": [row["task_id"] for row in rows]}
            for row in rows:
                data = json.loads(row["content"]) if row["content"] else {}
                if (row["status"] != "succeeded" or not row["attempt_id"] or data.get("status") != "succeeded"
                        or data.get("child_session_id") != row["session_id"] or data.get("unresolved") != []):
                    evidence["passed"] = False
                    break
                # 即使子 Worker 的历史终态为成功，父验收仍须按当前 Read 权限核对原引用的实际文件。
                for ref in data["artifact_refs"]:
                    actual = verify_artifact(connection, row["task_id"], row["attempt_id"],
                                             {"kind": "json", "path": ref["path"]}, permissions)
                    if not actual["passed"] or actual["artifact_ref"] != ref["ref"] or actual["sha256"] != ref["sha256"]:
                        evidence.update(passed=False, reason="子任务交付的产物引用已失效")
                        break
            if not evidence["passed"]:
                evidence.setdefault("reason", "直接子任务缺失、尚未成功或仍有未决事项")
        else:
            # 预检不能启动命令；完成时只消费此次尝试中受信任 Hook 确认返回的退出状态。
            rows = connection.execute(
                "SELECT event_id, json_extract(payload_json, '$.exit_code') AS code FROM task_events "
                "WHERE task_id = ? AND attempt_id = ? AND event_type = 'background_hook_returned' "
                "AND json_extract(payload_json, '$.event') = 'before_task_complete' "
                "AND json_extract(payload_json, '$.command_sha256') = ?", (task_id, attempt_id, check["sha256"]),
            ).fetchall()
            evidence = {"passed": preview or (bool(rows) and all(row["code"] == 0 for row in rows)),
                        "event_ids": [row["event_id"] for row in rows]}
            if preview:
                evidence.update(passed=None, pending=True)
            elif not evidence["passed"]:
                evidence["reason"] = "指定验证命令没有受信任的成功执行记录"
        results.append({"id": check["id"], "kind": kind, "required": check["required"], **evidence})
    failures = [item["id"] for item in results if item["required"] and item["passed"] is False]
    evidence = {"passed": not failures, "checks": results}
    if failures:
        evidence["reason"] = "必需检查失败：" + "、".join(failures)
    return evidence
