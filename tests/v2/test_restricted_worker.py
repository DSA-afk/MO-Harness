"""Linux 实际命名空间中从建库到模型工具与程序验收。可独立用 unittest 运行。"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(sys.platform == "linux", "需要 Linux 用户命名空间")
class RestrictedWorker(unittest.TestCase):
    def test_supervised_request_has_only_model_relay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "private"
            key = "fixture-credential"
            calls = []

            class Model(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_POST(self):
                    body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                    calls.append((self.path, self.headers.get("authorization"), body))
                    delta = {"content":"namespace-complete"}
                    if len(calls) == 1:
                        delta = {"tool_calls":[{"index":0,"id":"read-host","function":{
                            "name":"Read","arguments":json.dumps({"file_path":str(root/"host-only.txt")})}}]}
                    chunk = {"choices":[{"delta":delta}], "usage":{"prompt_tokens":20, "completion_tokens":5}}
                    self.send_response(200)
                    self.send_header("Content-Type","text/event-stream")
                    self.end_headers()
                    self.wfile.write(("data: "+json.dumps(chunk)+"\n\ndata: [DONE]\n\n").encode())

            server = ThreadingHTTPServer(("127.0.0.1",0),Model)
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            config = root/"config"
            config.mkdir()
            (config/"models.toml").write_text(
                f'[models.fixture]\nbase_url="http://127.0.0.1:{server.server_port}/v1"\nkey_env="TEST_RELAY_KEY"\n')
            (root/"host-only.txt").write_text("private-host-canary")
            def run(*args):
                p = subprocess.run([sys.executable,"-B","-m","mo_harness.tasks.restricted",
                                    "--state",str(state),"--model","fixture",*args],
                                   capture_output=True,text=True,timeout=30)
                if p.returncode:
                    logs = list((state/"state/tasks.db.logs").glob("worker*.log"))
                    diagnostic = logs[-1].read_text() if logs else ""
                    self.fail(p.stderr + p.stdout + diagnostic)
                return json.loads(p.stdout)
            try:
                with patch.dict(os.environ, {"AGENTFORGE_HARNESS_CONFIG":str(config),"TEST_RELAY_KEY":key}):
                    run("tasks","init")
                    session = run("tasks","new-session","--cwd","/work")["session_id"]
                    task = run("tasks","submit","--session",session,"--request-key","one","-p","读取可见目录后回复")["task"]["task_id"]
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        future = pool.submit(run,"supervise","run",task,"--session",session,"--max-requests","3",
                                             "--token-limit","3000000","--timeout","25")
                        # 在应用层明确批准这次 Read，随后仍由 Worker 的实际文件系统决定能否读取。
                        for _ in range(10):
                            pending = run("worker","approvals",task,"--session",session)
                            if pending or future.done():
                                break
                            time.sleep(0.15)
                        if pending:
                            run("worker","answer",task,pending[0]["approval_id"],"--session",session,"--allow")
                        result = future.result()
                        self.assertTrue(pending)
                    self.assertEqual(result["task_status"],"paused",result)
                    self.assertEqual(len(calls),2)
                    self.assertTrue(all(x[0]=="/v1/chat/completions" and x[1]=="Bearer "+key for x in calls))
                    self.assertNotIn("private-host-canary",json.dumps(calls[-1][2]))
                    with sqlite3.connect(state/"state/tasks.db") as conn:
                        self.assertEqual(conn.execute("select count(*) from background_runs where finished_at is null").fetchone()[0],0)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == "__main__":
    unittest.main()
