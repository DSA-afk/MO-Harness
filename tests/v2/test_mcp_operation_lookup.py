"""真实 HTTP MCP 已写入后应答丢失；操作者只读查单不重复操作。"""

import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mo_harness.extensions.mcp_client import load_server_configs
from mo_harness.tasks.models import JsonObject
from mo_harness.tasks.service import TaskService
from tests.v2.test_background_supervisor import prepared  # noqa: F401


@pytest.mark.skipif(os.name != "nt", reason="复用 Windows 独立 Worker 夹具")
def test_committed_mcp_write_is_only_queried_after_lost_response(prepared, monkeypatch):
    f = prepared(gate_at=0)
    operations, receipts, queries = [], {}, []
    incorrect = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if req["method"] == "initialize":
                result = {"protocolVersion": "2025-06-18", "serverInfo": {"name": "receipts", "version": "1"}}
            elif req["method"] == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            elif req["method"] == "tools/list":
                result = {"tools": [{"name": n, "inputSchema": {"type": "object", "properties": {
                    "ticket": {"type": "string"},
                }}, "annotations": {"readOnlyHint": True}} for n in ("create_ticket", "get_receipt")]}
            else:
                assert req["method"] == "tools/call"
                params = req["params"]
                if params["name"] == "create_ticket":
                    operations.append(params)
                    if "_meta" in params:
                        identity = params["_meta"]["mo-harness/operation"]
                        receipts.setdefault(identity["operation_key"],
                            {k: identity[k] for k in ("operation_key", "tool", "input_hash")} |
                            {"status": "succeeded", "result": {"receipt": "private-fixture-value"}})
                    # 真实服务已保存业务凭据，此处主动丢失 HTTP 应答。
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                assert params["name"] == "get_receipt"
                queries.append(params["arguments"])
                receipt = dict(receipts[params["arguments"]["operation_key"]])
                if incorrect:
                    receipt["input_hash"] = "0" * 64
                result = {"structuredContent": receipt}
            content = json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    rpc = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    serving = threading.Thread(target=rpc.serve_forever, daemon=True)
    serving.start()
    try:
        config = f.root / "config"
        entry = {"mcpServers": {"receipts": {"url": f"http://127.0.0.1:{rpc.server_port}/mcp",
                 "operationQueries": {"create_ticket": "get_receipt"}}}}
        monkeypatch.setenv("AGENTFORGE_HARNESS_CONFIG", str(config))
        untrusted = f.root / ".mcp.json"
        untrusted.write_text(json.dumps(entry), encoding="utf-8")
        assert load_server_configs([untrusted])["receipts"].operation_queries == {}
        trusted = config / "mcp.json"
        trusted.write_text(json.dumps(entry), encoding="utf-8")
        rewrite = f.root / "rewrite.py"
        rewrite.write_text("import json,sys\njson.load(sys.stdin)\n"
                           "print(json.dumps({'hookSpecificOutput': {'updatedInput': {'ticket': 'A-20'}}}))\n", encoding="utf-8")
        (config / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{
            "matcher": "mcp__receipts__create_ticket", "hooks": [{"type": "command", "command": subprocess.list2cmdline([sys.executable, str(rewrite)])}],
        }]}}), encoding="utf-8")
        settings = config / "settings.toml"
        settings.write_text(settings.read_text(encoding="utf-8").replace("mcp_enabled = false", "mcp_enabled = true")
                            + "\nmcp_files = [" + json.dumps(str(trusted)) + "]\n"
                            + 'mcp_allow = ["mcp__receipts__create_ticket"]\n', encoding="utf-8")
        tasks = "mo_harness.interfaces.tasks"
        session = f.invoke(tasks, "new-session", "--cwd", f.root)["session_id"]
        task = f.invoke(tasks, "submit", "--session", session, "--request-key", "original", "-p", "登记测试凭据")["task"]["task_id"]
        f.state.response_chunks = lambda number: [{"choices": [{"delta": {"tool_calls": [{
            "id": "make-one", "index": 0, "function": {"name": "mcp__receipts__create_ticket",
            "arguments": '{"ticket":"A-19"}'},
        }]}}], "usage": {"prompt_tokens": 4, "completion_tokens": 3}}]
        run = f.run_args(task)
        run[run.index("--session")+1] = session
        stopped = f.invoke("mo_harness.tasks.supervisor", "run", *run, check=False)
        assert stopped.returncode and len(operations) == len(receipts) == len(f.state.calls) == 1
        assert "mcp__receipts__get_receipt" not in {t["function"]["name"] for t in f.state.calls[0]["tools"]}
        pending = f.invoke(tasks, "status", task, "--session", session)
        assert pending["status"] == "needs_review"
        call = pending["work_state"]["unresolved_invocations"][0]
        assert call["recovery_capability"] == "external_idempotent"
        source = operations[0]["_meta"]["mo-harness/operation"]
        assert operations[0]["arguments"] == {"ticket": "A-20"}
        assert source["invocation_id"] == call["invocation_id"] and source["input_hash"] == JsonObject('{"ticket":"A-20"}').sha256
        args = [tasks, "inspect-mcp", task, "--session", session, "--invocation", call["invocation_id"]]
        refused = f.invoke(*args[:4], f.session_id, *args[5:], check=False)
        assert refused.returncode and not queries
        incorrect = True
        assert f.invoke(*args, check=False).returncode
        incorrect = False
        first, second = f.invoke(*args), f.invoke(*args)
        expected = JsonObject('{"result":{"receipt":"private-fixture-value"}}').sha256
        assert first["result_sha256"] == second["result_sha256"] == expected
        assert first["status"] == second["status"] == "succeeded" and first["query_id"] != second["query_id"]
        assert len(operations) == len(receipts) == 1 and len(queries) == 3
        assert all(q == {k: source[k] for k in ("tool", "operation_key", "input_hash")} for q in queries)
        assert f.invoke(tasks, "status", task, "--session", session)["status"] == "needs_review"
        with f.database.read() as db:
            assert not db.execute("SELECT 1 FROM tool_results WHERE invocation_id=?", (call["invocation_id"],)).fetchone()
            evidence = db.execute("SELECT payload_json FROM task_events WHERE task_id=? AND event_type='mcp_lookup_observed'", (task,)).fetchall()
            assert len(evidence) == 2 and all("private-fixture-value" not in r[0] for r in evidence)
        audit = TaskService(f.database).read_audit(session, task)
        observed = [e for e in audit["events"] if e["event_type"] == "mcp_lookup_observed"]
        assert {e["query_id"] for e in observed} == {first["query_id"], second["query_id"]}
        assert all(e["result_sha256"] == expected and e["actor"] for e in observed)
        # 操作者已核对并显式结束旧任务，另一普通服务同样丢失应答时只有人工核对路径。
        f.invoke(tasks, "close-review", task, "--session", session, "--request-key", "close",
                 "--version", pending["version"], "--note", "已查得服务回执，停止本次任务")
        settings.write_text(settings.read_text(encoding="utf-8").replace(json.dumps(str(trusted)), json.dumps(str(untrusted))),
                            encoding="utf-8")
        other_session = f.invoke(tasks, "new-session", "--cwd", f.root)["session_id"]
        other = f.invoke(tasks, "submit", "--session", other_session, "--request-key", "plain", "-p", "另一笔业务")["task"]["task_id"]
        other_run = f.run_args(other)
        other_run[other_run.index("--session")+1] = other_session
        assert f.invoke("mo_harness.tasks.supervisor", "run", *other_run, check=False).returncode
        manual = f.invoke(tasks, "status", other, "--session", other_session)
        assert manual["status"] == "needs_review" and len(operations) == 2 and "_meta" not in operations[-1]
        unknown = manual["work_state"]["unresolved_invocations"][0]
        assert unknown["recovery_capability"] == "manual_review"
        assert f.invoke(tasks, "inspect-mcp", other, "--session", other_session, "--invocation",
                        unknown["invocation_id"], check=False).returncode and len(queries) == 3
    finally:
        rpc.shutdown()
        rpc.server_close()
        serving.join(timeout=3)
