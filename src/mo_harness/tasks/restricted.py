"""在 Linux 私有根目录和网络命名空间中运行同一套后台 CLI、Supervisor 和 Worker。"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from mo_harness.config import REPO_MODELS, api_key_for, load_models
from mo_harness.security.offline import namespace_flags, require_offline


def _relay(upstream, key):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            # 不转发客户端 URL、认证头或代理设置。只把所选模型的请求交给固定端点。
            if self.path != "/v1/chat/completions" or not key:
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16 * 1024 * 1024:
                    self.send_error(413)
                    return
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict) or body.get("model") != upstream.id:
                    self.send_error(403)
                    return
            except (ValueError, UnicodeError):
                self.send_error(400)
                return
            try:
                with httpx.Client(trust_env=False, timeout=60) as client, client.stream(
                    "POST", upstream.base_url.rstrip("/") + "/chat/completions", json=body,
                    headers={"Authorization": "Bearer " + key},
                ) as reply:
                    self.send_response(reply.status_code)
                    self.send_header("Content-Type", reply.headers.get("content-type", "application/octet-stream"))
                    if "retry-after" in reply.headers:
                        self.send_header("Retry-After", reply.headers["retry-after"])
                    self.end_headers()
                    if reply.is_success:
                        for chunk in reply.iter_bytes():
                            self.wfile.write(chunk)
                    else:
                        # 宿主端凭证和上游诊断不回送给隔离网络内的客户端。
                        self.wfile.write(b"upstream request rejected")
            except httpx.HTTPError:
                self.close_connection = True

    return Handler


def _runtime_mounts():
    # 只映射框架与直接运行依赖，不把宿主的整个 site-packages、用户主目录或盘符挂进去。
    package = Path(__file__).resolve().parents[1]
    args = ["--ro-bind", str(package), "/opt/mo/src/mo_harness",
            "--ro-bind", str(REPO_MODELS), "/opt/mo/models.toml"]
    for name in ("httpx", "httpcore", "anyio", "h11", "certifi", "idna", "sniffio", "typing_extensions", "exceptiongroup"):
        spec = importlib.util.find_spec(name)
        if spec and spec.origin:
            location = Path(spec.origin)
            source = location.parent if spec.submodule_search_locations else location
            dest = name if spec.submodule_search_locations else name + ".py"
            args.extend(["--ro-bind", str(source), "/opt/mo/deps/" + dest])
    return args


def _private_state(path, initialize):
    # init 只能建立新目录或复用本入口已建立的私有状态。挂载点本身必须由当前用户持有。
    if path.resolve() != path:
        raise ValueError("私有状态目录不能经过链接或目录别名")
    if initialize and not path.exists():
        path.mkdir(mode=0o700)
        (path / "state").mkdir(mode=0o700)
        (path / "work").mkdir(mode=0o700)
        (path / ".mo-restricted").write_text("1\n", encoding="ascii")
    for directory in (path, path / "state", path / "work"):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("需要当前用户拥有的独立私有状态目录")
    if (path / ".mo-restricted").read_text(encoding="ascii") != "1\n":
        raise ValueError("目录不是受限 Worker 的状态目录")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Linux 受限后台 Worker")
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--model", required=True)
    parser.add_argument("command", choices=["tasks", "supervise", "worker", "workflow"])
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if not args.args or (args.command == "supervise" and args.args[0] != "run"):
        parser.error("请指定后台子命令，supervise 使用前台 run 以持有隔离命名空间")
    require_offline()
    models = load_models()
    if args.model not in models:
        parser.error("模型未在宿主项目配置中登记")
    upstream = models[args.model]
    url = urlsplit(upstream.base_url)
    if not url.hostname or url.username or url.password or url.query or url.fragment or (
        url.scheme != "https" and not (url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"})
    ):
        parser.error("模型中继要求 HTTPS 或显式本机回环端点")
    sends = args.command == "supervise" or (args.command, args.args[0]) in {("workflow", "resume"), ("worker", "run")}
    key = api_key_for(upstream) if sends else ""
    state = args.state.absolute()
    _private_state(state, args.command == "tasks" and args.args == ["init"])
    modules = {"tasks":"mo_harness.interfaces.tasks", "supervise":"mo_harness.tasks.supervisor",
               "workflow":"mo_harness.tasks.workflows", "worker":"mo_harness.tasks.worker"}
    with tempfile.TemporaryDirectory(prefix="mo-restricted-") as tmp:
        config = Path(tmp) / "config"
        config.mkdir()
        # 固定配置把密钥留在 Relay 进程。上游身份参与原任务配置指纹。
        digest = hashlib.sha256(json.dumps(asdict(upstream), sort_keys=True).encode()).hexdigest()
        name = json.dumps(upstream.id, ensure_ascii=False)
        (config / "models.toml").write_text(
            f'# upstream {digest}\n[models.{name}]\nbase_url="http://mo-provider.invalid/v1"\n'
            'key_env="MO_ISOLATED_MODEL"\n', encoding="utf-8")
        # 复用选定模型的请求字段与思考参数，仅更换框架到中继的传输身份。
        entry = {**asdict(upstream), "base_url": "http://mo-provider.invalid/v1", "key_env": "MO_ISOLATED_MODEL"}
        entry.pop("id")
        (config / "web-models.json").write_text(json.dumps({
            "models": {upstream.id: entry}, "deleted_models": [n for n in models if n != upstream.id], "keys": {},
        }), encoding="utf-8")
        (config / "settings.toml").write_text(
            f'default_model={name}\nsandbox="offline"\npermission_mode="default"\n'
            'hook_settings=["/etc/mo/hooks.json"]\nmcp_enabled=false\n', encoding="utf-8")
        (config / "deny.toml").write_text(
            '[[rule]]\nid="restricted_internal"\nread="^/(state|run|etc/mo|opt/mo|proc|dev)(/|$)"\n'
            'why="框架内部状态只由受信任执行者访问"\n', encoding="utf-8")
        socket_path = Path(tmp) / "provider.sock"
        class Relay(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True
        with Relay(str(socket_path), _relay(upstream, key)) as relay:
            thread = threading.Thread(target=relay.serve_forever, daemon=True)
            thread.start()
            try:
                # 外层 Worker 可建立更窄的子进程沙箱；两层均无宿主网络与用户目录。
                flags = namespace_flags(nested=True)
                cmd = [*flags, *_runtime_mounts(), "--bind", str(state/"work"), "/work",
                       "--bind", str(state/"state"), "/state", "--ro-bind", str(config), "/etc/mo",
                       "--ro-bind", str(socket_path), "/run/mo/provider.sock",
                       "--setenv", "USER", "worker", "--setenv", "HOME", "/home/mo", "--dir", "/home/mo",
                       "--setenv", "PYTHONSAFEPATH", "1", "--setenv", "PYTHONPATH", "/opt/mo/src:/opt/mo/deps",
                       "--setenv", "PYTHONDONTWRITEBYTECODE", "1", "--setenv", "MO_ISOLATED_MODEL", "local-relay",
                       "--setenv", "AGENTFORGE_WORKSPACE", "/work", "--setenv", "AGENTFORGE_SESSIONS_DIR", "/state/sessions",
                       "--setenv", "AGENTFORGE_HARNESS_CONFIG", "/etc/mo",
                       "--", "/usr/bin/python3", "-m", modules[args.command], "--db", "/state/tasks.db", *args.args]
                return subprocess.run(cmd, env={}, cwd="/").returncode
            finally:
                relay.shutdown()
                thread.join()


if __name__ == "__main__":
    raise SystemExit(main())
