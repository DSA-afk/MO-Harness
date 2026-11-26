"""从同一任务的已提交计划、步骤、工具结果和审批构造可恢复的工作视图。"""

from mo_harness.storage.task_store import _load_steps
from mo_harness.tasks.models import ContractError, JsonObject


def read_work_state(db, task_id):
    """在调用方核对会话归属后的同一读事务内读取；不触发任何工具或 Hook。"""
    task = db.execute("SELECT plan FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    if task is None:
        raise ContractError("任务不存在")
    steps = [{"step_id": s.step_id, "description": s.description, "status": s.status.value,
              "depends_on": list(s.depends_on), "evidence_refs": list(s.evidence_refs),
              "version": s.version} for s in _load_steps(db, task_id)]
    # 用任务内单调的结果提交序号排序，跨尝试及同时间戳都取最后一次成功返回。
    # 失败的 TodoWrite 不覆盖旧清单；正在执行或没有结果的调用没有恢复资格。
    changes = db.execute(
        """WITH confirmed AS (
          SELECT i.tool_name, i.final_input_json, i.input_hash, i.attempt_id, r.result_ref,
                 row_number() OVER (PARTITION BY i.tool_name ORDER BY e.seq DESC) AS position
          FROM task_events e JOIN tool_results r ON r.result_ref=json_extract(e.payload_json,'$.result_ref')
          JOIN tool_invocations i ON i.invocation_id=r.invocation_id AND i.result_ref=r.result_ref
          WHERE e.task_id=? AND i.task_id=e.task_id AND i.attempt_id=e.attempt_id
            AND e.event_type='tool_result_saved' AND i.status='succeeded' AND r.is_error=0
            AND i.input_hash=r.input_hash AND i.tool_name IN ('TodoWrite','ExitPlanMode')
        ) SELECT * FROM confirmed WHERE position=1""", (task_id,),
    )
    session = {}
    for row in changes:
        final = JsonObject(row["final_input_json"])
        if final.sha256 != row["input_hash"]:
            raise ContractError("已确认计划或待办的最终输入哈希不一致")
        field = "todos" if row["tool_name"] == "TodoWrite" else "plan"
        value = final.as_dict()[field]
        session[field] = {"value": value, "result_ref": row["result_ref"], "attempt_id": row["attempt_id"]}
    unresolved = [dict(r) for r in db.execute(
        "SELECT invocation_id,logical_operation_id,tool_name,recovery_capability,status,attempt_id "
        "FROM tool_invocations WHERE task_id=? "
        "AND status IN ('proposed','authorized','running','unknown') ORDER BY created_at,invocation_id", (task_id,)
    )]
    # 工作视图只包含当前任务；两类未回答请求都须排除已经用事件明确失效的审批。
    approvals = [r[0] for r in db.execute(
        "SELECT a.approval_id FROM approval_requests a JOIN tool_invocations i USING(invocation_id) "
        "WHERE i.task_id=? AND a.completed_at IS NULL AND NOT EXISTS "
        "(SELECT 1 FROM task_events e WHERE e.task_id=i.task_id AND e.event_type='tool_approval_invalidated' "
        "AND json_extract(e.payload_json,'$.approval_id')=a.approval_id) ORDER BY a.approval_id", (task_id,)
    )]
    pending_effects = [dict(r) for r in db.execute(
        "SELECT i.invocation_id AS invocation_id,'PostToolUse' AS kind,'awaiting_return' AS status FROM posttool_runs p "
        "JOIN tool_invocations i USING(invocation_id) WHERE i.task_id=? AND p.completed_at IS NULL "
        "UNION ALL SELECT i.invocation_id,'file_checkpoint',f.state FROM file_checkpoints f "
        "JOIN tool_invocations i USING(invocation_id) WHERE i.task_id=? AND f.state IN ('prepared','restoring') "
        "ORDER BY invocation_id,kind", (task_id, task_id)
    )]
    return {"plan": task["plan"], "steps": steps, "session": session,
            "unresolved_invocations": unresolved, "unconfirmed_effects": pending_effects, "pending_approvals": approvals}
