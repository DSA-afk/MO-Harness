"""WebFetch/WebSearch 的冻结场景及受控网络边界。"""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from mo_harness.security.permissions import Permissions
from mo_harness.security.sandbox import Sandbox
from mo_harness.tools.base import ToolContext
from mo_harness.tools import web
from mo_harness.tools.web import WebFetch, WebSearch, html_to_text, real_url

PUBLIC = "http://93.184.216.34"

PAGE = """<html><head><title>A  page</title><style>p {color: red}</style></head>
<body><script>alert(1)</script><h1>Heading</h1><p>First   paragraph with a
<a href="/docs">link</a>.</p><ul><li>one</li><li>two</li></ul>
<pre>keep   spacing</pre></body></html>"""

DUCK = """<div class="result"><a rel="nofollow" class="result__a"
href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fa&amp;rut=x">First <b>hit</b></a>
<a class="result__snippet" href="x">Snippet <b>one</b>.</a></div>
<div class="result"><a class="result__a" href="https://example.org/b">Second</a>
<a class="result__snippet" href="x">Snippet two.</a></div>"""


@pytest.fixture(autouse=True)
def offline_boundaries(monkeypatch):
    # 不使用主机真实密钥，不允许测试意外调用真实 DNS。
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    monkeypatch.setattr(
        asyncio.BaseEventLoop,
        "getaddrinfo",
        AsyncMock(side_effect=AssertionError("测试未提供受控 DNS")),
    )


@pytest.fixture
def ctx(tmp_path):
    return context(tmp_path)


def run(coro):
    return asyncio.run(coro)


def context(tmp_path: Path) -> ToolContext:
    return ToolContext(cwd=tmp_path, scratch=tmp_path / "scratch", sandbox=Sandbox("off", []))


def test_html_to_text_keeps_structure_and_drops_scripts():
    title, text = html_to_text(PAGE, "https://example.org/x/")
    assert title == "A  page"
    assert "# Heading" in text
    assert "First paragraph with a link (https://example.org/docs)." in text
    assert "- one\n- two" in text
    assert "keep   spacing" in text
    assert "alert" not in text and "color" not in text


def test_fetch_follows_a_redirect_and_converts_html(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"Location": "/new"})
        return httpx.Response(200, text=PAGE, headers={"Content-Type": "text/html; charset=utf-8"})

    tool = WebFetch(transport=httpx.MockTransport(handler))
    result = run(tool.run({"url": f"{PUBLIC}/old"}, context(tmp_path)))
    assert not result.is_error
    assert f"URL: {PUBLIC}/new" in result.content
    assert "标题: A  page" in result.content and "# Heading" in result.content


def test_fetch_refuses_loopback_and_a_redirect_into_a_private_network(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://10.0.0.5/admin"})

    tool = WebFetch(transport=httpx.MockTransport(handler))
    direct = run(tool.run({"url": "http://127.0.0.1:8088/mcp"}, context(tmp_path)))
    assert direct.is_error and "是本地或私有地址" in direct.content
    hopped = run(tool.run({"url": f"{PUBLIC}/go"}, context(tmp_path)))
    assert hopped.is_error and "10.0.0.5" in hopped.content


def test_fetch_allows_private_when_the_setting_says_so(tmp_path):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
    tool = WebFetch(allow_private=True, transport=transport)
    result = run(tool.run({"url": "http://127.0.0.1:9/x"}, context(tmp_path)))
    assert not result.is_error and '"ok"' in result.content


def test_fetch_reports_http_errors_and_binary_bodies(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/missing":
            return httpx.Response(404, text="nope", headers={"Content-Type": "text/plain"})
        return httpx.Response(200, content=b"\x89PNG....", headers={"Content-Type": "image/png"})

    tool = WebFetch(transport=httpx.MockTransport(handler))
    missing = run(tool.run({"url": f"{PUBLIC}/missing"}, context(tmp_path)))
    assert missing.is_error and "状态码: 404" in missing.content
    image = run(tool.run({"url": f"{PUBLIC}/pic"}, context(tmp_path)))
    assert "不作为文本展示" in image.content
    assert run(tool.run({"url": "ftp://x/y"}, context(tmp_path))).is_error


def test_search_parses_duckduckgo_results(tmp_path):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=DUCK))
    tool = WebSearch(transport=transport)
    result = run(tool.run({"query": "anything", "max_results": 1}, context(tmp_path)))
    assert result.content == "1. First hit\n   https://example.org/a\n   Snippet one."
    both = run(tool.run({"query": "anything"}, context(tmp_path)))
    assert "2. Second\n   https://example.org/b" in both.content


def test_search_uses_brave_when_a_key_is_set(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Subscription-Token"] == "k"
        item = {"title": "T", "url": "https://t.example", "description": "a <strong>b</strong>"}
        return httpx.Response(200, json={"web": {"results": [item]}})

    tool = WebSearch(brave_key="k", transport=httpx.MockTransport(handler))
    result = run(tool.run({"query": "q"}, context(tmp_path)))
    assert result.content == "1. T\n   https://t.example\n   a b"


def test_real_url_unwraps_the_redirect():
    assert real_url("//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.b%2Fc") == "https://a.b/c"
    assert real_url("https://plain.example/") == "https://plain.example/"


def test_permissions_keep_fetch_mutating_classification_and_search_read_only(ctx):
    permissions = Permissions("plan", ctx.cwd)
    fetch, search = WebFetch(), WebSearch()
    assert fetch.read_only is False and search.read_only is True
    assert permissions.decide(fetch.name, {"url": PUBLIC}, fetch.read_only).verdict == "deny"
    assert permissions.decide(search.name, {"query": "q"}, search.read_only).verdict == "allow"
    assert fetch.input_schema["required"] == ["url"]
    assert "prompt" in fetch.input_schema["properties"]


@pytest.mark.parametrize("url", ["ftp://example.org/x", "http:///missing-host", "file:///x"])
def test_fetch_rejects_invalid_scheme_or_missing_hostname_before_request(ctx, url):
    requests = []

    def handler(request):
        requests.append(request)
        raise AssertionError("不应发起请求")

    result = run(WebFetch(transport=httpx.MockTransport(handler)).run({"url": url}, ctx))
    assert result.is_error and result.content == f"不是 http(s) URL：{url}"
    assert requests == []


def test_fetch_adds_https_trims_url_and_preserves_request_options(ctx):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text="原文")

    result = run(WebFetch(transport=httpx.MockTransport(handler)).run(
        {"url": "  93.184.216.34/path  ", "prompt": "仅作说明"}, ctx
    ))
    assert not result.is_error
    assert len(seen) == 1
    request = seen[0]
    assert str(request.url) == "https://93.184.216.34/path"
    assert request.method == "GET" and request.content == b""
    assert request.headers["User-Agent"] == web.USER_AGENT
    assert request.extensions["timeout"] == {
        "connect": 30.0, "read": 30.0, "write": 30.0, "pool": 30.0
    }
    assert result.content.endswith("\n\n原文")


@pytest.mark.parametrize(
    "host, expected",
    [
        ("127.0.0.1", True),
        ("10.0.0.5", True),
        ("169.254.1.1", True),
        ("[::1]", True),
        ("0.0.0.0", True),
        ("93.184.216.34", False),
    ],
)
def test_private_address_classifies_literal_addresses_without_dns(host, expected):
    assert run(web.private_address(host)) is expected


def test_dns_with_public_and_private_answers_blocks_request(ctx, monkeypatch):
    answers = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1%3", 0, 0, 3)),
    ]
    resolver = AsyncMock(return_value=answers)
    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", resolver)
    requests = []

    def handler(request):
        requests.append(request)
        raise AssertionError("私有地址不应请求")

    result = run(WebFetch(transport=httpx.MockTransport(handler)).run(
        {"url": "https://mixed.example/path"}, ctx
    ))
    resolver.assert_awaited_once_with("mixed.example", None, type=socket.SOCK_STREAM)
    assert result.is_error
    assert result.content == (
        "已拒绝：mixed.example 是本地或私有地址"
        "（可通过 settings.toml 中的 web_allow_private 解除限制）"
    )
    assert requests == []


def test_dns_failure_is_left_for_http_request_to_report(ctx, monkeypatch):
    resolver = AsyncMock(side_effect=OSError("受控解析失败"))
    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", resolver)
    seen = []

    def handler(request):
        seen.append(request)
        raise httpx.ConnectError("连接失败", request=request)

    result = run(WebFetch(transport=httpx.MockTransport(handler)).run(
        {"url": "https://unresolved.example/"}, ctx
    ))
    assert len(seen) == 1 and resolver.await_count == 1
    assert result.is_error and result.content == "获取失败：ConnectError: 连接失败"


def test_fetch_redirect_limit_keeps_six_requests_and_last_target(ctx):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": f"/{len(seen)}"})

    result = run(WebFetch(transport=httpx.MockTransport(handler)).run(
        {"url": f"{PUBLIC}/0"}, ctx
    ))
    assert web.MAX_REDIRECTS == 5
    assert seen == [f"{PUBLIC}/{i}" for i in range(6)]
    assert result.is_error
    assert result.content == f"重定向超过 5 次，最后地址：{PUBLIC}/6"


def test_fetch_byte_limit_reads_past_equal_boundary_then_closes_stream(ctx):
    class Chunks(httpx.AsyncByteStream):
        def __init__(self):
            self.reads = 0
            self.closed = False

        async def __aiter__(self):
            for piece in (b"a" * web.MAX_BYTES, b"overflow", b"unread"):
                self.reads += 1
                yield piece

        async def aclose(self):
            self.closed = True

    chunks = Chunks()
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, headers={"Content-Type": "text/plain"}, stream=chunks
    ))
    assert web.MAX_BYTES == 5_000_000
    ctx.output_cap = web.MAX_BYTES + 1024
    result = run(WebFetch(transport=transport).run({"url": PUBLIC}, ctx))
    head = f"URL: {PUBLIC}\n状态码: 200\nContent-Type: text/plain\n\n"
    assert not result.is_error
    assert result.content == head + "a" * web.MAX_BYTES
    assert chunks.reads == 2 and chunks.closed
    assert not ctx.scratch.exists()


@pytest.mark.parametrize(
    "headers, body, expected",
    [
        ({}, b"<html><title>T</title><p>body</p></html>", "标题: T\n\nbody"),
        ({"Content-Type": "text/plain; charset=utf-8"}, b"a\xffb", "a\ufffdb"),
    ],
)
def test_render_handles_missing_type_html_and_invalid_encoded_bytes(ctx, headers, body, expected):
    result = WebFetch()._render(PUBLIC, httpx.Response(200, headers=headers), body, ctx)
    assert not result.is_error and result.content.endswith(expected)
    if not headers:
        assert "Content-Type: 未知\n" in result.content


@pytest.mark.parametrize("tool_name", ["fetch", "search"])
def test_text_results_use_real_cap_and_preserve_complete_utf8_file(ctx, tool_name):
    ctx.output_cap = 5
    if tool_name == "fetch":
        tool = WebFetch(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text="完整正文甲乙丙")
        ))
        arguments = {"url": PUBLIC}
        expected = f"URL: {PUBLIC}\n状态码: 200\nContent-Type: text/plain\n\n完整正文甲乙丙"
    else:
        tool = WebSearch(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text=DUCK)
        ))
        arguments = {"query": "q", "max_results": 1}
        expected = "1. First hit\n   https://example.org/a\n   Snippet one."
    result = run(tool.run(arguments, ctx))
    spill = Path(result.content.rsplit("完整文本已保存至 ", 1)[1].removesuffix("]"))
    assert result.content == (
        f"{expected[:5]}\n\n[输出已截断至 5 个字符，原文共 {len(expected)} 个字符；"
        f"完整文本已保存至 {spill}]"
    )
    assert not result.is_error and spill.parent == ctx.scratch
    assert spill.read_text(encoding="utf-8") == expected


@pytest.mark.parametrize("limit, expected", [(None, 8), (0, 8), (-1, 1), (20, 20), (25, 20)])
def test_search_limit_query_and_brave_headers_are_preserved(ctx, limit, expected):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"web": {"results": [
            {"title": str(i), "url": f"https://example.org/{i}", "description": "s"}
            for i in range(25)
        ]}})

    arguments = {"query": "  原查询  "}
    if limit is not None:
        arguments["max_results"] = limit
    result = run(WebSearch(brave_key="fake-key", transport=httpx.MockTransport(handler)).run(
        arguments, ctx
    ))
    assert len(seen) == 1 and not result.is_error
    request = seen[0]
    assert request.method == "GET"
    assert str(request.url).split("?")[0] == "https://api.search.brave.com/res/v1/web/search"
    assert dict(request.url.params) == {"q": "原查询", "count": str(expected)}
    assert request.headers["X-Subscription-Token"] == "fake-key"
    assert request.headers["Accept"] == "application/json"
    assert result.content == "\n".join(
        f"{i + 1}. {i}\n   https://example.org/{i}\n   s" for i in range(expected)
    )


@pytest.mark.parametrize("explicit, expected", [("explicit-key", "explicit-key"), ("", "env-key")])
def test_brave_key_uses_explicit_nonempty_value_before_environment(monkeypatch, explicit, expected):
    monkeypatch.setenv("BRAVE_API_KEY", "env-key")
    assert WebSearch(brave_key=explicit).brave_key == expected


@pytest.mark.parametrize("kind", ["http", "json"])
def test_search_reports_brave_errors_without_backend_fallback(ctx, kind):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(503 if kind == "http" else 200, text="not json")

    result = run(WebSearch(brave_key="fake-key", transport=httpx.MockTransport(handler)).run(
        {"query": "q"}, ctx
    ))
    error_name = "HTTPStatusError" if kind == "http" else "JSONDecodeError"
    assert result.is_error and result.content.startswith(f"搜索失败：{error_name}: ")
    assert len(seen) == 1 and seen[0].url.host == "api.search.brave.com"


def test_search_empty_query_skips_request_and_no_results_is_not_error(ctx):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text="<html></html>")

    tool = WebSearch(transport=httpx.MockTransport(handler))
    empty = run(tool.run({"query": " \n\t "}, ctx))
    assert empty.is_error and empty.content == "搜索词为空" and seen == []
    result = run(tool.run({"query": " q "}, ctx))
    assert not result.is_error and result.content == "未找到相关结果：q"
    assert len(seen) == 1
    assert str(seen[0].url) == "https://html.duckduckgo.com/html/"
    assert seen[0].method == "POST" and seen[0].content == b"q=q"


@pytest.mark.parametrize("tool_name", ["fetch", "search"])
def test_non_http_exception_propagates_as_original_object(ctx, tool_name):
    error = ValueError("受控传输异常")

    def handler(request):
        raise error

    transport = httpx.MockTransport(handler)
    tool = WebFetch(transport=transport) if tool_name == "fetch" else WebSearch(transport=transport)
    arguments = {"url": PUBLIC} if tool_name == "fetch" else {"query": "q"}
    with pytest.raises(ValueError) as raised:
        run(tool.run(arguments, ctx))
    assert raised.value is error


@pytest.mark.parametrize("tool_name", ["fetch", "search"])
def test_cancellation_reaches_pending_transport_and_propagates(ctx, tool_name):
    async def scenario():
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def handler(request):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        transport = httpx.MockTransport(handler)
        tool = WebFetch(transport=transport) if tool_name == "fetch" else WebSearch(transport=transport)
        arguments = {"url": PUBLIC} if tool_name == "fetch" else {"query": "q"}
        task = asyncio.create_task(tool.run(arguments, ctx))
        try:
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert task.cancelled() and cancelled.is_set()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    run(scenario())
