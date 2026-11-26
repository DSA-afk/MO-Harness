"""工作流定义、阶段尝试与普通后台任务共用一份 SQLite。"""

from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import UTC, datetime

from mo_harness.storage.task_store import TaskStoreError
from mo_harness.tasks.service import TaskService


class _StageTransaction:
    """TaskService 的登记、查归属与入队复用外层连接，只由外层提交。"""

    def __init__(self, connection):
        self.connection = connection

    def read(self):
        return nullcontext(self.connection)

    transaction = read


def definition(db, run_id, session_id):
    with db.read() as connection:
        row = connection.execute(
            "SELECT r.*, v.definition_json FROM workflow_runs r JOIN workflow_revisions v "
            "ON v.run_id=r.run_id AND v.revision=r.current_revision "
            "WHERE r.run_id=? AND r.session_id=?", (run_id, session_id),
        ).fetchone()
        if row is None:
            raise TaskStoreError("指定会话中没有该工作流运行")
        return dict(row)


def create(db, run_id, session_id, spec):
    TaskService(db).get_profile(session_id)
    with db.transaction() as connection:
        row = connection.execute(
            "SELECT r.session_id, v.definition_json FROM workflow_runs r JOIN workflow_revisions v "
            "ON v.run_id=r.run_id AND v.revision=1 WHERE r.run_id=?", (run_id,),
        ).fetchone()
        if row is not None:
            if row["session_id"] != session_id or row["definition_json"] != spec.text:
                raise TaskStoreError("工作流运行 ID 已绑定不同提交")
            return
        connection.execute("INSERT INTO workflow_runs VALUES(?,?,1,'ready',?)",
                           (run_id, session_id, datetime.now(UTC).isoformat()))
        connection.execute("INSERT INTO workflow_revisions VALUES(?,1,?)", (run_id, spec.text))


def revise(db, run, spec):
    if spec.text == run["definition_json"]:
        return run["current_revision"]
    # 当前定义只能在运行锁内更换；有未收敛阶段时，保留其旧定义供核对。
    with db.transaction() as connection:
        active = connection.execute(
            "SELECT t.task_id FROM workflow_stages w JOIN tasks t USING(task_id) "
            "WHERE w.run_id=? AND (t.status IN ('queued','running','waiting_children',"
            "'waiting_approval','recovering','needs_review') OR EXISTS "
            "(SELECT 1 FROM background_runs b WHERE b.task_id=t.task_id AND b.finished_at IS NULL)) LIMIT 1",
            (run["run_id"],),
        ).fetchone()
        if active:
            raise TaskStoreError(f"修改定义前请先收敛现有阶段任务 {active['task_id']}")
        revision = run["current_revision"] + 1
        connection.execute("INSERT INTO workflow_revisions VALUES(?,?,?)",
                           (run["run_id"], revision, spec.text))
        connection.execute("UPDATE workflow_runs SET current_revision=?, status='ready' WHERE run_id=?",
                           (revision, run["run_id"]))
        return revision


def stages(db, run_id):
    with db.read() as connection:
        rows = connection.execute(
            "SELECT w.*, t.session_id, t.status AS task_status FROM workflow_stages w "
            "JOIN tasks t USING(task_id) WHERE run_id=? ORDER BY generation", (run_id,),
        )
        # 历代尝试保存在数据库；调度和状态查询只看各阶段最后一次。
        return {row["stage_id"]: dict(row) for row in rows}


def enqueue(db, run_id, revision, stage, profile, signature, deps, goal):
    with db.transaction() as connection:
        service = TaskService(_StageTransaction(connection))
        session = service.create_session(profile)
        generation = connection.execute(
            "SELECT COALESCE(MAX(generation),0)+1 FROM workflow_stages WHERE run_id=? AND stage_id=?",
            (run_id, stage["id"]),
        ).fetchone()[0]
        task = service.submit(
            session.session_id, goal, request_key=f"{run_id}/{stage['id']}/{generation}",
            json_artifact_path=stage["artifact"],
        ).task
        connection.execute(
            "INSERT INTO workflow_stages(run_id,stage_id,generation,revision,signature,"
            "dependencies_json,task_id) VALUES(?,?,?,?,?,?,?)",
            (run_id, stage["id"], generation, revision, signature,
             json.dumps(deps, ensure_ascii=False), task.task_id),
        )


def save_output(db, row, output):
    encoded = json.dumps(output, ensure_ascii=False, sort_keys=True)
    if row["output_json"] is None:
        with db.transaction() as connection:
            connection.execute("UPDATE workflow_stages SET output_json=? WHERE task_id=? AND output_json IS NULL",
                               (encoded, row["task_id"]))
    elif json.loads(row["output_json"]) != output:
        raise TaskStoreError("阶段输出与已提交的验收凭证冲突")
    return encoded


def set_status(db, run_id, status):
    with db.transaction() as connection:
        connection.execute("UPDATE workflow_runs SET status=? WHERE run_id=?", (status, run_id))


def pairing(connection, task_id):
    return connection.execute("SELECT slot,peer_id FROM workflow_pairs WHERE task_id=?", (task_id,)).fetchone()


def enqueue_pair(db, run_id, revision, pair):
    # 两个独立会话、任务、阶段和允许占用的槽位在同一事务可见，外部领取者不会抢到未绑定的任务。
    with db.transaction() as connection:
        transaction = _StageTransaction(connection)
        if connection.execute("SELECT 1 FROM background_runs WHERE finished_at IS NULL").fetchone():
            raise TaskStoreError("已有活动或待核对槽位，不能启动并发组")
        for item in pair:
            enqueue(transaction, run_id, revision, *item)
        rows = stages(transaction, run_id)
        left, right = [rows[item[0]["id"]] for item in pair]
        connection.executemany("INSERT INTO workflow_pairs VALUES(?,?,?)", [
            (left["task_id"], right["task_id"], 0), (right["task_id"], left["task_id"], 1),
        ])
        return left, right


def pair_scope(connection, task_id):
    row = connection.execute(
        "SELECT w.stage_id,w.dependencies_json,r.definition_json FROM workflow_stages w "
        "JOIN workflow_revisions r USING(run_id,revision) WHERE w.task_id=?", (task_id,),
    ).fetchone()
    stage = next(s for s in json.loads(row["definition_json"])["stages"] if s["id"] == row["stage_id"])
    deps = json.loads(row["dependencies_json"]).values()
    # 成对阶段仅能读取声明输入、依赖以及自己的待覆盖文件，写入限于各自唯一的产物。
    output = stage["artifact"].replace("\\", "/")
    inputs = [s.replace("\\", "/") for s in stage.get("input_files", [])]
    return {"read": {output, *inputs, *(dep["path"] for dep in deps)}, "write": {output}}
