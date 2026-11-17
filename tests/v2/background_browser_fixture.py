"""仅供本批真实浏览器验证的本机服务，所有业务产物均位于独立临时目录。"""

import argparse
import json
import os
import socket
import sqlite3
import threading
import time
from pathlib import Path

import uvicorn

from mo_harness.config import load_models, load_settings
from mo_harness.interfaces.web.server import create_app
from mo_harness.providers.client import OpenAICompatProvider
from mo_harness.runtime.loop import Session
from mo_harness.storage.worker_store import request_cancel
from mo_harness.storage.database import Database, DatabaseError
from tests.v2.test_background_supervisor import prepared


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--page-enable", action="store_true", help="验证默认任务库由页面明确启用")
    args = parser.parse_args()
    root = args.root.resolve()
    # 只使用此次新目录，拒绝复用或删除已有测试数据。
    root.mkdir(parents=True, exist_ok=False)
    for name, value in {
        "AGENTFORGE_HARNESS_CONFIG": str(root / "config"),
        "AGENTFORGE_WORKSPACE": str(root),
        "AGENTFORGE_SESSIONS_DIR": str(root / "sessions"),
        "MO_PROCESS_FIXTURE_KEY": "fixture-only",
        "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "NO_PROXY": "127.0.0.1,localhost",
    }.items():
        os.environ[name] = value
    os.chdir(root)
    fixture = prepared.__wrapped__(root)
    f = next(fixture)(permission_mode="default")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = listener.getsockname()[1]
    models = load_models()
    session = Session(
        cwd=root, model=models["process-fixture"],
        provider=OpenAICompatProvider(), settings=load_settings(),
        hook_settings=[], models=models,
    )
    observed_db = Database(root / ".local" / "tasks.db") if args.page_enable else f.database
    app = create_app(session, models, "browser-fixture", port,
                     task_db=None if args.page_enable else f.database.path)
    web = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
    stopped = threading.Event()

    # 以下测试控制接口只装入本夹具进程，不修改业务模块或生产路由。
    @app.get("/__test__/state")
    def state():
        tasks, runs = [], []
        if observed_db.path.exists():
            with observed_db.read() as connection:
                tasks = [dict(row) for row in connection.execute(
                    "SELECT task_id, session_id, goal, status FROM tasks ORDER BY created_at",
                )]
                runs = [dict(row) for row in connection.execute(
                    "SELECT task_id, requests_used, tokens_charged, finished_at FROM background_runs",
                )]
        result = root / "result.txt"
        return {"tasks": tasks, "runs": runs, "model_requests": len(f.state.calls),
                "result": result.read_text(encoding="utf-8") if result.exists() else None}

    @app.post("/__test__/release")
    def release():
        f.state.release.set()
        return {"released": True}

    @app.post("/__test__/gate-next")
    def gate_next():
        f.state.entered.clear()
        f.state.release.clear()
        f.state.gate_at = len(f.state.calls) + 1
        return {"gate_at": f.state.gate_at}

    @app.post("/__test__/stop")
    def stop():
        web.should_exit = True
        return {"stopping": True}

    def watch():
        captured = set()
        while not stopped.wait(0.1):
            # 页面模式在启用前没有数据库，初始化事务提交前暂不观察执行行。
            if not observed_db.path.exists():
                continue
            try:
                with observed_db.read() as connection:
                    value = connection.execute("SELECT * FROM background_runs ORDER BY rowid DESC LIMIT 1").fetchone()
                    row = dict(value) if value else None
            except (DatabaseError, sqlite3.Error):
                continue
            if row and row["finished_at"] is None and row["token"] not in captured:
                # 受控请求尚在阻塞时持有实际 Worker 句柄，失败退出时由既有夹具收回。
                f.capture(row["pid"])
                captured.add(row["token"])

    watching = threading.Thread(target=watch, daemon=True)
    watching.start()
    print(json.dumps({"url": f"http://127.0.0.1:{port}/#token=browser-fixture",
                      "root": str(root)}, ensure_ascii=False), flush=True)
    try:
        web.run(sockets=[listener])
    finally:
        stopped.set()
        watching.join(timeout=2)
        # 只取消本次临时库内的在途任务；释放受控响应，再交给原夹具收尾。
        pending = []
        if observed_db.path.exists():
            with observed_db.read() as connection:
                pending = connection.execute(
                    "SELECT session_id, task_id FROM tasks WHERE status IN ('queued', 'running')",
                ).fetchall()
        for row in pending:
            request_cancel(observed_db, row["session_id"], row["task_id"], "browser-cleanup")
        f.state.release.set()
        fixture.close()
        listener.close()


if __name__ == "__main__":
    main()
