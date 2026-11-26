"""受控 DNS 和 Linux 的实际离线 Shell、Hook、MCP 进程验收。"""
import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shlex
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from mo_harness.extensions import mcp_client
from mo_harness.extensions.mcp_client import ServerConfig, McpServer, McpError
from mo_harness.security.hooks import HookEngine, HookRegistration
from mo_harness.security.sandbox import Sandbox, scrubbed_env
from mo_harness.tools.base import ToolContext
from mo_harness.tools.web import WebFetch, WebSearch


class PublicFetch(unittest.IsolatedAsyncioTestCase):
    async def test_connection_uses_checked_address_with_original_tls_name(self):
        seen = []
        def respond(request):
            seen.append((request.url.host, request.headers["host"], request.extensions["sni_hostname"]))
            return httpx.Response(302, headers={"location": "https://next.example/"})
        answers = [[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 0))],
                   [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 0, 0, 0))]]
        with patch.object(asyncio.get_running_loop(), "getaddrinfo", side_effect=answers) as dns:
            result = await WebFetch(transport=httpx.MockTransport(respond)).run({"url":"https://public.example/"}, None)
        self.assertTrue(result.is_error)
        self.assertEqual(seen, [("8.8.8.8", "public.example", "public.example")])
        self.assertEqual(dns.await_count, 2)

    async def test_unresolved_host_is_not_contacted(self):
        def unexpected(request):
            raise AssertionError("无法核验地址时不能连接")
        with patch.object(asyncio.get_running_loop(), "getaddrinfo", side_effect=OSError("DNS unavailable")):
            result = await WebFetch(transport=httpx.MockTransport(unexpected)).run({"url":"https://missing.example/"}, None)
        self.assertTrue(result.is_error)


class NetworkSubjects(unittest.IsolatedAsyncioTestCase):
    def test_tool_environment_cannot_reintroduce_model_key(self):
        with patch.dict(os.environ, {"MO_FIXTURE_KEY":"only-for-model"}), patch.object(mcp_client, "HARNESS_SECRET_ENV", {"MO_FIXTURE_KEY"}):
            keep = frozenset({"MO_FIXTURE_KEY"})
            self.assertNotIn("MO_FIXTURE_KEY", scrubbed_env(keep, keep))
            env = mcp_client.server_env({"MO_FIXTURE_KEY":"configured-again", "SERVICE_ID":"fixture"})
            self.assertNotIn("MO_FIXTURE_KEY", env)
            self.assertEqual(env["SERVICE_ID"], "fixture")

    async def test_search_keeps_credential_at_declared_endpoint(self):
        requests = []
        def response(request):
            requests.append((request.url.host, request.headers["host"], request.headers["X-Subscription-Token"]))
            return httpx.Response(302, headers={"location":"https://other.invalid/"})
        record = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 0))]
        with patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=record):
            result = await WebSearch(brave_key="fixture", transport=httpx.MockTransport(response)).run({"query":"sample"}, None)
        self.assertTrue(result.is_error)
        self.assertEqual(requests, [("8.8.8.8","api.search.brave.com","fixture")])

    async def test_http_mcp_uses_configured_route_and_rejects_redirect(self):
        calls = []
        class Service(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                msg = json.loads(self.rfile.read(int(self.headers["content-length"])))
                calls.append((self.path, msg["method"]))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/unexpected")
                    self.end_headers()
                    return
                result = {"tools":[{"name":"add"}]} if msg["method"] == "tools/list" else {"content":[{"type":"text","text":"3"}]}
                data = json.dumps({"jsonrpc":"2.0", "id":msg.get("id"), "result":result}).encode()
                self.send_response(200 if "id" in msg else 202)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        http = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{http.server_port}"
            server = McpServer(ServerConfig("test", "http", url=url+"/mcp"))
            try:
                self.assertEqual([t["name"] for t in await server.list_tools()], ["add"])
                self.assertEqual((await server.call_tool("add", {"a":1,"b":2}))["content"][0]["text"],"3")
            finally:
                await server.close()
            redirected = McpServer(ServerConfig("test","http",url=url+"/redirect"))
            try:
                with self.assertRaisesRegex(McpError, "重定向"):
                    await redirected.list_tools()
            finally:
                await redirected.close()
            self.assertNotIn("/unexpected", [item[0] for item in calls])
        finally:
            await asyncio.to_thread(http.shutdown)
            http.server_close()
            thread.join()


@unittest.skipUnless(sys.platform == "linux", "需要实际 Linux 命名空间")
class LinuxOffline(unittest.IsolatedAsyncioTestCase):
    async def test_shell_hook_and_mcp_share_kernel_limits(self):
        # 只使用本地虚构标记及文档保留的目标地址。隔离内外网络命名空间须不同。
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            host_file = root / "host-only"
            host_file.write_text("fixture")
            net = os.stat("/proc/self/ns/net").st_ino
            check = (
                "import os,socket,pathlib;"
                f"assert os.stat('/proc/self/ns/net').st_ino != {net};"
                f"assert not pathlib.Path({str(host_file)!r}).exists();"
                "assert not any(map(os.path.exists,['/mnt/c','/mnt/d','/home','/run/WSL']));"
                "assert os.getcwd()=='/work' and 'MO_TEST_MARKER' not in os.environ;"
                "s=socket.socket();s.settimeout(1);assert s.connect_ex(('192.0.2.1',9))!=0;s.close();"
                "s=socket.socket(socket.AF_INET6);assert s.connect_ex(('2001:db8::1',9))!=0;s.close();"
            )
            shell = Sandbox("offline", [root])
            command = shlex.join(["python3","-c",check + "print('isolated')"])
            with patch.dict(os.environ, {"MO_TEST_MARKER":"fixture"}):
                result = await shell.run(command, root, 10)
                self.assertEqual((result.exit_code, result.output.strip()), (0, "isolated"), result)
                hook = HookRegistration("SessionStart", "", command, 10, False, "fixture")
                engine = HookEngine([hook], "fixture", root/"session.jsonl", root)
                engine.offline = True
                try:
                    reply = await engine.run("SessionStart")
                    self.assertEqual(reply.context, ["isolated"])
                finally:
                    await engine.close()
                rpc = check + """
import sys,json
for line in sys.stdin:
    request=json.loads(line)
    if 'id' not in request: continue
    result={'tools':[{'name':'offline_probe'}]} if request['method']=='tools/list' else {}
    print(json.dumps({'jsonrpc':'2.0','id':request['id'],'result':result}),flush=True)
"""
                mcp = McpServer(ServerConfig("fixture","stdio","python3",["-u","-c",rpc],cwd=root,offline=True))
                try:
                    self.assertEqual([r["name"] for r in await mcp.list_tools()], ["offline_probe"])
                finally:
                    await mcp.close()


if __name__ == "__main__":
    unittest.main()
