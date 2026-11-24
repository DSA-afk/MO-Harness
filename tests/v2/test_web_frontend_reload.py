"""前端版本轮询的真实 ASGI 路由检查，不启动模型或后台 Session。"""
from __future__ import annotations

import asyncio
import os

import httpx
import pytest

from mo_harness.interfaces.web import server
from tests.v2.test_subagent_chat import context  # noqa: F401


@pytest.fixture
def app(context, tmp_path, monkeypatch):
    parent, _, _ = context
    # 只改测试目录中的静态夹具，生产页面始终只读。
    monkeypatch.setattr(server, "STATIC", tmp_path)
    (tmp_path / "assets" / "js").mkdir(parents=True)
    (tmp_path / "assets" / "styles").mkdir()
    monkeypatch.setattr(server, "monaco_ready", lambda: False)
    monkeypatch.setattr(server, "design_ready", lambda: False)
    (tmp_path / "index.html").write_text("<!doctype html><p>版本一</p>", encoding="utf-8")
    return server.create_app(parent, {"sample": parent.model}, "test-token", 8765, False)


def test_head_has_get_version_and_security_headers_without_body(app):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="http://127.0.0.1:8765") as client:
            get = await client.get("/")
            head = await client.head("/")
            assert get.status_code == head.status_code == 200
            assert "版本一" in get.text and head.content == b""
            for header in ("etag", "last-modified", "content-length", "cache-control",
                           "content-security-policy", "referrer-policy", "x-content-type-options"):
                assert head.headers[header] == get.headers[header]
            assert head.headers["cache-control"] == "no-store"
    asyncio.run(scenario())


def test_static_save_changes_revision_without_replacing_sessions(app, tmp_path):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="http://127.0.0.1:8765") as client:
            before = await client.head("/")
            original = app.state.panel.first.session
            target = tmp_path / "index.html"
            stamp = target.stat().st_mtime_ns
            target.write_text("<!doctype html><p>保存后的版本二</p>", encoding="utf-8")
            os.utime(target, ns=(stamp + 2_000_000_000, stamp + 2_000_000_000))
            after = await client.head("/")
            assert before.headers["etag"] != after.headers["etag"]
            assert "保存后的版本二" in (await client.get("/")).text
            assert app.state.panel.first.session is original
            assert len(app.state.panel.tabs) == 1
    asyncio.run(scenario())


def test_feature_and_style_revisions_change_independently(app, tmp_path):
    async def scenario():
        script = tmp_path / "assets" / "js" / "feature.js"
        style = tmp_path / "assets" / "styles" / "panel.css"
        script.write_text("export const value = 1;", encoding="utf-8")
        style.write_text("body {}", encoding="utf-8")
        (tmp_path / "index.html").write_text(
            '<link rel="stylesheet" href="assets/styles/panel.css"><script type="module" src="assets/js/feature.js"></script>',
            encoding="utf-8",
        )
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="http://127.0.0.1:8765") as client:
            first = await client.get("/")
            code = first.headers["x-workbench-code"]
            style.write_text("body { color: black; }", encoding="utf-8")
            styled = await client.get("/")
            css = styled.headers["x-workbench-style"]
            assert styled.headers["x-workbench-code"] == code and css != first.headers["x-workbench-style"]
            style_url = f"/assets/{css}/styles/panel.css"
            assert style_url in styled.text and (await client.get(style_url)).text == style.read_text()

            script.write_text("export const value = 200;", encoding="utf-8")
            changed = await client.get("/")
            assert changed.headers["x-workbench-code"] != code and changed.headers["x-workbench-style"] == css
            module_url = f"/assets/{changed.headers['x-workbench-code']}/js/feature.js"
            module = await client.get(module_url)
            assert module_url in changed.text and "javascript" in module.headers["content-type"]
            assert module.text == script.read_text()
            assert (await client.get(f"/assets/{code}/index.html")).status_code == 404
    asyncio.run(scenario())


def test_head_keeps_host_guard_and_does_not_expose_other_paths(app):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="http://127.0.0.1:8765") as client:
            assert (await client.head("/", headers={"Host": "untrusted.example"})).status_code == 421
            assert (await client.head("/server.py")).status_code == 404
            assert (await client.post("/")).status_code == 405
    asyncio.run(scenario())
